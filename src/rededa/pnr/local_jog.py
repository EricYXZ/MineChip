"""Detailed two-dimensional maze routing between consecutive electrical taps.

An interval overlap can be in the middle of a long private lead through a
crowded bank. A short dogleg around the obstacle need not displace either
terminal. The only legal sites are pitch-two conductor positions. Consecutive
positions are joined by supported one-tick repeaters, including at corners.
"""

from __future__ import annotations

from collections import defaultdict, deque
from copy import copy


def taps(pack, key, part):
    span = pack.spans[key]
    points = {span.launch}
    if part:
        points.update(pack.coord[v] for v in pack.sinks[key])
        if key in pack.left:
            points.add(pack.left[key])
    else:
        points.add(span.collect)
        points.update(pack.coord[v] for v in pack.sources[key])
    return points


def cells(pack, key, part, path=None):
    """Project occupied sites, validating both the jog and all mandatory taps."""
    contacts = taps(pack, key, part)
    first, last, lane = min(contacts), max(contacts), pack.coord[key]
    if path is None:
        yield from ((u, lane) for u in range(first, last + 1))
        return
    size = pack.grid[key[0] % 2]
    width = pack.grid[1 - key[0] % 2]
    if (not 3 <= len(path) <= size * width or len(set(path)) != len(path)
            or any(type(x) is not int or type(z) is not int or
                   not (0 <= x < size and 0 <= z < width) for x, z in path)
            or any(abs(a - c) + abs(b - d) != 1
                   for (a, b), (c, d) in zip(path, path[1:]))):
        raise ValueError("invalid local route geometry")
    lo, hi = path[0][0], path[-1][0]
    span = pack.spans[key]
    if (path[0][1] != lane or path[-1][1] != lane or not first <= lo < hi <= last
            or any(lo < t < hi for t in contacts)
            or (not part and span.step and lo <= min(span.collect, span.launch)
                and max(span.collect, span.launch) <= hi)):
        raise ValueError("local route cuts a physical tap")
    yield from ((u, lane) for u in range(first, lo))
    yield from path
    yield from ((u, lane) for u in range(hi + 1, last + 1))


def verify(pack):
    """Certify the full route ledger, including every displaced conductor."""
    jogs = pack.jogs
    if any(k not in pack.spans or part not in (0, 1) or not (part or k[0])
           for k, part in jogs):
        raise ValueError("unknown local route")
    used = set()
    for key in pack.keys:
        span = pack.spans[key]
        if (not 0 <= pack.coord[key] < pack.grid[1 - key[0] % 2]
                or not 0 <= span.collect < pack.grid[key[0] % 2]
                or not 0 <= span.launch < pack.grid[key[0] % 2]
                or pack.fixed.get(key, pack.coord[key]) != pack.coord[key]
                or abs(span.step) != int(bool(key[0] and pack.plan.rows[key[0]][key[1]].inv))
                or (span.step and any((span.launch - pack.coord[t]) * span.step <= 0
                                      for t in pack.sources[key]))):
            raise ValueError("invalid detailed-route contact")
        for part in (0, 1) if key[0] else (1,):
            for a, b in cells(pack, key, part, jogs.get((key, part))):
                pt = key[0], part, a, b
                if pt in used:
                    raise ValueError(f"overlap in detailed route at {pt}")
                used.add(pt)


def _maze(start, end, taken, size, width, reach):
    lo, hi = max(0, start[0] - reach), min(size - 1, end[0] + reach)
    top, bottom = max(0, start[1] - reach), min(width - 1, start[1] + reach)
    prev = {start: None}
    work = deque([start])
    while work:
        q = work.popleft()
        a, b = q
        for v in ((a + 1, b), (a, b + 1), (a, b - 1), (a - 1, b)):
            if v == end:
                path = [end]
                while q is not None:
                    path.append(q)
                    q = prev[q]
                return tuple(reversed(path))
            if (lo <= v[0] <= hi and top <= v[1] <= bottom
                    and v not in prev and v not in taken):
                prev[v] = q
                work.append(v)
    return None


