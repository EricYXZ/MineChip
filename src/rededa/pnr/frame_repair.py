"""Separate residual overlaps without adding a single track to the frame.

A one-site displacement has a sparse set of mandatory followers. A contact
moving into a full lane must carry the intersecting intervals with it. At a
perpendicular stage it is only an endpoint, so a neighbouring interval moves
only when the endpoint would extend into it. Forward and reverse closures
allow vacancies on either side of a crowded bus to be used.
"""

from __future__ import annotations

from collections import defaultdict
from copy import copy

from ..synth.packing import Span
from .legalize import conflicts
from .terrace import crossings


def _pins(pack, k, part):
    pins = [(pack.spans[k].launch, k)]
    neighbors = pack.sinks[k] if part else pack.sources[k]
    pins.extend((pack.coord[v], v) for v in neighbors)
    if part and k in pack.left:
        pins.append((pack.left[k], None))
    return pins


class _Axis:
    def __init__(self, pack, axis):
        self.axis = axis
        self.plus, self.minus = defaultdict(set), defaultdict(set)
        self.fixed = {1: {None}, -1: {None}}
        last = pack.grid[axis] - 1
        for d, row in enumerate(pack.plan.rows):
            lanes = (defaultdict(list), defaultdict(list))
            lateral = d % 2 != axis
            for n in row:
                k = d, n
                lane, span = pack.coord[k], pack.spans[k]
                where = lane if lateral else span.launch
                if (lateral and k in pack.fixed) or (not lateral and not d and k in pack.left):
                    self.fixed[1].add(k)
                    self.fixed[-1].add(k)
                if where == 0:
                    self.fixed[-1].add(k)
                if where == last:
                    self.fixed[1].add(k)
                if not lateral and span.step:
                    for v in pack.sources[k]:
                        if span.launch - pack.coord[v] == span.step:
                            self.edge(v, k) if span.step > 0 else self.edge(k, v)
                for part in (0, 1) if d else (1,):
                    pins = _pins(pack, k, part)
                    lo, hi = min(a for a, _ in pins), max(a for a, _ in pins)
                    lanes[part][lane].append((lo, hi, k, pins))
            for plane in lanes:
                for lane, runs in plane.items():
                    if lateral:
                        adjacent = plane.get(lane + 1, ())
                        for a, b, k, _ in runs:
                            for c, e, other, _ in adjacent:
                                if a <= e and c <= b:
                                    self.edge(k, other)
                    else:
                        ends = defaultdict(list)
                        for _, hi, _, pins in runs:
                            ends[hi].extend(i for x, i in pins if x == hi)
                        for lo, _, _, pins in runs:
                            for i in ends.get(lo - 1, ()):
                                for x, j in pins:
                                    if x == lo:
                                        self.edge(i, j)
        for (a, b), mask in crossings(pack).items():
            x, z = pack.coord[b], pack.coord[a]
            for step in (1, -1):
                if (x + step * (1 - axis), z + step * axis) in mask:
                    self.fixed[step].add(a if axis else b)

    def edge(self, a, b):
        if a != b:
            self.plus[a].add(b)
            self.minus[b].add(a)

    def closure(self, start, forbidden, step):
        edges = self.plus if step > 0 else self.minus
        seen = set(start)
        pending = list(seen)
        while pending:
            u = pending.pop()
            if u in self.fixed[step] or u in forbidden:
                return None
            for v in edges.get(u, ()):
                if v not in seen:
                    seen.add(v)
                    pending.append(v)
        return seen


def _move(pack, keys, axis, step):
    q = copy(pack)
    q.coord = pack.coord.copy()
    q.spans = pack.spans.copy()
    changed = set(keys)
    for k in keys:
        if k[0] % 2 != axis:
            q.coord[k] += step
            changed.update(pack.neighbors(k))
    for k in changed:
        old = pack.spans[k]
        x = old.launch + (step if k in keys and k[0] % 2 == axis else 0)
        pins = [x, *(q.coord[v] for v in pack.neighbors(k))]
        if k in pack.left:
            pins.append(pack.left[k])
        q.spans[k] = Span(min(pins), max(pins), x - old.step, x)
    return q


def repair(pack, *, limit=12):
    """Commit only independently legal, strictly improving displacements."""
    hits = set(conflicts(pack))
    if not hits or len(hits) > limit:
        return None
    current = pack
    while hits:
        proposals = []
        graphs = {}
        for a, b, part in sorted(hits):
            lateral = 1 - a[0] % 2

            def offer(axis, start, forbidden, step):
                if axis not in graphs:
                    graphs[axis] = _Axis(current, axis)
                keys = graphs[axis].closure(start, forbidden, step)
                if keys:
                    proposals.append((len(keys), axis, step, keys))

            for left, right in ((a, b), (b, a)):
                for step in (-1, 1):
                    offer(lateral, (left,), (right,), step)
                first, other = _pins(current, left, part), _pins(current, right, part)
                edge = max(x for x, _ in first)
                if edge == min(x for x, _ in other):
                    low = {k for x, k in first if x == edge}
                    high = {k for x, k in other if x == edge}
                    offer(1 - lateral, low, high, -1)
                    offer(1 - lateral, high, low, 1)
        for _, axis, step, keys in sorted(proposals, key=lambda move: move[:3]):
            q = _move(current, keys, axis, step)
            after = set(conflicts(q))
            if after < hits:
                current, hits = q, after
                break
        else:
            return None
    current.validate()
    current.collisions = 0
    current.length = sum(span.hi - span.lo + 1 for span in current.spans.values())
    return current
