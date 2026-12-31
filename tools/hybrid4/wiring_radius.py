"""How much of a signed board can a bounded gate displacement possibly remove?

The experiment holds every cut function, rank, external terminal and
non-mesh allocation fixed. It allows simultaneous X/Z displacements of
*all* interior gates, ignoring collisions and the global consistency of
different cutting planes. Both terminals of each moved cell must stay
within the given radius of their original projections, in two-block pitches.
The result is a lower bound only under that explicitly bounded model.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from itertools import pairwise
from pathlib import Path

from rededa.pnr.checkpoint import _directions
from tools.weave3_micro.meter import digest, require
from . import collective_cut, lab_io as io, mesh_rescue_budget as budget, wiring_floor


def split(arcs, launch, receiver, low, movable, radius, *, pivots=()):
    """One boundary. Each long arc can pay from the source OR collector tree.

    A wire joining opposite sides crosses the split in its directed sense.
    The finite arcs at the two ends pay once for the active tree direction.
    Infinite links force every separated pair to pay on at least one end.
    An inverted side cell may put its terminals on opposite sides. We charge
    for this split in both directions, then remove the one-pitch allowance
    once per physical cell after summing the independent cuts.
    """
    slots = {}
    rows = []
    hard = set()
    seen = set()
    inf = 2 * len(arcs) + len(movable) + len(launch) + 1

    def slot(key):
        return slots.setdefault(key, len(slots) + 2)

    def point(k, x, which):
        spread = radius if k in movable else 0
        if x - spread > low:
            return 0
        if x + spread <= low:
            return 1
        return slot((k, which))

    def use(a, b):
        if (a, b) not in seen and a != b and a != 1 and b != 0:
            rows.append((a, b, 1))
            seen.add((a, b))

    outputs = {k: point(k, x, 0) for k, x in launch.items()}
    inputs = {k: point(k, x, int(k in pivots or (k in launch and launch[k] != x)))
              for k, x in receiver.items()}
    # Two fixed crossing cells are two different pieces of hardware even
    # if contraction maps their two endpoints to the same pair of constants.
    for k in sorted(launch.keys() & receiver.keys()):
        p, q = outputs[k], inputs[k]
        if p != q:
            rows.extend(((p, q, 1), (q, p, 1)))
    for a, b in arcs:
        p, q = outputs[a], inputs[b]
        if p == q:
            continue
        if p != 1 and q != 0:
            x, y = slot((a, 2)), slot((b, 3))
            use(p, x)
            hard.add((x, y))
            use(y, q)
        if q != 1 and p != 0:
            x, y = slot((a, 4)), slot((b, 5))
            use(q, y)
            hard.add((y, x))
            use(x, p)
    rows.extend((a, b, inf) for a, b in sorted(hard))
    cost, side = collective_cut._solve(len(slots) + 2, rows)
    require(cost < inf and all(a not in side or b in side for a, b in hard),
            "displacement bound used an illegal tree crossing")
    return cost


def plane(arcs, start, end, movable, radius):
    require(type(radius) is int and radius >= 0 and movable <= start.keys() & end.keys(),
            "invalid radius or noninternal gate")
    poses = [*start.values(), *end.values()]
    gaps = {k: abs(start[k] - end[k]) for k in start.keys() & end.keys()}
    require(max(gaps.values(), default=0) <= 1, "unrecognized cell pitch")
    bands = [[k, split(arcs, start, end, k, movable, radius)]
             for k in range(min(poses), max(poses))]
    paid = sum(x for _, x in bands)
    return dict(cuts=bands, total=paid, electrode_allowance=sum(gaps.values()),
                steps=max(0, paid - sum(gaps.values())))


def _read(book, layers):
    """Use only real, checked poses and directed path steps from route.json."""
    poses = {}
    for d, n, lane, out, step in book["keys"]:
        require((d, n) not in poses and step in (-1, 0, 1), "invalid landing")
        x, z = (lane, out) if d % 2 else (out, lane)
        u, v = (lane, out-step) if d % 2 else (out-step, lane)
        poses[d, n] = (2*x, 2*d, 2*z), (2*u, 2*d-1, 2*v)
    levels = [s["y"] for s in layers]
    planes = [levels[(d+1)//2] - 2*(d % 2) for d in range(2*len(levels)-1)]
    directions = _directions()
    links, paths = [], []
    for d, n, t, m, x, h, z, moves in book["mesh"]["paths"]:
        a, b = (d, n), (t, m)
        path = [(x, h, z)]
        for step in moves:
            dx, dh, dz = directions[step]
            x, h, z = x+dx, h+dh, z+dz
            path.append((x, h, z))
        require(poses[a][0] == path[0] and poses[b][1] == path[-1] and d < t
                and len(path) == len(set(path)), "different contact or cyclic path")
        links.append((a, b, path[0], path[-1]))
        paths.append(path)
    require(len(links) == len(set(links)), "duplicate native connection")
    return planes, links, paths


def _vertical(links, levels):
    """A new launch cannot be shared with another source before its first inversion."""
    cuts = defaultdict(list)
    for a, b, start, end in links:
        for height in range(start[1], end[1]):
            cuts[height].append((a, b, height == start[1]))
    data = []
    for h, terms in sorted(cuts.items()):
        fresh = {a for a, _, immediate in terms if immediate}
        rest = [(a, b) for a, b, _ in terms if a not in fresh]
        other = wiring_floor.matching(rest)
        cost = (levels[h+1] - levels[h]) // 2
        require(cost >= 1 and cost % 2 == 1, "different vertical parity")
        data.append([h, len(fresh), other, cost])
    return dict(cuts=data, torches=sum((f + m)*cost for _, f, m, cost in data))


def analyze(book, layers, radii):
    levels, links, paths = _read(book, layers)
    base = wiring_floor.cuts(links, levels)
    old = wiring_floor.occupancy(paths, levels, base)
    vertical = _vertical(links, levels)
    require(base["minimum_torches"] <= vertical["torches"] <= old["torches"],
            "vertical cross-check disagrees with observed circuit")
    arcs = [(a, b) for a, b, _, _ in links]
    starts = {a: p for a, _, p, _ in links}
    stops = {b: q for _, b, _, q in links}
    mobile = starts.keys() & stops.keys()
    data = {}
    for radius in radii:
        axes = {}
        for name, k in (("X", 0), ("Z", 2)):
            a = {n: p[k] // 2 for n, p in starts.items()}
            b = {n: p[k] // 2 for n, p in stops.items()}
            segment = plane(arcs, a, b, mobile, radius)
            if radius == 0:
                require(2 * segment["steps"] == sum(t[2] for t in base["crossings"][name]),
                        "fixed cut disagrees with maximum matching")
            axes[name] = segment
        count = sum(v["steps"] for v in axes.values())
        require(count <= old["diodes"], "projection exceeds existing wires")
        # Each pair of pitch terminals separated by a cut contributes both
        # adjacent block boundaries. A two- or three-cell hop uses at least
        # one diode per two blocks. Both endpoints live on the pitch grid.
        minimum = 2*count + 2*vertical["torches"] - len(links)
        data[str(radius)] = dict(axes=axes, horizontal=count, without_support=max(0, minimum))
        print("RADIUS", radius, "steps", count, "torches", vertical["torches"], flush=True)
    return dict(arcs=len(links), movable=len(mobile), old=old, vertical=vertical, cases=data)


def run(source, folder, *, replay=False, extended=False):
    source, folder = Path(source), Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    book = io.read(source / "route.json")
    if replay:
        extended = "free_radius" in io.read(folder / "result.json")
    radii = (0, 1, 2, 4, 8)
    if extended:
        bound = max(*book["grid"][:2], *book["ingress"]["grid"][:2])
        require(bound > 0, "empty fixed frame")
        radii = tuple(sorted({*radii, 16, 32, bound}))
    seal = io.read(source / "signoff.json")
    recipe = io.read(source / "process.json")
    files = {k: digest(source / k) for k in ("layout.json", "route.json", "process.json")}
    require(all(seal["bindings"][name] == sha for name, sha in files.items()),
            "altered signed placement")
    layout = source / "layout.json"
    palette = recipe["palette"]
    materials = Counter(row[3].partition("[")[0] for row in budget.rows(layout))
    require(sum(materials.values()) == seal["blocks"] and palette["join"] != palette["gate"],
            "unverified physical support inventory")
    capacity = materials[palette["gate"]]
    decks = {}
    for name, index, part in (("compute", "stages", book),
                              ("ingress", "ingress_stages", book["ingress"])):
        data = analyze(part, list(budget.rows(layout, index)), radii)
        decks[name] = io.freeze(folder / (name + ".json"), data, replay)
    rest = seal["blocks"] - sum(d["old"]["maximum_allocated"] for d in decks.values())
    estimates = []
    for radius in radii:
        cases = [d["cases"][str(radius)] for d in decks.values()]
        count = sum(c["horizontal"] for c in cases)
        wire = sum(c["without_support"] for c in cases)
        # An existing support is accepted only when it is a gate block.
        # Give the new routes every gate in the board for free, even when
        # unreachable. Each is underneath at most one horizontal diode.
        bound = rest + wire + max(0, count - capacity)
        estimates.append(dict(radius=radius, without_support=rest + wire, minimum=bound))
    require(all(a["minimum"] >= b["minimum"] for a, b in pairwise(estimates))
            and estimates[0]["minimum"] <= seal["blocks"], "bound is inconsistent")
    result = dict(format="minechip/bounded-displacement-1", status="ANALYSIS",
                  signoff=digest(source / "signoff.json"), files=files,
                  original=seal["blocks"], remainder=rest, reusable_supports=capacity,
                  estimates=estimates, decks={n: digest(folder / (n + ".json")) for n in decks})
    if extended:
        # Every mobile terminal is a free Boolean variable on every sampled
        # cut. No cross-section can restrict it to either side of the cut.
        for deck in decks.values():
            for term in deck["cases"][str(max(radii))]["axes"].values():
                require(len(term["cuts"]) <= max(radii), "not an unrestricted projection")
        result["free_radius"] = max(radii)
    return io.freeze(folder / "result.json", result, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    p.add_argument("--extended", action="store_true", help="also relax all horizontal cell locations")
    result = run(**vars(p.parse_args(argv)))
    print(result["estimates"])


if __name__ == "__main__":
    main()
