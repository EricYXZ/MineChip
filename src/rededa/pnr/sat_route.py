"""Native integer legalization of a negotiated-congestion floorplan.

Two same-plane conductors need different lanes or disjoint tap ranges.
Add separation rules only for actual overlaps in a proposed placement.
No voxel is waived: every model is finally checked by the independent grid
validator and is still subject to block-level extraction and RTL proof.
"""

from __future__ import annotations
from collections import defaultdict
from copy import copy
from math import isfinite
from time import monotonic
from ..synth.packing import Span
from .negotiated import Congested
from .track_constraints import TrackConstraints


class Orders:
    """Compatibility encoder for reproducing older external benchmark scripts."""

    def __init__(self, solver):
        self.s = solver
        self.n = 1
        self.s.add_clause([1])
        self.bounds = []
        self.base = []
        self.pref = []
        self.clauses = 1

    def var(self, lo, hi, start):
        i = len(self.bounds)
        if hi < lo:
            raise Congested("empty coordinate domain")
        self.bounds.append((lo, hi))
        self.base.append(self.n - lo)
        self.pref.append(start)
        self.n += hi - lo
        for v in range(lo + 2, hi + 1):
            self.add(-self.ge(i, v), self.ge(i, v - 1))
        return i

    def ge(self, i, k):
        a, b = self.bounds[i]
        if k <= a:
            return 1
        if k > b:
            return -1
        lit = self.base[i] + k
        return -lit if k <= self.pref[i] else lit

    def add(self, *lits):
        if 1 in lits:
            return
        self.s.add_clause([x for x in lits if x != -1])
        self.clauses += 1

    def lt(self, x, y, guard=1):
        # x < y if and only if for all k, x>=k implies y>=k+1.
        ax, bx = self.bounds[x]
        ay, by = self.bounds[y]
        if bx < ay:
            return
        if ax >= by or x == y:
            self.add(-guard)
            return
        for k in range(max(ax, ay), min(bx, by) + 1):
            self.add(-guard, -self.ge(x, k), self.ge(y, k + 1))

    def bit(self):
        self.n += 1
        return self.n

    def read(self, model, i):
        l, h = self.bounds[i]
        if l == h:
            return l
        while l < h:
            t = (l + h + 1) // 2
            b = self.ge(i, t)
            if abs(b) < len(model):
                flag = model[abs(b)] == b
            else:
                flag = b < 0
            if flag:
                l = t
            else:
                h = t - 1
        return l

    def no_overlap(self, a, b):
        # Either choice separates *all* endpoints of two collinear paths.
        guards = []
        for left, right in ((a[0], b[0]), (b[0], a[0]), (a[1], b[1]), (b[1], a[1])):
            if max(self.bounds[i][1] for i in left) < min(self.bounds[j][0] for j in right):
                raise AssertionError("solver reported a conflict between disjoint boxes")
            if max(self.bounds[i][0] for i in left) >= min(self.bounds[j][1] for j in right):
                continue
            if not set(left).isdisjoint(right):
                continue
            enable = self.bit()
            guards.append(enable)
            for i in left:
                for j in right:
                    self.lt(i, j, enable)
        self.add(*guards)


