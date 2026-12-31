"""Count placed material and priced physical contacts without loading the whole die.

Proof gate expansion is reported separately. Reconstruct the lower and upper
decks from the signed checkpoint and match each real diode, including its
direction, and every inverter on a rise. This is an accounting diagnostic only,
never a timing estimate or a substitute for independent extraction.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from rededa.pnr.checkpoint import _directions
from tools.weave3_micro.meter import digest, require

from . import lab_io as io


def rows(path, key="blocks"):
    """Stream the canonical pretty-printed layout's top-level voxel array."""
    with Path(path).open(encoding="utf-8-sig") as stream:
        for line in stream:
            if line.rstrip() == f'  "{key}": [':
                break
        else:
            raise ValueError(f"no top-level {key} array in serialized layout")
        decoder = json.JSONDecoder()
        buf = ""
        while True:
            chunk = stream.read(1 << 18)
            buf += chunk
            pos = 0
            while True:
                while pos < len(buf) and buf[pos] in " \t\r\n,":
                    pos += 1
                if pos == len(buf):
                    break
                if buf[pos] == "]":
                    return
                try:
                    row, end = decoder.raw_decode(buf, pos)
                except json.JSONDecodeError:
                    if not chunk:
                        raise
                    break
                if key == "blocks":
                    require(isinstance(row, list) and len(row) == 6, "bad placement row")
                yield row
                pos = end
            require(chunk and len(buf) - pos < 65536, "truncated or oversized placement row")
            buf = buf[pos:]


