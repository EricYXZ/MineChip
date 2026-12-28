"""Freeze previously proved memory footprints and retain their replayable evidence.

No path from an old recipe is executed. Only fixed data files and the used
masters are copied. A linked project remains verifiable without the source run.
"""

from __future__ import annotations

import json
from pathlib import Path
from shutil import copyfile

from .. import macrogen
from ..export import dump

INDEX = ("closure.json", "signoff.json", "floorplan.json", "library.json")
FIXED = ("name", "master", "kind", "orient", "low", "high", "pins", "width", "depth")


def _need(ok, detail):
    if not ok:
        raise ValueError(f"incremental build: {detail}")


def _read(path):
    from ..redproof import _read as unique

    _need(not path.is_symlink() and path.is_file(), f"missing or redirected {path.name}")
    return unique(path)


def _parent(root, process):
    receipt, proof, plan, catalog = (_read(root / file) for file in INDEX)
    _need(
        receipt.get("status") in ("LAYOUT_PROVED", "CLOSED")
        and receipt.get("signoff_sha256") == macrogen.digest(root / "signoff.json")
        and proof.get("formal", {}).get("status") == "PROVED"
        and (proof.get("macros") or {}).get("status") == "PASS",
        "expected a signed-off macro assembly",
    )
    for key in ("floorplan.json", "library.json"):
        _need(proof["bindings"].get(key) == macrogen.digest(root / key), f"changed {key}")
    _need(proof["bindings"].get("process.json") == macrogen.digest(process), "process changed")
    hashes = proof["macros"]["master_sha256"]
    _need(catalog.get("format") == "rededa/catalog-1" and plan.get("instances"), "empty parent")
    for item in catalog["masters"]:
        name = item["module"]
        _need(
            item["path"] == "masters/" + name
            and hashes.get(name) == item["manifest_sha256"]
            and proof["bindings"].get(item["path"] + "/manifest.json") == hashes[name],
            "master index differs from parent signoff",
        )
    return receipt, plan, hashes


def prepare(path, out, tech):
    root = Path(path).resolve(strict=True)
    target = out / "reuse"
    _need(root.is_dir() and not target.exists(), "expected a fresh target")
    target.mkdir()
    for file in INDEX:
        src = root / file
        _need(src.is_file() and src.resolve() == src, f"invalid parent {file}")
        copyfile(src, target / file)
    dump(out / "process.json", tech)
    _parent(target, out / "process.json")
    return root


def _fixed(instance):
    # Live geometry uses tuples and the sealed floorplan uses JSON arrays.
    return json.loads(json.dumps({k: instance[k] for k in FIXED}))


def anchors(out, instances):
    _, plan, hashes = _parent(out / "reuse", out / "process.json")
    incoming = {name: master.spec.name for name, master in instances.items()}
    stable = {}
    for old in plan["instances"]:
        name, master = old["name"], old["master"]
        if incoming.get(name) != master:
            continue
        digest = macrogen.digest(out / "masters" / master / "manifest.json")
        _need(hashes.get(master) == digest, f"{name} master views changed")
        stable[name] = _fixed(old)
    _need(stable, "no matching instance names and memory images in parent")
    return stable


def base_height(phases, anchors):
    """Each routed logic row climbs four blocks. Fit the entry below the die."""
    required = set()
    height = 0
    for phase in phases:
        if not phase.group:
            continue
        height += 4 * (len(phase.plan.rows[1:-1]) + 1)
        for tile in phase.group:
            old = anchors.get(tile.inst.path)
            if old:
                required.add(old["low"][1] - tile.master.low[1] - height)
        height += max(tile.master.high[1] for tile in phase.group) + 4
    _need(len(required) == 1, "cannot fit changed logic between fixed tiers")
    return required.pop()


def offset(group, anchors, mirror):
    """Constrain lane assignment before any wires enter the frozen terminals."""
    pinned = set()
    start = 0
    for i, tile in enumerate(group):
        old = anchors.get(tile.inst.path)
        if old:
            flip = mirror == "mirror" or (mirror == "pair" and i % 2 == 1)
            _need((old["orient"] == "MY") == flip, "frozen orientation differs")
            pinned.add(old["low"][0] - start)
        start += tile.master.size[0] + 3
    if not pinned:
        return None
    _need(len(pinned) == 1, "incompatible frozen columns")
    x = pinned.pop()
    _need(x >= 0 and x % 2 == 0, "invalid frozen column")
    return x


def check_positions(anchor, instances):
    placed = {row["name"]: _fixed(row) for row in instances}
    for name, expected in anchor.items():
        _need(placed.get(name) == expected, f"cannot preserve {name} pins and keepout")


def _describe(out, layout):
    receipt, plan, hashes = _parent(out / "reuse", out / "process.json")
    old = {item["name"]: item for item in plan["instances"]}
    used = set()
    cores = []
    for item in layout["instances"]:
        name, module = item["name"], item["master"]
        if name not in old or old[name]["master"] != module:
            continue
        _need(_fixed(item) == _fixed(old[name]), f"moved frozen pins of {name}")
        folder = out / "masters" / module
        digest = macrogen.digest(folder / "manifest.json")
        _need(digest == hashes.get(module), f"changed master of {name}")
        manifest = _read(folder / "manifest.json")
        abstract = _read(folder / "abstract.json")
        used.add(module)
        cores.append(
            dict(
                name=name,
                module=module,
                manifest_sha256=digest,
                blocks=manifest["blocks"],
                low=item["low"],
                high=item["high"],
                orientation=item["orient"],
                pins=len(item["pins"]),
                timing=abstract["timing"],
            )
        )
    _need(cores, "missing reused cores")
    return dict(
        format="minechip/incremental-1",
        parent_signoff_sha256=receipt["signoff_sha256"],
        reused_instances=len(cores),
        reused_masters=len(used),
        reused_blocks=sum(row["blocks"] for row in cores),
        instances=cores,
    )


def record(out, layout):
    data = _describe(out, layout)
    dump(out / "incremental.json", data)
    return _summary(data)


def _summary(data):
    return {k: v for k, v in data.items() if k != "instances"}


def audit(out, layout, report, recipe):
    expected = _describe(out, layout)
    actual = _read(out / "incremental.json")
    _need(
        json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True),
        "frozen footprint or timing evidence differs",
    )
    summary = _summary(expected)
    _need(
        recipe.get("reuse") == "reuse" and report.get("incremental") == summary,
        "missing or inconsistent reuse summary",
    )
    return summary
