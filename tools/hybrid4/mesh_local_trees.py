"""Shorten indivisible, directed branches between existing forks and merges.

Each graph edge belongs to exactly one maximal unbranched chain. A chain
can occur in many source/sink paths. Replacing it once, then splicing the
same geometry into every owner path, preserves the exact set of terminals
and the phase and position of every fork and multi-source join.
"""

from __future__ import annotations

from collections import defaultdict
from functools import lru_cache

from rededa.pnr import mesh_route as mr

from .mesh_local_fold import Slots, _cells


def _chains(paths):
    previous, following = defaultdict(set), defaultdict(set)
    endpoints = set()
    for path in paths:
        endpoints.update((path[0], path[-1]))
        for p, q in zip(path, path[1:]):
            previous[q].add(p)
            following[p].add(q)
    endpoints.update(
        p for p in previous.keys() | following.keys()
        if len(previous[p]) != 1 or len(following[p]) != 1
    )
    chains = {}
    for start in sorted(endpoints):
        for target in sorted(following[start]):
            path = [start, target]
            while target not in endpoints:
                target = next(iter(following[target]))
                path.append(target)
            chains[start, path[1]] = path
    return chains


def _proposals(path, depth, lifts, odd):
    """Try strict physical repeater savings before any coordinate tiebreaker."""
    candidates = []
    for i, (x, h, z) in enumerate(path):
        expense = 0
        for j in range(i + 1, min(len(path), i + depth + 1)):
            u, t, v = path[j]
            if t - h > lifts:
                break
            a, y, b = path[j - 1]
            if y == t:
                expense += abs(a - u) + abs(b - v) - 1
            dx, dz = abs(x - u), abs(z - v)
            if (not odd and (dx % 2 or dz % 2)) or dx == 1 or dz == 1:
                continue
            saving = expense - (dx + 1) // 2 - (dz + 1) // 2
            if saving > 0:
                candidates.append((-saving, j - i, i, j))
    return sorted(candidates)


def _shorten(slots, stop, old):
    """Search the monotone Manhattan prism, including all eligible lift positions."""
    start, end = old[0], old[-1]
    removed = _cells(old) - {start, end}
    used = slots.used
    forbid = slots.forbid
    hot = slots.hot

    @lru_cache(None)
    def path(p):
        if p == end:
            return (end,)
        for axis in (0, 2, 1):
            if p[axis] == end[axis]:
                continue
            step = 1 if p[axis] < end[axis] else -1
            if axis == 1:
                if p in stop:
                    continue
                spans = (1,)
            else:
                distance = abs(end[axis] - p[axis])
                spans = (2,) if not distance % 2 else (3,) if distance == 3 else (2, 3)
            for span in spans:
                delta = list(p)
                blocked = False
                for _ in range(1, span):
                    delta[axis] += step
                    mid = tuple(delta)
                    if mid in forbid or mid in hot or (mid in used and mid not in removed):
                        blocked = True
                        break
                if blocked:
                    continue
                delta[axis] += step
                q = tuple(delta)
                if q != end and (q in hot or (q in used and q not in removed)):
                    continue
                tail = path(q)
                if tail:
                    return (p, *tail)
        return None

    result = path(start)
    path.cache_clear()
    if result:
        used.difference_update(removed)
        used.update(_cells(result))
    return result


def shorten(pack, *, depth=12, lifts=2, odd=False):
    """Return the exact number of removed forwarding devices on a validated mesh."""
    if pack.collisions or not 2 <= depth <= 48 or not 0 <= lifts <= 8:
        raise ValueError("invalid tree compaction budget")
    before = mr.steps(pack)
    slots = Slots(pack)
    _, _, masks = mr._obstacles(pack)
    stop = {(x, h, z) for x, h, z, kind in masks if kind == 1}
    chains = _chains(pack.mesh.values())
    records, rewrites = [], {}
    for key, original in chains.items():
        if len(original) < 3:
            continue
        path = tuple(original)
        while True:
            for negative, _, i, j in _proposals(path, depth, lifts, odd):
                old = path[i:j + 1]
                new = _shorten(slots, stop, old)
                if not new:
                    continue
                records.append(dict(saved=-negative, start=key, old=old, new=new))
                path = path[:i] + new + path[j + 1:]
                break
            else:
                break
        if path != tuple(original):
            rewrites[key] = path
    for edge, old in pack.mesh.items():
        path = [old[0]]
        i = 0
        while i < len(old) - 1:
            key = old[i], old[i + 1]
            segment = chains[key]
            if tuple(segment) != old[i:i + len(segment)]:
                raise ValueError("shared chain terminated before a physical junction")
            path.extend(rewrites.get(key, segment)[1:])
            i += len(segment) - 1
        pack.mesh[edge] = tuple(path)
    mr.validate(pack)
    pack.length = mr.steps(pack)
    if before - pack.length != sum(row["saved"] for row in records):
        raise ValueError("horizontal device savings differ from unique physical claims")
    return dict(before=before, after=pack.length, moves=records,
                chains=len(chains), changed=len(rewrites))