def deck(book, stages):
    require(book["mesh"]["format"] == "weave/mesh-2", "not a native directional checkpoint")
    levels = [s["y"] for s in stages]
    planes = [levels[(d + 1) // 2] - 2 * (d % 2) for d in range(2 * len(levels) - 1)]
    directions = _directions()
    normal = {(2, 0): "west", (-2, 0): "east", (0, 2): "north", (0, -2): "south"}
    wires = {}
    paths = book["mesh"]["paths"]
    fanout = Counter((r[0], r[1]) for r in paths)
    fanin = Counter((r[2], r[3]) for r in paths)
    classes = Counter()
    uses = Counter()
    sharing = {}
    physical = Counter()
    for a, s, b, t, x, h, z, moves in paths:
        require(h == 2 * a, "inconsistent launch")
        degree = fanout[a, s]
        group = ("point" if fanin[b, t] == 1 else "collector") if degree == 1 else (
            "fan2_3" if degree <= 3 else "fan4_15" if degree <= 15 else "fan16_up")
        classes[group] += 1
        for code in moves:
            dx, dh, dz = directions[code]
            if dh:
                y0, y1 = planes[h], planes[h + 1]
                require(y1 > y0 and (y1 - y0) % 4 == 2, "invalid shelf spacing")
                material = [((x, y, z), "torch" if y == y0 + 1 else "shelf", "up")
                            for y in range(y0 + 1, y1, 2)]
            else:
                n = abs(dx) + abs(dz)
                face = normal[2 * dx // n, 2 * dz // n]
                material = [((x + k * dx // n, planes[h], z + k * dz // n), "diode", face)
                            for k in range(1, n)]
            for p, kind, face in material:
                uses[kind] += 1
                if p in wires:
                    item = wires[p]
                    require(item[:2] == (kind, face), "inconsistent shared physical contact")
                    if item[2] != group:
                        wires[p] = kind, face, "mixed"
                    if p not in sharing:
                        sharing[p] = kind
                else:
                    wires[p] = kind, face, group
                    physical[kind] += 1
            x, h, z = x + dx, h + dh, z + dz
        require(h == 2 * b - 1, "incomplete rise to receiver")
    by_class = defaultdict(Counter)
    for kind, _, group in wires.values():
        by_class[group][kind] += 1
    result = dict(y=[levels[0], levels[-1]], horizontal=physical["diode"],
                  vertical=physical["torch"] + physical["shelf"], extra_stack=physical["shelf"],
                  arcs=len(paths), unshared=dict(uses), shared=dict(Counter(sharing.values())),
                  class_arcs=dict(classes), material={k: dict(v) for k, v in sorted(by_class.items())})
    return wires, result


def inventory(raw, expected=None, offset=(0, 0)):
    by_role = defaultdict(Counter)
    cross = Counter()
    mismatch = []
    accounted = Counter()
    for x, y, z, state, _, role in raw:
        kind = state.partition("[")[0]
        if kind == "repeater":
            cls = "diodes"
        elif kind in ("redstone_torch", "redstone_wall_torch"):
            cls = "inverters"
        elif kind == "comparator":
            cls = "comparators"
        else:
            cls = "other"
        by_role[role][cls] += 1
        by_role[role]["blocks"] += 1
        if cls in ("diodes", "comparators"):
            along = x if "facing=east" in state or "facing=west" in state else z
            if along % 16 in (0, 15):
                cross[role] += 1
        if expected and (item := expected.pop((x - offset[0], y, z - offset[1]), None)) is not None:
            material, face, _ = item
            if face == "up":
                matches = kind == "redstone_torch"
            else:
                matches = kind == "repeater" and "facing=" + face in state
            if matches:
                accounted[material] += 1
            elif len(mismatch) < 8:
                mismatch.append([x, y, z, kind, face])
    totals = sum(by_role.values(), Counter())
    require(totals["blocks"] > 0, "empty physical layout")
    return dict(totals=dict(totals), checked=dict(accounted), mismatch=mismatch,
                absent=len(expected or ()),
                roles={k: dict(**v, seam_contacts=cross[k]) for k, v in sorted(by_role.items())})


def run(source, dest, *, replay=False):
    source, dest = Path(source), Path(dest)
    require(not dest.resolve().is_relative_to(source.resolve()), "would change original project")
    signed = io.read(source / "signoff.json")
    sha = digest(source / "layout.json")
    require(signed["bindings"]["layout.json"] == sha, "unbound layout")
    path = source / "layout.json"
    checkpoint_sha = digest(source / "route.json")
    require(signed["bindings"]["route.json"] == checkpoint_sha, "unbound route checkpoint")
    checkpoint = io.read(source / "route.json")
    wires, lower = deck(checkpoint["ingress"], list(rows(path, "ingress_stages")))
    main, upper = deck(checkpoint, list(rows(path, "stages")))
    require(wires.keys().isdisjoint(main.keys()), "decks share a diode or inverter")
    wires.update(main)
    del main
    report = io.read(source / "report.json")
    placement = next(v for v in report.values() if isinstance(v, dict) and "ingress_steps" in v)
    offset = placement.get("chunk_fit", {}).get("offset", [0, 0])
    result = inventory(rows(path), wires, offset)
    result["decks"] = dict(lower=lower, upper=upper)
    result["offset"] = offset
    closure = io.read(source / "closure.json")
    require(result["totals"]["blocks"] == closure["blocks"], "incorrect bare volume")
    physical = next(v for v in report.values() if isinstance(v, dict) and "physical_ops" in v)
    expected = (placement["ingress_steps"], placement["compute_steps"])
    actual = tuple(result["decks"][name]["horizontal"] for name in ("lower", "upper"))
    result.update(format="minechip/physical-relay-budget-2", original=sha,
                  bound=digest(source / "signoff.json"), report=digest(source / "report.json"),
                  checkpoint=checkpoint_sha, physical_ops=physical["physical_ops"],
                  signed_steps=expected,
                  matched=actual == expected and not result["mismatch"] and not result["absent"])
    if not replay:
        dest.mkdir(parents=True, exist_ok=False)
    return io.freeze(dest / "budget.json", result, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--replay", action="store_true")
    result = run(**vars(parser.parse_args(argv)))
    print(result["totals"], result["checked"], result["matched"])


if __name__ == "__main__":
    main()