def neighborhoods(p, reach=8, depth=2, *, blocked_vias=None):
    """Union of geometric conflict windows. The returned tracks and exits
    are independently movable. All other intervals remain as obstacles."""
    from .legalize import conflicts

    if any(type(x) is not int or x < 0 for x in (reach, depth)):
        raise ValueError("expected nonnegative integer window reach and depth")
    centers = defaultdict(set)
    for (u, v), obstacles in (blocked_vias or {}).items():
        x, z = p.coord[v], p.coord[u]
        if (x, z) in obstacles:
            for level in range(max(0, u[0]-depth), min(p.plan.depth, v[0]+depth)+1):
                centers[level].add((x, z) if level % 2 else (z, x))
    for a, b, part in conflicts(p):

        def ends(k):
            points = [p.spans[k].launch]
            points.extend(p.coord[v] for v in (p.sinks[k] if part else p.sources[k]))
            if part and k in p.left:
                points.append(p.left[k])
            return min(points), max(points)

        alo, ahi = ends(a)
        blo, bhi = ends(b)
        along = (max(alo, blo) + min(ahi, bhi)) // 2
        x, z = (p.coord[a], along) if a[0] % 2 else (along, p.coord[a])
        for level in range(max(0, a[0] - depth), min(p.plan.depth, a[0] + depth) + 1):
            centers[level].add((x, z) if level % 2 else (z, x))
    tracks = set()
    exits = set()
    for k in p.keys:
        d = k[0]
        span = p.spans[k]
        for lane, axis in centers[d]:
            if abs(lane - p.coord[k]) > reach:
                continue
            if span.lo - reach <= axis <= span.hi + reach:
                tracks.add(k)
            if d and abs(span.launch - axis) <= reach:
                exits.add(k)
    return tracks, exits


def _overlaps(groups):
    """Sweep closed intervals, retaining the farthest contact in each lane."""
    for items in groups:
        stop = owner = -1
        for low, high, idx in sorted(items):
            if low <= stop:
                yield min(owner, idx), max(owner, idx)
            if high > stop:
                stop, owner = high, idx


def _project(shapes, indices, coord):
    lanes = defaultdict(list)
    for index in indices:
        plane, lane, points = shapes[index]
        ends = [coord[i] for i in points]
        lanes[plane, coord[lane]].append((min(ends), max(ends), index))
    return lanes


class _Impact:
    """Estimate new shorts on both projections of every displaced net.

    A neighboring collector tap can grow even when the original wire gets
    shorter. Use the last full placement as a price map for branch ordering
    only. Every resulting model is still swept for exact intersections.
    """

    def __init__(self, shapes, dynamic, active, obstacles):
        self.shapes = shapes
        self.obstacles = obstacles
        self.lanes = {}
        self.affected = defaultdict(list)
        for ix in dynamic:
            _, lane, contacts = shapes[ix]
            for v in (lane, *contacts):
                if v in active:
                    self.affected[v].append(ix)

    def __call__(self, coord, group, lower, bound):
        changed = {i for i in group if (coord[i] < bound if lower else coord[i] > bound)}
        affected = {ix for v in changed for ix in self.affected[v]}
        hits = added = 0
        for ix in affected:
            plane, lane, points = self.shapes[ix]
            key = (plane, bound if lane in changed else coord[lane])
            ends = [bound if i in changed else coord[i] for i in points]
            lo, hi = min(ends), max(ends)
            old = [coord[i] for i in points]
            added += hi - lo - (max(old) - min(old))
            for start, stop, other in self.lanes.get(key, self.obstacles.get(key, ())):
                if other not in affected and lo <= stop and hi >= start:
                    hits += 1
        return hits, added


def _verify_solution(problem, coord):
    """Check the solver witness independently of its propagation trail."""
    if len(coord) != len(problem.low) or any(
        type(v) is not int or not lo <= v <= hi
        for v, lo, hi in zip(coord, problem.low, problem.high, strict=True)
    ):
        raise ValueError("track solver returned a coordinate outside its domain")
    for alternatives in problem.rules:
        if not any(
            max(coord[i] for i in left) < min(coord[i] for i in right)
            for left, right in alternatives
        ):
            raise ValueError("track solver violated a separation rule")