def _choice(pack, key, part, occupied, reach):
    lane = pack.coord[key]
    pins = sorted(taps(pack, key, part))
    blocked = [u for u in range(pins[0], pins[-1] + 1) if len(occupied[u, lane]) > 1]
    if not blocked or not set(pins).isdisjoint(blocked):
        return None
    lo, hi = min(blocked), max(blocked)
    if any(lo <= p <= hi for p in pins):
        return None
    left, right = max(p for p in pins if p < lo), min(p for p in pins if p > hi)
    size, width = pack.grid[key[0] % 2], pack.grid[1 - key[0] % 2]
    choices = []
    for a in dict.fromkeys((lo - 1, max(left, lo - 3), left)):
        for b in dict.fromkeys((hi + 1, min(right, hi + 3), right)):
            path = _maze((a, lane), (b, lane), occupied, size, width, reach)
            if path:
                choices.append((len(path) - (b - a) - 1, len(path), path))
    return min(choices) if choices else None


def solve(pack, *, reach=8, limit=20):
    """Route all residual overlaps transactionally, or return no candidate."""
    from .legalize import conflicts
    from .terrace import crossings

    if getattr(pack, "jogs", None):
        raise ValueError("a detailed route is already installed")
    hits = sorted(conflicts(pack))
    if not hits or len(hits) > limit:
        return None
    if any((pack.coord[b], pack.coord[a]) in mask
           for (a, b), mask in crossings(pack).items()):
        return None
    planes = {(a[0], part): defaultdict(set) for a, _, part in hits}
    for (d, part), occupied in planes.items():
        for n in pack.plan.rows[d]:
            key = d, n
            for pt in cells(pack, key, part):
                occupied[pt].add(key)
    jogs = {}
    for a, b, part in hits:
        occupied = planes[a[0], part]
        if not any(b in occupied[pt] for pt in cells(pack, a, part, jogs.get((a, part)))):
            continue
        options = []
        for k in (a, b):
            if (k, part) not in jogs and (choice := _choice(pack, k, part, occupied, reach)):
                options.append((*choice, k))
        if not options:
            return None
        _, _, path, key = min(options)
        for pt in cells(pack, key, part):
            occupied[pt].remove(key)
            if not occupied[pt]:
                del occupied[pt]
        for pt in cells(pack, key, part, path):
            occupied[pt].add(key)
        jogs[key, part] = path
    trial = copy(pack)
    trial.jogs = jogs
    verify(trial)
    trial.collisions = 0
    trial.length += sum(len(p) - 1 - (p[-1][0] - p[0][0]) for p in jogs.values())
    return trial


def penalty(pack, key, part, target):
    """Extra repeaters encountered along one actual terminal-to-junction path."""
    path = getattr(pack, "jogs", {}).get((key, part))
    if path is None:
        return 0
    span = pack.spans[key]
    low, high = sorted((span.launch if part else span.collect, target))
    if low <= path[0][0] and path[-1][0] <= high:
        return len(path) - 1 - (path[-1][0] - path[0][0])
    return 0


def encode(pack):
    return [[*k, part, list(path)] for (k, part), path in sorted(pack.jogs.items())]


def restore(pack, records):
    try:
        if not isinstance(records, list) or not 0 < len(records) <= 2 * len(pack.keys):
            raise ValueError
        pack.jogs = {}
        for d, n, part, path in records:
            if (any(type(v) is not int for v in (d, n, part)) or
                    ((d, n), part) in pack.jogs or not isinstance(path, list)):
                raise ValueError
            pack.jogs[(d, n), part] = tuple(tuple(pt) for pt in path)
        verify(pack)
    except (TypeError, ValueError, KeyError, IndexError) as exc:
        raise ValueError("invalid detailed route checkpoint") from exc


def emit(chip, key, part, path, y):
    """The diode direction follows drive or collection, independently of the bend."""
    span = chip.pack.spans[key]
    sign = 1 if (span.launch <= path[0][0] if part else span.collect >= path[-1][0]) else -1
    old = chip.tag
    chip.tag = "JOG." + old

    def point(u, v):
        return (2 * v, y, 2 * u) if key[0] % 2 else (2 * u, y, 2 * v)

    pts = [point(*pt) for pt in path]
    for i, ((x, _, z), (u, _, v)) in enumerate(zip(pts, pts[1:])):
        direct = (u - x) * sign // 2, (v - z) * sign // 2
        chip.diode(((x + u) // 2, y, (z + v) // 2), direct)
        if i + 2 < len(pts):
            chip.solid((u, y, v), "x" if u != x else "z")
    chip.tag = old
