"""Optimistic displacement bound for a whole signed, anonymous pair of meshes.

All nonterminal NAND/AND cells may move in all three dimensions. A landing
may turn in either horizontal direction on either axis. The electrical
netlist, pin *contacts*, native hop vocabulary and the non-mesh ledger stay
fixed. This says nothing about replacing a storage bank or a logic cone.
"""

from __future__ import annotations

import argparse
from collections import Counter
from itertools import pairwise
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import collective_cut, lab_io as io, mesh_rescue_budget as budget
from . import wiring_floor, wiring_radius as radius


def limits(arcs, ranks):
    """Necessary rank windows implied by fixed launches, captures and strict dependency."""
    parents = {n: [] for n in ranks}
    children = {n: [] for n in ranks}
    for a, b in arcs:
        require(ranks[a] < ranks[b], "unordered original gate dependency")
        parents[b].append(a)
        children[a].append(b)
    movable = {n for n in ranks if parents[n] and children[n]}
    order = sorted(ranks, key=lambda n: (ranks[n], n))
    low, high = dict(ranks), dict(ranks)
    for n in order:
        if n in movable:
            low[n] = 1 + max(low[p] for p in parents[n])
    for n in reversed(order):
        if n in movable:
            high[n] = min(high[c] for c in children[n]) - 1
    require(all(low[n] <= ranks[n] <= high[n] for n in ranks), "original slot lost")
    return {n: (low[n], high[n]) for n in order}, movable


def vertical(arcs, bounds, level):
    """Directed cuts at every elevation, including each internal collector inversion.

    A source-side variable means at or below this cut. A rising wire never
    goes down. Across an even cut no internal collector can be separated
    from its output. Across an odd cut it can be separated only in the
    direction from receiver to launch. That internal capacity is charged
    once per gate in the complete sweep and then removed from the wire bound.
    """
    slots = {}
    out, pin = {}, {}
    edges = []
    inf = 3*len(arcs) + 2*len(bounds) + 1

    def slot(node):
        return slots.setdefault(node, len(slots) + 2)

    def wire(u, v, weight):
        if u != v and u != 1 and v != 0:
            edges.append((u, v, weight))

    def contact(n, kind):
        a, b = bounds[n]
        if 2*b - kind <= level:
            return 0
        if 2*a - kind > level:
            return 1
        return slot((n, kind if level % 2 else 0))

    for a, b in arcs:
        if a not in out:
            out[a] = contact(a, 0)
        if b not in pin:
            pin[b] = contact(b, 1)
    for n in sorted(pin.keys() & out.keys()):
        wire(out[n], pin[n], inf)
        wire(pin[n], out[n], 1)
    priced = set()
    for a, b in arcs:
        u, v = out[a], pin[b]
        # A receiver at/below the section forces its source at/below too.
        wire(v, u, inf)
        if u == 1 or v == 0 or u == v:
            continue
        x, y = slot((a, 2)), slot((b, 3))
        for start, end in ((u, x), (y, v)):
            if (start, end) not in priced:
                wire(start, end, 1)
                priced.add((start, end))
        wire(x, y, inf)
    value, _ = collective_cut._solve(len(slots) + 2, edges)
    require(value < inf, "illegal downward flow")
    return value


