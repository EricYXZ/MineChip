"""Optional final squeeze of the closed-loop counter, after the base route.

Slide apart two high-fanout control groups and solve the last collision in
a bounded (X, Z, logic depth) window. The exact constraints use the core
integer channel legalizer. All data outside the window stays
immutable. The independent full-grid validator remains the release gate.
"""

from rededa.legalize import conflicts
from rededa.negotiated import Congested
from rededa.sat_route import legalize

# Pass parameters are in the same order as compact_boards.json.
PASSES = (
    (52, 52, 931, 825, 1, 4, 0, 18, 17, 4, 9, 15),
    (52, 52, 670, 940, 1, 1, 2, 18, 25, 6, 16, 15),
    (52, 52, 914, 550, 0, 1, 0, 8, 17, 11, 12, 15),
    (52, 52, 270, 825, 0, 4, 0, 18, 17, 11, 14, 15),
    (52, 51, 405, 650, 2, 1, 1, 18, 17, 6, 16, 15),
    (52, 51, 544, 550, 2, 1, 1, 18, 17, 11, 7, 9),
    (52, 51, 570, 940, 0, 4, 1, 18, 17, 4, 7, 15),
    (52, 51, 274, 700, 2, 1, 0, 18, 17, 6, 14, 11),
    (52, 51, 305, 570, 2, 4, 1, 18, 17, 9, 14, 9),
    (52, 51, 336, 570, 2, 1, 2, 18, 17, 6, 14, 11),
    (52, 51, 367, 570, 2, 4, 0, 18, 17, 9, 14, 9),
)


def stagger(p, stage=9, distance=8):
    # Two controls have almost identical fanout, the third one supplies
    # the other set of products. Make space between these two groups.
    ranked = sorted((k for k in p.keys if k[0] == stage), key=lambda k: (-len(p.sinks[k]), k))
    leader, partner, independent = ranked[:3]
    center = p.coord[independent]
    split = center + distance // 2
    for k in ranked:
        x = p.coord[k]
        if x >= center:
            x = min(p.grid[0] - 1, x + distance)
            p.coord[k] = x - min(distance, max(0, (x - split) // 2))
    limits = {independent: (center + distance, center + distance)}
    for k in (leader, partner):
        limits[k] = (max(1, p.coord[k] - 1), min(center - 1, p.coord[k] + 1))
    return limits


def center_of_overlap(p, pair):
    a, b, part = pair

    def extent(k):
        terms = [p.spans[k].launch] + [p.coord[v] for v in (p.sinks[k] if part else p.sources[k])]
        if part and k in p.left:
            terms.append(p.left[k])
        return min(terms), max(terms)

    a0, a1 = extent(a)
    b0, b1 = extent(b)
    t = (max(a0, b0) + min(a1, b1)) // 2
    lane = p.coord[a]
    return (a[0], lane, t) if a[0] % 2 else (a[0], t, lane)


def repair(p, radius=3, depth=2, reach=9, budget_s=20):
    remaining = conflicts(p)
    if not remaining:
        p.validate()
        p.collisions = 0
        return {"iterations": 0}
    if len(remaining) != 1:
        raise Congested("single-window repair requires one remaining conflict")
    d0, x0, z0 = center_of_overlap(p, remaining[0])
    legalize(p, radius, budget_s=budget_s, window=(reach, depth))
    return {
        "movable": p.sat_stats["movable"],
        "iterations": p.sat_stats["iterations"],
        "clauses": p.sat_stats["clauses"],
        "center": [x0, d0, z0],
        "radius": radius,
        "reach": reach,
        "depth": depth,
    }
