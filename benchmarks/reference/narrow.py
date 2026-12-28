"""Optional final squeeze of the closed-loop counter, after the base route.

Slide apart two high-fanout control groups and solve the last collision in
a bounded (X, Z, logic depth) window. The exact constraints use the same
order encoding as the core SAT legalizer. All data outside the window stays
immutable. The independent full-grid validator remains the release gate.
"""

from time import monotonic

from rededa.legalize import conflicts
from rededa.negotiated import Congested
from rededa.packing import Span
from rededa.sat_route import Orders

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
    ranked = sorted(
        (k for k in p.keys if k[0] == stage), key=lambda k: (-len(p.sinks[k]), k)
    )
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
        terms = [p.spans[k].launch] + [
            p.coord[v] for v in (p.sinks[k] if part else p.sources[k])
        ]
        if part and k in p.left:
            terms.append(p.left[k])
        return min(terms), max(terms)

    a0, a1 = extent(a)
    b0, b1 = extent(b)
    t = (max(a0, b0) + min(a1, b1)) // 2
    lane = p.coord[a]
    return (a[0], lane, t) if a[0] % 2 else (a[0], t, lane)


def repair(p, radius=3, depth=2, reach=9, budget_s=20):
    from pysat.solvers import Solver

    remaining = conflicts(p)
    if not remaining:
        p.validate()
        p.collisions = 0
        return {"iterations": 0}
    if len(remaining) != 1:
        raise Congested("single-window repair requires one remaining conflict")
    d0, x0, z0 = center_of_overlap(p, remaining[0])
    nx, nz = p.grid
    pitch = max(nx, nz)
    deadline = monotonic() + budget_s
    with Solver(name="minisat22") as sat:
        f = Orders(sat)
        fixed, lanes, starts, steps = {}, {}, {}, {}
        live = []

        def var(value, size=0, r=0):
            if not r:
                if value not in fixed:
                    fixed[value] = f.var(value, value, value)
                return fixed[value]
            index = f.var(max(0, value - r), min(size - 1, value + r), value)
            live.append(index)
            return index

        # A moved lane can affect only its own layer and the two neighboring
        # projections. Include one fixed halo to preserve external contacts.
        keys = [k for k in p.keys if abs(k[0] - d0) <= depth + 1]
        for k in keys:
            d = k[0]
            span = p.spans[k]
            u, v = (x0, z0) if d % 2 else (z0, x0)
            inside = (
                abs(d - d0) <= depth
                and abs(u - p.coord[k]) <= reach
                and max(0, span.lo - v, v - span.hi) <= reach
            )
            r = radius if inside and k not in p.fixed else 0
            lanes[k] = var(p.coord[k], nx if d % 2 else nz, r)
            if d:
                r = radius if inside and abs(span.launch - v) <= reach else 0
                starts[k] = var(span.launch, nz if d % 2 else nx, r)

        def lane(k):
            return lanes[k] if k in lanes else var(p.coord[k])

        active = set(live)
        frozen, dynamic, shapes = {}, [], []
        for k in keys:
            d = k[0]
            slot = lanes[k]
            incoming = [lane(v) for v in p.sources[k]]
            outgoing = [lane(v) for v in p.sinks[k]]
            if k in p.left:
                outgoing.append(var(p.left[k]))
            if d:
                t = starts[k]
                step = p.spans[k].step
                if step and (t in active or any(v in active for v in incoming)):
                    positive = f.bit() * (1 if step < 0 else -1)
                    steps[k] = positive
                    for v in incoming:
                        f.lt(v, t, positive)
                        f.lt(t, v, -positive)
                incoming.append(t)
                outgoing.append(t)
            for plane, terms in enumerate((incoming, outgoing), start=2 * d):
                if not terms:
                    continue
                index = len(shapes)
                shapes.append((plane, (slot,), tuple(dict.fromkeys(terms))))
                if slot in active or any(v in active for v in terms):
                    dynamic.append(index)
                else:
                    points = [f.pref[v] for v in terms]
                    base = (plane * pitch + f.pref[slot]) * pitch
                    for cell in range(base + min(points), base + max(points) + 1):
                        frozen[cell] = index
        cuts = set()
        coord = f.pref.copy()
        for iteration in range(160):
            if monotonic() > deadline:
                raise TimeoutError("local SAT deadline exceeded")
            sat.conf_budget(12000)
            if not sat.solve_limited():
                raise Congested("local SAT did not close")
            model = [0] + sat.get_model()
            for i in live:
                coord[i] = f.read(model, i)
            boxes, hits = {}, set()
            for ix in dynamic:
                plane, track, points = shapes[ix]
                base = (plane * pitch + coord[track[0]]) * pitch
                ends = [coord[j] for j in points]
                for cell in range(base + min(ends), base + max(ends) + 1):
                    prev = boxes.get(cell, frozen.get(cell))
                    if prev is not None:
                        hits.add((min(prev, ix), max(prev, ix)))
                    boxes[cell] = ix
            if not hits:
                break
            for a, b in sorted(hits):
                if (a, b) in cuts:
                    raise ValueError("unresolved SAT cut")
                cuts.add((a, b))
                f.no_overlap(shapes[a][1:], shapes[b][1:])
        else:
            raise Congested("local SAT iteration limit")
        for k, i in lanes.items():
            p.coord[k] = coord[i]
        for k in keys:
            if not k[0]:
                p.spans[k] = p.span(k)
                continue
            t = coord[starts[k]]
            step = p.spans[k].step
            if k in steps:
                a = steps[k]
                step = 1 if model[abs(a)] == a else -1
                p.turn[k] = step
            contacts = [p.coord[v] for v in p.neighbors(k)] + [t]
            if k in p.left:
                contacts.append(p.left[k])
            p.spans[k] = Span(min(contacts), max(contacts), t - step, t)
        p.place_unused()
        p.validate()
        p.collisions = 0
        return {
            "movable": len(live),
            "iterations": iteration + 1,
            "clauses": f.clauses,
            "center": [x0, d0, z0],
            "radius": radius,
            "reach": reach,
            "depth": depth,
        }
