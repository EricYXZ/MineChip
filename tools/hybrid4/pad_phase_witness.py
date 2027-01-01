"""Reproduce an installation-only pad phase false positive without a world or JVM.

The signed board, failed launch and original audit are external immutable
inputs. The sidecar retains only NBT metadata absent from the full Java
readback. The recorded failure is never promoted to a qualified release.
"""

from __future__ import annotations

import argparse
from collections import Counter
import gc
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from rededa.export import anvil
from rededa.verify import hybrid_package, lvs, padcheck, qualify
from tools.weave3_micro.meter import digest, require

from . import lab_io as io, meter


def _inputs(project, failed, old):
    receipt = io.read(failed / "failed.json")
    header = io.read(failed / "header.json")
    launches = io.read(failed / "launches.json")
    require(receipt["status"] == "FAILED" and "output_driver_phase" in receipt["reason"]
            and len(launches) == 1 and header["game"] == "Java 26.4",
            "expected the original failed Java installation")
    for rel, sha in receipt["files"].items():
        p = (failed / rel).resolve()
        require(p.is_relative_to(failed.resolve()) and digest(p) == sha, "changed failed launch file")
    name, = launches
    raw = failed / "raw" / name
    require(raw.resolve().is_relative_to(failed.resolve()), "redirected raw launch")
    stamp = io.read(raw / "status.json")
    require(stamp["build_only"] and not stamp["reload"] and stamp["status"] == "PASS"
            and not stamp["errors"], "this was not a completed first installation")
    seal = io.read(project / "signoff.json")
    require(digest(project / "signoff.json") == header["signoff_sha256"]
            and digest(project / "layout.json") == header["layout_sha256"]
            == seal["bindings"]["layout.json"] and seal["lvs"] == "PASS"
            and seal["formal"]["status"] == "PROVED", "changed parent signoff")
    for file in ("physical.json", "formal/equivalence.json", "pin-map.json", "place.mcfunction"):
        require(digest(project / file) == seal["bindings"][file], "changed proof target or fabrication")
    require(digest(raw / "placement.txt") == digest(raw / "inspection.txt")
            == seal["bindings"]["place.mcfunction"], "different installed geometry")
    readback = raw / "readback.txt"
    require(digest(readback) == launches[name]["source_sha256"]["readback.txt"]
            == receipt["files"][f"raw/{name}/readback.txt"], "unbound installation readback")
    audit = io.read(old)
    require(audit["status"] == "FAIL" and audit["counts"] == {"output_driver_phase": 26}
            and audit["difference_count"] == len(audit["differences"]) == 26
            and audit["blocks_checked"] == audit["blocks_read"] == stamp["inspected_positions"]
            == seal["blocks"], "wrong historical failure population")
    return readback, audit, dict(format="minechip/pad-phase-witness-1",
                                failure=digest(failed / "failed.json"), old_audit=digest(old),
                                signoff=header["signoff_sha256"], readback=digest(readback),
                                layout=header["layout_sha256"], launch=name,
                                snapshot_sha256=audit["snapshot_sha256"])


def _readback(path):
    blocks = {}
    with path.open(encoding="ascii") as stream:
        for line in stream:
            p, state = meter.parse(line.rstrip("\r\n"))
            require(p not in blocks, "duplicate Java observation")
            blocks[p] = state
    return blocks