def minimum(links, levels):
    starts = {a: p for a, _, p, _ in links}
    stops = {b: p for _, b, _, p in links}
    ranks = {a: p[1] // 2 for a, p in starts.items()}
    for b, p in stops.items():
        require(p[1] % 2 == 1 and ranks.setdefault(b, (p[1]+1)//2) * 2 == p[1]+1,
                "wrong collector height")
    arcs = [(a, b) for a, b, _, _ in links]
    ranges, moving = limits(arcs, ranks)
    pivots = set()
    for key in moving:
        span = sum(abs(starts[key][k] - stops[key][k]) for k in (0, 2))
        require(span in (0, 2), "wrong collector width")
        if span:
            pivots.add(key)
    horizontal = {}
    for name, axis in (("x", 0), ("z", 2)):
        a = {n: p[axis] // 2 for n, p in starts.items()}
        b = {n: p[axis] // 2 for n, p in stops.items()}
        require(all(p[axis] % 2 == 0 for p in (*starts.values(), *stops.values())),
                "off-grid frozen contact")
        points = sorted({v for table in (a, b) for n, v in table.items() if n not in moving})
        require(points, "absence of a frozen interface")
        radius_limit = max((*a.values(), *b.values())) - min((*a.values(), *b.values())) + 1
        data = []
        # Interior nodes are unconstrained on each section. The cut problem
        # changes only at the next frozen pin, so repeated sections share a flow.
        for lo, hi in pairwise(points):
            amount = radius.split(arcs, a, b, lo, moving, radius_limit, pivots=pivots)
            data.append([lo, hi, amount])
        horizontal[name] = data
        print("AXIS", name, len(data), sum((b-a)*c for a, b, c in data), flush=True)
    gross = sum((b-a)*c for data in horizontal.values() for a, b, c in data)
    # Each turn takes exactly one pitch in total, not a pitch on each axis.
    steps = max(0, gross - len(pivots))
    elevation = []
    for h, (y, z) in enumerate(pairwise(levels)):
        delta = (z-y) // 2
        require(z > y and (z-y) % 4 == 2 and (not h % 2 or delta == 1),
                "different electrode or tier pitch")
        value = vertical(arcs, ranges, h)
        elevation.append([h, delta, value])
    # Every transmitting contact must rise from the positive phase before
    # joining another source. Different launch contacts cannot share that rise.
    layered = sum(cost * gap for _, gap, cost in elevation) - len(moving)
    uniform = sum(cost for _, _, cost in elevation) - len(moving)
    return dict(launches=len(starts), collectors=len(stops), mobile=len(moving),
                movable_levels=sum(lo < hi for lo, hi in ranges.values()), turns=len(pivots),
                sections=horizontal, elevation=elevation, horizontal=steps, arcs=len(arcs),
                torches=max(layered, len(starts)), torches_no_shelves=max(uniform, len(starts)))


def _sum(data, remaining, reuse, with_shelves):
    repeaters = sum(row["horizontal"] for row in data)
    y = "torches" if with_shelves else "torches_no_shelves"
    torches = sum(row[y] for row in data)
    raw = remaining + 2*repeaters + 2*torches - sum(row["arcs"] for row in data)
    return dict(repeaters=repeaters, torches=torches, without_support=raw,
                minimum=raw + max(0, repeaters - reuse))


def run(source, folder, *, replay=False):
    source, folder = Path(source), Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    seal = io.read(source / "signoff.json")
    data = {key: digest(source / key) for key in ("layout.json", "process.json", "route.json")}
    require(all(seal["bindings"][k] == h for k, h in data.items()), "altered bound input")
    book = io.read(source / "route.json")
    layout = source / "layout.json"
    palette = io.read(source / "process.json")["palette"]
    counts = Counter(row[3].partition("[")[0] for row in budget.rows(layout))
    require(sum(counts.values()) == seal["blocks"] and palette["join"] != palette["gate"],
            "different technology or incomplete support count")
    remainder = seal["blocks"]
    reuse = counts[palette["gate"]]
    summary = {}
    for key, label, part in (("compute", "stages", book),
                             ("ingress", "ingress_stages", book["ingress"])):
        levels, links, paths = radius._read(part, list(budget.rows(layout, label)))
        reference = wiring_floor.cuts(links, levels)
        old = wiring_floor.occupancy(paths, levels, reference)
        current = minimum(links, levels)
        require(current["horizontal"] <= old["diodes"] and current["torches"] <= old["torches"],
                "unachievable original placement")
        remainder -= old["maximum_allocated"]
        summary[key] = io.freeze(folder / (key + ".json"), dict(**current, original=old), replay)
    result = dict(format="minechip/free-logic-placement-1", status="ANALYSIS",
                  signoff=digest(source / "signoff.json"), files=data, original=seal["blocks"],
                  remainder=remainder, reusable_supports=reuse,
                  current_shelves=_sum(summary.values(), remainder, reuse, True),
                  zero_extra_clearance=_sum(summary.values(), remainder, reuse, False),
                  decks={n: digest(folder / (n + ".json")) for n in summary})
    return io.freeze(folder / "result.json", result, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--replay", action="store_true")
    result = run(**vars(parser.parse_args(argv)))
    print(result["current_shelves"], result["zero_extra_clearance"])


if __name__ == "__main__":
    main()