def _install(p, slots, starts, coord, stats, problem):
    """Publish all channel coordinates together, after independent validation."""
    trial = copy(p)
    trial.coord = {k: coord[slots[k]] for k in p.keys}
    trial.turn = {}
    trial.spans = {}
    for k in p.keys:
        d, i = k
        if not d:
            if k in starts:
                # A pin without loads still occupies one complete landing site.
                pos = coord[starts[k]]
                trial.spans[k] = Span(pos, pos, pos, pos)
            else:
                trial.spans[k] = trial.span(k)
            continue
        pos = coord[starts[k]]
        contacts = [trial.coord[t] for t in trial.neighbors(k)]
        if k in trial.left:
            contacts.append(trial.left[k])
        bend = 0
        if trial.plan.rows[d][i].inv:
            src = [trial.coord[v] for v in trial.sources[k]]
            if max(src) < pos:
                bend = 1
            elif pos < min(src):
                bend = -1
            else:
                raise ValueError(f"torch launch crosses its collector at {k}")
            trial.turn[k] = bend
        contacts.append(pos)
        trial.spans[k] = Span(min(contacts), max(contacts), pos - bend, pos)
    trial.validate()
    problem.check_time()
    p.coord, p.spans, p.turn = trial.coord, trial.spans, trial.turn
    p.length = sum(s.hi - s.lo + 1 for s in trial.spans.values())
    p.collisions = 0
    p.sat_stats = stats
    return p