def capture(project, failed, old, folder, world):
    project, failed, old, folder, world = map(Path, (project, failed, old, folder, world))
    readback, original, spec = _inputs(project, failed, old)
    require(not any(folder.resolve().is_relative_to(p.resolve()) for p in
                    (project, failed, old.parent, world)), "evidence overlaps its source")
    box = original["box"]
    scan = anvil._scan(world, tuple(box["low"]), tuple(box["high"]), box["margin"])
    print("NBT", len(scan.blocks), len(scan.comparators), scan.chunks, flush=True)
    blocks = _readback(readback)
    require(len(blocks) == len(scan.blocks) == original["blocks_read"], "incomplete NBT/readback")
    if blocks != scan.blocks:
        p = next(q for q in blocks if blocks[q] != scan.blocks.get(q))
        raise ValueError(f"NBT mismatch at {p}: {blocks[p]} != {scan.blocks.get(p)}")
    require(not scan.ticks and len(scan.comparators) == original["idle"]["comparator_entities"],
            "unsettled installation or missing comparator")
    data = dict(comparators=[[*p, v] for p, v in sorted(scan.comparators.items())],
                empty_barrels=sorted(scan.empty_barrels), ticks=scan.ticks,
                chunks=scan.chunks, versions=sorted(scan.versions.items()), box=box)
    folder.mkdir(parents=True, exist_ok=False)
    with (folder / "entities.json.gz").open("xb") as stream:
        with gzip.GzipFile(fileobj=stream, mode="wb", filename="", mtime=0) as zipped:
            zipped.write(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii"))
    io.freeze(folder / "settings.json", dict(**spec, entities=digest(folder / "entities.json.gz")),
              False)
    print("NBT and complete readback agree", flush=True)


def _snapshot(folder, original, spec, readback):
    path = folder / "entities.json.gz"
    io.freeze(folder / "settings.json", dict(**spec, entities=digest(path)), True)
    data = json.loads(gzip.decompress(path.read_bytes()))
    require(data["box"] == original["box"] and not data["ticks"]
            and data["chunks"] == original["chunks"] and not original["allowed_extras"],
            "altered halo, pending ticks or unexpected extra material")
    snap = anvil.Snapshot()
    snap.blocks = _readback(readback)
    snap.versions = Counter(dict(data["versions"]))
    snap.chunks = data["chunks"]
    snap.comparators = {tuple(row[:3]): row[3] for row in data["comparators"]}
    snap.empty_barrels = {tuple(p) for p in data["empty_barrels"]}
    require(len(snap.comparators) == len(data["comparators"])
            == original["idle"]["comparator_entities"] and sum(snap.versions.values()) == snap.chunks,
            "different entity or chunk inventory")
    require(len(snap.blocks) == original["blocks_read"], "readback count differs")
    return snap


def _qualify(project, original, snapshot, dest):
    """Supply the verified NBT projection at the scanner boundary only."""
    box = original["box"]
    token = object()
    lo, hi = tuple(box["low"]), tuple(box["high"])
    require(all(lo[0] <= x <= hi[0] and lo[1] <= y <= hi[1] and lo[2] <= z <= hi[2]
                for x, y, z in snapshot.blocks), "margin contains an extra placement")

    def scan(world, low, high, margin):
        require(world is token and tuple(low) == lo and tuple(high) == hi
                and margin in (0, box["margin"]), "foreign NBT request")
        return snapshot

    with patch.object(anvil, "_scan", scan):
        actual = qualify.audit_world(project, token, dest=dest)
    require(actual["status"] == "PASS" and actual["netlist_match"] and not actual["difference_count"]
            and actual["snapshot_sha256"] == original["snapshot_sha256"]
            and actual["physical_graph_sha256"] == io.read(project / "signoff.json")["physical_graph_sha256"]
            and io.read(dest / "pin-audit.json") == io.read(project / "pin-map.json"),
            "saved snapshot, logic or physical pin audit differed")
    return actual


def current(project, failed, old, folder, *, replay=False):
    project, failed, old, folder = map(Path, (project, failed, old, folder))
    readback, original, spec = _inputs(project, failed, old)
    snap = _snapshot(folder, original, spec, readback)
    with TemporaryDirectory(prefix="pad-current-") as temporary:
        dest = Path(temporary)
        actual = _qualify(project, original, snap, dest)
        for name in ("audit.json", "pin-audit.json"):
            io.freeze(folder / name, io.read(dest / name), replay)
    print("qualified", actual["blocks_read"], actual["physical_graph_sha256"], flush=True)
    return actual


def _forward(chain, blocks, initial):
    """Trace in the opposite direction to padcheck, starting at the real Q tap."""
    level = bool(initial)
    annotations = []
    require(chain and len(chain) == len(set(chain)), "cyclic output path")
    for p in reversed(chain):
        kind, props = anvil._parse(blocks[p])
        require(kind in lvs.TORCH or kind == "repeater", "unsupported output material")
        torch = kind in lvs.TORCH
        level ^= torch
        prop = "lit" if torch else "powered"
        require(props.get(prop) == str(level).lower(), f"wrong retained output level at {p}")
        annotations.append((p, prop, level, bool(initial) ^ level))
    require(level == bool(initial), "inverted registered output")
    return list(reversed(annotations))


def _paths(layout, snapshot):
    surface = padcheck._Surface({**layout, "blocks": snapshot.blocks})
    projection, _ = anvil._idle_contract(layout)
    records, prefixes = [], {}
    for pad in layout["pads"]:
        if pad["kind"] != "output":
            continue
        info = surface.inspect(pad)
        p, socket = tuple(info["contact"]), tuple(info["socket"])
        require(p in surface.output_routes and "register" in info, "nonregistered or unextended pad")
        root, chain, _ = hybrid_package.output_path(surface, p, socket, surface.output_routes[p])
        reg = layout["registers"][info["register"]]
        require(root == tuple(reg.get("feedback", reg["q"])), "output does not begin at its Q tap")
        bit = projection[tuple(reg["q"])]
        trace = _forward(chain, snapshot.blocks, bit)
        prefix = trace[1:]
        require(surface.paths[p][:len(prefix)] == [(q, phase) for q, _, _, phase in prefix],
                "forward and backward output polarity differ")
        prefixes[p] = len(prefix)
        for q, prop, actual, negative in prefix:
            if negative:
                records.append(dict(position=list(q), property=prop, contact=list(p),
                                    origin=list(root), state=snapshot.blocks[q],
                                    stored=bit, expected=int(actual), legacy_expected=bit))
    require(len(records) == len({tuple(r["position"]) for r in records}) == 26
            and len({tuple(r["contact"]) for r in records}) == 13,
            "different historical negative phase population")
    return records, prefixes


def _audit_again(snapshot, layout, expected):
    return anvil._audit(snapshot, layout, expected, tuple(layout["low"]), tuple(layout["high"]), 1)


def _legacy(snapshot, layout, expected, prefixes):
    """Apply exactly the historical all-positive annotation to the extension only."""
    actual = padcheck._Surface._die_output

    def previous(surface, p, socket, behind, *, logic=False):
        pin = actual(surface, p, socket, behind, logic=logic)
        n = prefixes[p]
        old = surface.paths[p]
        surface.paths[p] = [(point, False) for point, _ in old[:n]] + old[n:]
        return pin

    with patch.object(padcheck._Surface, "_die_output", previous):
        report = _audit_again(snapshot, layout, expected)
    return json.loads(json.dumps(report))


def _mutant(snapshot, point, field, check):
    """Flip a real internal device, leave all visible terminals untouched, then restore."""
    before = snapshot.blocks[point]
    name, attrs = anvil._parse(before)
    require(attrs.get(field) in ("true", "false"), "missing retained property")
    opposite = "false" if attrs[field] == "true" else "true"
    changed = anvil._state(name, {**attrs, field: opposite})
    snapshot.blocks[point] = changed
    try:
        failure = check()
    finally:
        snapshot.blocks[point] = before
    differences = failure["differences"]
    require(failure["status"] == "FAIL" and failure["difference_count"] == len(differences) == 1
            and differences[0] == dict(kind="output_driver_phase", position=list(point),
                                       property=field, actual=opposite, expected=attrs[field]),
            "a real negative-phase defect was waived or misidentified")
    return dict(status="EXPECTED_REJECTION", original=before, mutant=changed,
                difference=differences[0], snapshot_sha256=failure["snapshot_sha256"])


def counterexample(project, failed, old, folder, *, replay=False):
    project, failed, old, folder = map(Path, (project, failed, old, folder))
    readback, original, spec = _inputs(project, failed, old)
    snap = _snapshot(folder, original, spec, readback)
    layout = io.read(project / "layout.json")
    expected = {tuple(r[:3]): r[3] for r in layout["blocks"]}
    require(len(expected) == len(layout["blocks"]) == len(snap.blocks), "missing intended material")
    records, prefixes = _paths(layout, snap)
    report = _legacy(snap, layout, expected, prefixes)
    require(report == original, "legacy audit no longer reproduces the exact failure receipt")
    require([(tuple(r["position"]), r["property"]) for r in report["differences"]]
            == [(tuple(r["position"]), r["property"]) for r in records],
            "historical differences disagree with independent path walk")
    print("legacy audit", report["difference_count"], "real negative-phase sites", flush=True)
    negatives = []
    for field in ("powered", "lit"):
        rec = next(r for r in records if r["property"] == field)
        negatives.append(_mutant(snap, tuple(rec["position"]), field,
                                  lambda: _audit_again(snap, layout, expected)))
    result = dict(legacy_status=report["status"], legacy_count=len(records),
                  snapshot_sha256=report["snapshot_sha256"], negative_sites=records,
                  outputs=len(prefixes), reversed_outputs=len({tuple(r["contact"]) for r in records}),
                  controls=negatives)
    return io.freeze(folder / "phases.json", result, replay)


def result(folder, *, replay):
    folder = Path(folder)
    saved, audit, proof = [io.read(folder / name) for name in ("settings.json", "audit.json", "phases.json")]
    require(audit["snapshot_sha256"] == proof["snapshot_sha256"] == saved["snapshot_sha256"]
            and audit["netlist_match"] and not audit["difference_count"] and audit["status"] == "PASS"
            and proof["legacy_count"] == 26 and proof["legacy_status"] == "FAIL"
            and len(proof["controls"]) == 2
            and all(c["status"] == "EXPECTED_REJECTION" for c in proof["controls"]),
            "incomplete phase regression evidence")
    report = dict(format=saved["format"], status="REPRODUCED", installation_status="FAILED",
                  release_qualified=False, original_failure_sha256=saved["failure"],
                  physical_graph_sha256=audit["physical_graph_sha256"], contacts=audit["pads"]["contacts"],
                  checked=audit["blocks_checked"], current_audit=audit["status"],
                  false_positives=proof["legacy_count"], actual_negative_controls=len(proof["controls"]),
                  files={name: digest(folder / name) for name in (
                      "audit.json", "pin-audit.json", "phases.json", "settings.json", "entities.json.gz")})
    return io.freeze(folder / "result.json", report, replay)


def run(project, failed, old, folder, *, world=None):
    """Pass the installation world only when freezing a fresh NBT witness."""
    args = project, failed, old, folder
    replay = world is None
    if not replay:
        capture(*args, world=world)
    counterexample(*args, replay=replay)
    gc.collect()
    current(*args, replay=replay)
    return result(folder, replay=replay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("project", "failed", "old", "folder"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--world", type=Path, help="only for creation of a new NBT sidecar")
    print(run(**vars(parser.parse_args()))["status"])
