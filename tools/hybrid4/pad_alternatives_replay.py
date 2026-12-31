"""Portable replay of package alternatives, using the Python standard library.

Store each signed bare layout once and only the reversible edits for each
distinct package. The default verification needs neither a compiler nor the
old build tree. With --full, the installed independent electrical extractor
additionally rechecks each distinct assembly against its original substrate.
"""

from __future__ import annotations

import argparse
from collections import Counter
from functools import lru_cache
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

FORMAT = "minechip/pad-study-replay-1"
ACTIVE = {
    "comparator", "repeater", "redstone_torch", "redstone_wall_torch", "observer", "lever",
    "redstone_lamp", "waxed_copper_bulb", "iron_trapdoor", "powered_rail",
}
HEX = re.compile("[0-9a-f]{64}")
FIELDS = (
    "actual_chunks", "active", "output_delta_rt", "control_delta_rt", "delay_rt",
    "max_output_delta_rt", "crossings", "comparators", "blocks", "frame", "volume",
)


def _need(ok, what):
    if not ok:
        raise ValueError("pad replay: " + what)


def _bytes(value, *, ordered=False):
    return json.dumps(value, sort_keys=ordered, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode()


def _hash(data):
    return sha256(data).hexdigest()


def _canonical(value):
    return _hash(_bytes(value, ordered=True))


def _load(path):
    return json.loads(path.read_bytes())


class _Files:
    def __init__(self, root, index):
        self.root = root / "blobs"
        self.index = index
        self.visited = set()

    def put(self, data):
        key = _hash(data)
        if key not in self.index:
            encoded = gzip.compress(data, compresslevel=5, mtime=0)
            (self.root / (key + ".gz")).write_bytes(encoded)
            self.index[key] = [_hash(encoded), len(data), len(encoded)]
        return key

    def raw(self, key):
        _need(isinstance(key, str) and HEX.fullmatch(key) and key in self.index, "invalid blob key")
        path = self.root / (key + ".gz")
        _need(not path.is_symlink() and path.is_file(), "missing blob")
        compressed, size, packed = self.index[key]
        encoded = path.read_bytes()
        _need(len(encoded) == packed and _hash(encoded) == compressed, "changed compressed material")
        data = gzip.decompress(encoded)
        _need(len(data) == size and _hash(data) == key, "changed decoded material")
        self.visited.add(key)
        return data

    def read(self, key):
        return json.loads(self.raw(key))


def _patch(bare, board):
    info = board["io_package"]
    removed = {i for i, _ in info["undo"]["removed"]}
    count = info["undo"]["appended"]
    previous = [row for i, row in enumerate(bare["blocks"]) if i not in removed]
    _need(previous == board["blocks"][:-count], "non-overlay study")
    fields = {k: v for k, v in board.items() if k != "blocks" and bare.get(k) != v}
    return dict(order=list(board), fields=fields, appended=board["blocks"][-count:])


def _restore(bare, patch):
    fields = patch["fields"]
    info = fields["io_package"]
    undo = info["undo"]
    dropped = dict(undo["removed"])
    _need(
        len(dropped) == len(undo["removed"])
        and all(type(i) is int and 0 <= i < len(bare["blocks"]) and bare["blocks"][i] == row
                for i, row in dropped.items())
        and undo["appended"] == len(patch["appended"]),
        "different private leads",
    )
    rows = [row for i, row in enumerate(bare["blocks"]) if i not in dropped]
    rows.extend(patch["appended"])
    data = dict(bare, **fields)
    data["blocks"] = rows
    _need(set(patch["order"]) == data.keys(), "incomplete restored fields")
    return {k: data[k] for k in patch["order"]}


def build(studies, bare_root, dest):
    """Read the existing comparison ledgers. Never invoke a placer or compiler."""
    studies, bare_root, dest = map(Path, (studies, bare_root, dest))
    dest.mkdir(parents=True, exist_ok=False)
    (dest / "blobs").mkdir()
    archive = dict(format=FORMAT, files={}, designs={}, screens={}, cold={})
    files = _Files(dest, archive["files"])
    previous, bare = None, None
    for folder in sorted(studies.iterdir()):
        spec = folder / "settings.json"
        if not spec.is_file():
            continue
        settings = _load(spec)
        if not settings.get("format", "").startswith("minechip/pad-alternatives-"):
            continue
        design = folder.name.rpartition("-")[0]
        if previous != design:
            root = bare_root / design
            raw = (root / "layout.json").read_bytes()
            bare = json.loads(raw)
            previous = design
            archive["designs"][design] = dict(
                source=files.put(raw), signoff=files.put((root / "signoff.json").read_bytes()),
                canonical=_canonical(bare), images={},
            )
        die = archive["designs"][design]
        _need(die["source"] == settings["layout"] and die["signoff"] == settings["original"]
              and die["canonical"] == settings["bare_sha256"], "different frozen substrate")
        screen = dict(design=design, settings=files.put(spec.read_bytes()),
                      result=files.put((folder / "result.json").read_bytes()), trials={})
        for name in ("reference", *settings["profiles"]):
            path = folder / name
            trial = dict(audit=files.put((path / "audit.json").read_bytes()),
                         offers=files.put((path / "offers.json").read_bytes()))
            report = _load(path / "audit.json")
            if image := report.get("artifact"):
                trial["image"] = image
                if image not in die["images"]:
                    raw = gzip.decompress((path / "layout.json.gz").read_bytes())
                    _need(_hash(raw) == image, "different retained package")
                    board = json.loads(raw)
                    die["images"][image] = files.put(_bytes(_patch(bare, board)))
                    del board
            screen["trials"][name] = trial
        archive["screens"][folder.name] = screen
        print("packed", folder.name, len(die["images"]), flush=True)
    _need(archive["screens"], "no completed comparisons")
    for folder in sorted(studies.glob("cold-*")):
        if not (folder / "result.json").is_file():
            continue
        entry = {}
        for key in ("result.json", "offers.json", "audit.json", "project/signoff.json",
                    "project/layout.json", "project/closure.json", "project/formal/equivalence.json"):
            if (folder / key).is_file():
                entry[key] = files.put((folder / key).read_bytes())
        archive["cold"][folder.name] = entry
    data = _bytes(archive, ordered=True)
    (dest / "index.json").write_bytes(data)
    (dest / "index.sha256").write_text(_hash(data) + "\n", encoding="ascii")
    return _hash(data)


@lru_cache(maxsize=2048)
def _kind(raw):
    return raw.removeprefix("minecraft:").partition("[")[0]


@lru_cache(maxsize=2048)
def _axis(raw):
    if _kind(raw) not in ("comparator", "repeater"):
        return None
    return 0 if "facing=west" in raw or "facing=east" in raw else 2


def _inspect(bare, material, audit, *, full):
    """Check real devices, pin correspondences, clock dimensions and physical tickets."""
    proof = audit["audit"]
    meta = material["io_package"]
    rows = material["blocks"]
    _need(proof["status"] == "PASS" and meta["bare_sha256"] == proof["bare_sha256"]
          and _canonical(material) == proof["packaged_sha256"], "different audited material")
    placements = {tuple(r[:3]): r[3] for r in rows}
    _need(len(placements) == len(rows) == audit["blocks"] == proof["packaged_blocks"],
          "missing or aliased block")
    materials = Counter(_kind(raw) for raw in placements.values())
    _need(materials == audit["material"] and audit["comparators"] == materials["comparator"]
          and audit["active"] == sum(materials[k] for k in ACTIVE), "device census changed")
    crosses = sum(p[i] % 16 in (0, 15) for p, raw in placements.items()
                  if (i := _axis(raw)) is not None)
    _need(crosses == audit["crossings"], "different cross-chunk electrodes")
    previous = {(r[0] // 16, r[2] // 16) for r in bare["blocks"]}
    now = {(x // 16, z // 16) for x, _, z in placements}
    frame = set(map(tuple, meta["frame"]))
    _need(len(frame) == audit["frame"] == proof["frame_blocks"]
          and all(_kind(placements[p]).endswith("glass") for p in frame)
          and now <= previous and len(now) == audit["actual_chunks"]
          and now == {(x // 16, z // 16) for x, _, z in placements.keys() - frame},
          "invalid frame or added chunk")
    _need(material["size"] == meta["finished"]["size"]
          and audit["volume"] == material["size"][0] * material["size"][1] * material["size"][2],
          "different package dimensions")
    _need(material.get("program_rom") == bare.get("program_rom")
          and material.get("events") == bare.get("events")
          and (material.get("oscillator") or {}).get("period_gt")
          == (bare.get("oscillator") or {}).get("period_gt"),
          "changed program aperture, events or ring period")
    old = {(p["kind"], p["name"]): tuple(p["contact"]) for p in bare["pads"]}
    new = {(p["kind"], p["name"]): tuple(p["contact"]) for p in material["pads"]}
    _need(old.keys() == new.keys() and len(new) == proof["contacts"] == len(set(new.values()))
          and {p[1] for p in new.values()} == {proof["pad_y"]}, "changed or non-coplanar terminals")
    raw_pins = set(old.values())
    pin_types = {tuple(row[:3]): _kind(row[3]) for row in bare["blocks"] if tuple(row[:3]) in raw_pins}
    _need(all(pin_types[p] == _kind(placements[new[k]]) for k, p in old.items()), "new terminal load")
    routes = {(r["kind"], r["name"]): r for r in meta["routes"]}
    times = {(r["kind"], r["name"]): (r["delay_rt"], r["delta_rt"]) for r in proof["paths"]}
    _need(routes.keys() == old.keys() == times.keys() and all(
        tuple(r["old_contact"]) == old[k] and tuple(r["contact"]) == new[k]
        and times[k] == (r["delay_rt"], r["delta_rt"]) for k, r in routes.items()
    ), "different audited paths")
    outputs = [delta for (kind, _), (_, delta) in times.items() if kind == "output"]
    _need(sum(outputs) == audit["output_delta_rt"]
          and max(outputs, default=0) == audit["max_output_delta_rt"]
          and sum(v for (k, _), (_, v) in times.items() if k != "output") == audit["control_delta_rt"]
          and proof["packaged_delay_rt"] == audit["delay_rt"], "incorrect terminal delay totals")
    if full:
        from rededa.verify import hybrid_package

        _need(hybrid_package.audit(bare, material) == proof, "independent electrode replay changed")


def _relative(before, after):
    deltas = {k: after[k] - before[k] for k in FIELDS}
    a = {(r["kind"], r["name"]): r["delta_rt"] for r in before["audit"]["paths"]}
    b = {(r["kind"], r["name"]): r["delta_rt"] for r in after["audit"]["paths"]}
    _need(a.keys() == b.keys(), "different port sets")
    later, earlier = sum(b[k] > a[k] for k in a), sum(b[k] < a[k] for k in a)
    return dict(delta=deltas, later=later, earlier=earlier)


def verify(folder, *, full=False, expected=None):
    """Return a compact, serializable replay receipt. No other data directory is read."""
    folder = Path(folder)
    _need({p.name for p in folder.iterdir()} == {"blobs", "index.json", "index.sha256"}
          and not any(p.is_symlink() for p in folder.iterdir()), "unexpected archive entries")
    data = (folder / "index.json").read_bytes()
    fingerprint = _hash(data)
    _need((folder / "index.sha256").read_text(encoding="ascii").strip() == fingerprint
          and (expected is None or fingerprint == expected), "external index digest changed")
    archive = json.loads(data)
    _need(archive["format"] == FORMAT, "unknown evidence version")
    files = _Files(folder, archive["files"])
    _need({p.name for p in files.root.iterdir()} == {key + ".gz" for key in files.index}
          and not files.root.is_symlink(), "extra or missing evidence")
    summary, checked, rejected = {}, 0, []
    for design, die in archive["designs"].items():
        bare = files.read(die["source"])
        signed = files.read(die["signoff"])
        _need(signed["bindings"]["layout.json"] == die["source"]
              and _canonical(bare) == die["canonical"], "unbound bare assembly")
        seen = {}
        for key, screen in archive["screens"].items():
            if screen["design"] != design:
                continue
            settings, outcome = files.read(screen["settings"]), files.read(screen["result"])
            _need(die["source"] == settings["layout"] and die["signoff"] == settings["original"]
                  and settings["bare_sha256"] == die["canonical"] and outcome["java"] == "NOT_RUN"
                  and set(settings["profiles"]) == set(outcome["choices"])
                  and set(screen["trials"]) == {"reference", *settings["profiles"]}, "bad study binding")
            results = {}
            for name, trial in screen["trials"].items():
                audit = files.read(trial["audit"])
                _need(isinstance(files.read(trial["offers"]), list) and audit["profile"] == name,
                      "missing attempt log")
                results[name] = audit
                if audit["status"] == "REJECT":
                    _need(audit.get("reason") and outcome["choices"][name]["status"] == "REJECT",
                          "lost rejection diagnosis")
                    rejected.append([key, name, audit["reason"]])
                    continue
                image = trial["image"]
                _need(audit["status"] == "PHYSICAL_PASS" and audit["artifact"] == image
                      and audit["audit"]["bare_sha256"] == die["canonical"], "incorrect material hash")
                facts = {field: audit[field] for field in (
                    *FIELDS, "material", "geometry", "audit", "extra_active", "output_faces", "kept",
                )}
                if image in seen:
                    _need(seen[image] == facts, "different measurements for identical material")
                    continue
                patch_data = files.read(die["images"][image])
                board = _restore(bare, patch_data)
                _need(_hash(_bytes(board)) == image, "changed overlay")
                _inspect(bare, board, audit, full=full)
                seen[image] = facts
                checked += 1
                del board
            reference = results["reference"]
            options = {}
            for name, claim in outcome["choices"].items():
                if claim["status"] == "REJECT":
                    continue
                diff = _relative(reference, results[name])
                _need(diff["delta"] == claim["delta"] and
                      all(claim.get(k + "_terminals", diff[k]) == diff[k] for k in ("earlier", "later")),
                      "claimed reduction does not match material")
                options[name] = dict(historical=claim["status"], **diff)
            summary[key] = options
        _need(set(seen) == die["images"].keys(), "unbound physical overlay")
    cold = {}
    for key, item in archive["cold"].items():
        report = files.read(item["result.json"])
        for field in item:
            if field != "result.json":
                files.raw(item[field])
        if report["status"] == "LAYOUT_PROVED":
            seal = files.read(item["project/signoff.json"])
            layout = files.read(item["project/layout.json"])
            _need(item["project/signoff.json"] == report["signoff"]
                  and seal["bindings"]["layout.json"] == item["project/layout.json"]
                  and seal["physical_graph_sha256"] == report["graph"]
                  and seal["formal"]["status"] == "PROVED"
                  and _canonical(sorted(row[:4] for row in layout["blocks"])) == report["geometry"]
                  and files.read(item["project/closure.json"])["signoff_sha256"] == report["signoff"]
                  and files.read(item["project/formal/equivalence.json"])["status"] == "PROVED",
                  "unbound static project")
        cold[key] = report["status"]
    _need(files.visited == files.index.keys() and set(summary) == archive["screens"].keys(),
          "unreferenced evidence")
    return dict(status="PASS", sha256=fingerprint, full=full, designs=len(archive["designs"]),
                material_images=checked, screens=summary, rejected=rejected, cold=cold)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--build", nargs=2, metavar=("STUDIES", "BARE_ROOT"), type=Path)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--expected")
    args = parser.parse_args(argv)
    if args.build:
        print("index", build(*args.build, args.folder), flush=True)
    result = verify(args.folder, full=args.full, expected=args.expected)
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