def legalize(p, radius=3, *, budget_s=20, verbose=False, solver="native", window=None,
             blocked_vias=None, locked=(), max_nodes=None):
    """Resolve residual collisions with MineChip's integer track solver.

    Old solver names remain valid for replaying existing call sites. They
    all run the same native channel algorithm, with no external fallback.
    """
    if solver not in ("native", "minisat22", "glucose42"):
        raise ValueError(f"unsupported track solver {solver!r}")
    if type(radius) is not int or radius < 0:
        raise ValueError("expected a nonnegative track radius")
    if type(budget_s) not in (float, int) or not isfinite(budget_s):
        raise ValueError("expected a finite routing time budget")
    f = TrackConstraints(monotonic() + budget_s, max_nodes=max_nodes)
    f.check_time()
    nx, nz = p.grid
    if any(type(n) is not int or n <= 0 for n in (nx, nz)):
        raise ValueError("expected positive integer track dimensions")
    keys = set(p.keys)
    locked = frozenset(locked)
    if not locked <= keys:
        raise ValueError("unknown frozen track")
    if (
        len(keys) != len(p.keys)
        or keys != p.coord.keys()
        or keys != p.spans.keys()
        or not p.fixed.keys() <= keys
        or not p.left.keys() <= keys
    ):
        raise ValueError("inconsistent routing keys or fixed contacts")
    for k in p.keys:
        x = p.coord[k]
        if type(x) is not int or not 0 <= x < (nx if k[0] % 2 else nz):
            raise ValueError(f"invalid seed lane at {k}")
        if k in p.fixed and (type(p.fixed[k]) is not int or x != p.fixed[k]):
            raise Congested(f"moved fixed lane {k}")
    if window is not None:
        if not isinstance(window, (tuple, list)) or len(window) > 2:
            raise ValueError("expected a track window (reach, depth)")
        tracks, exits = neighborhoods(p, *window, blocked_vias=blocked_vias)
    constants = {}

    def position(x, width, movable):
        if type(x) is not int:
            raise ValueError("expected an integer channel position")
        r = radius if movable else 0
        low, high = max(0, x - r), min(width - 1, x + r)
        if low > high:
            raise Congested("empty coordinate domain")
        if low < high:
            return f.var(low, high, x)
        if low not in constants:
            constants[low] = f.var(low, low, low)
        return constants[low]

    slots, starts, shapes = {}, {}, []
    for k in p.keys:
        movable = k not in p.fixed and k not in locked and (window is None or k in tracks)
        slots[k] = position(p.coord[k], nx if k[0] % 2 else nz, movable)
    for k in p.keys:
        d, i = k
        width = nz if d % 2 else nx
        incoming = tuple(dict.fromkeys(slots[v] for v in p.sources[k]))
        outgoing = [slots[v] for v in p.sinks[k]]
        if k in p.left:
            outgoing.append(position(p.left[k], width, False))
        if d or not outgoing:
            # Inverting cells need the two side torches strictly outside
            # *all* collector contacts. Either polarity of the bend is legal.
            movable = k not in locked and (window is None or k in exits or (not d and k in tracks))
            t = starts[k] = position(p.spans[k].launch, width, movable)
            if d:
                if p.plan.rows[d][i].inv:
                    f.disjoin((incoming, (t,)), ((t,), incoming))
                shapes.append((2 * d - 1, slots[k], (*incoming, t)))
            outgoing.append(t)
        shapes.append((2 * d, slots[k], tuple(dict.fromkeys(outgoing))))

    # Fixed geometry is shared between passes, including projections from
    # outside an optional search window. Space is linear in wire intervals.
    active = {i for i, (a, b) in enumerate(zip(f.low, f.high)) if a != b}
    dynamic, frozen = [], []
    for ix, (_, lane, points) in enumerate(shapes):
        (dynamic if lane in active or not active.isdisjoint(points) else frozen).append(ix)
    obstacles = _project(shapes, frozen, f.pref)
    if any(_overlaps(obstacles.values())):
        raise Congested("unmovable track conflict")
    cuts = set()
    # A through-via is the intersection of a lower X rail and an upper Z
    # collector. Exclude each forbidden point lazily, in either dimension.
    vias = [(slots[v], slots[u], obstacles) for (u, v), obstacles in (blocked_vias or {}).items()]
    via_cuts = set()
    coord = None
    for iteration in range(120):
        coord = f.solve(coord)
        f.check_time()
        if coord is None:
            raise Congested(f"no routing within ±{radius} tracks")
        _verify_solution(f, coord)
        groups = _project(shapes, dynamic, coord)
        for lane, intervals in groups.items():
            intervals.extend(obstacles.get(lane, ()))
        hits = sorted(_overlaps(groups.values()))
        blocked = [(a, b, coord[a], coord[b]) for a, b, forbidden in vias
                   if (coord[a], coord[b]) in forbidden]
        f.check_time()
        if verbose:
            print(
                "native tracks",
                iteration,
                "conflicts",
                len(hits),
                "cuts",
                len(cuts),
                "variables",
                len(f.pref),
                "rules",
                len(f.rules),
                "nodes",
                f.nodes,
                flush=True,
            )
        if not hits and not blocked:
            stats = dict(
                solver="native-interval",
                variables=len(f.pref),
                clauses=len(f.rules),
                iterations=iteration + 1,
                cuts=len(cuts),
                radius=radius,
                nodes=f.nodes,
                backjumps=f.backjumps,
            )
            if window is not None:
                stats.update(window=window, movable=len(active), frozen_shapes=len(frozen))
            if vias:
                stats.update(crossings=len(vias),via_cuts=len(via_cuts))
            return _install(p, slots, starts, coord, stats, f)
        if f.impact is None:
            f.impact = _Impact(shapes, dynamic, active, obstacles)
        f.impact.lanes = groups
        for a,b,x,z in blocked:
            if (a,b,x,z) in via_cuts:
                raise AssertionError("unsatisfied via clearance")
            via_cuts.add((a,b,x,z))
            ix, iz = position(x, nx, False), position(z, nz, False)
            f.disjoin(((a,), (ix,)), ((ix,), (a,)), ((b,), (iz,)), ((iz,), (b,)))
        if len(coord) < len(f.pref):
            coord = [*coord, *f.pref[len(coord):]]
        for a, b in hits:
            if (a, b) in cuts:
                raise AssertionError("unsatisfied conductor separation")
            cuts.add((a, b))
            _, x, left = shapes[a]
            _, y, right = shapes[b]
            # Differ the tracks or order ALL endpoints on their shared track.
            f.disjoin(((x,), (y,)), ((y,), (x,)), (left, right), (right, left))
    raise TimeoutError("native channel separation iteration budget")
