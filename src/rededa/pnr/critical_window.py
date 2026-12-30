"""Release a congested lane when the worst path cannot slide any closer.

A legal min-cut respects the ordering of all overlapping tracks. Sometimes
the only way to shorten a path is to pass another track. Try one such
crossing, hold its new lane and bend, and let the interval solver repair
its neighbours. A failed attempt cannot modify the incumbent placement.
"""

from __future__ import annotations

from copy import copy
from heapq import nlargest

from ..synth.packing import Span
from . import path_balance, sat_route, terrace
from .compact_route import _steps
from .negotiated import Congested


def _options(paths, key, reach):
    """Rank axial moves by path gain and occupied cells in the affected planes."""
    p = paths.p
    pos, seam, bend = paths.pos, paths.seam, paths.bend
    d, lane, launch = key[0], pos[key], seam[key]
    turn = bend.get(key, 0)
    inputs, outputs = paths.taps(key, 0), paths.taps(key, 1)
    if not outputs:
        return
    a, b = min(inputs), max(inputs)
    c, e = min(outputs), max(outputs)
    lo, hi = max(0, lane - reach), min(p.grid[1 - d % 2] - 1, lane + reach)
    if key in p.fixed:
        lo = hi = lane
    bits = path_balance._bits
    obstacles = []
    for u in p.neighbors(key):
        part = int(u[0] < d)
        if not part:
            if bend.get(u) == 1:
                hi = min(hi, seam[u] - 1)
            if bend.get(u) == -1:
                lo = max(lo, seam[u] + 1)
        mask = paths.rows[u[0], part, pos[u]] ^ bits(*paths.occupied[u, part])
        obstacles.append((seam[u], mask))
    before = paths.arr[key] + paths.tail[key]
    own = [bits(*paths.occupied[key, part]) for part in (0, 1)]

    def evaluate(x, t):
        if (turn > 0 and t <= b) or (turn < 0 and t >= a):
            return
        arrival = paths.delay[key] + max(
            paths.arr[u] + abs(seam[u] - x) + abs(pos[u] - t + turn) for u in p.sources[key]
        )
        downstream = [
            paths.tail[u] + abs(x - seam[u] + bend.get(u, 0)) + abs(t - pos[u]) + paths.delay[u]
            for u in p.sinks[key]
        ]
        if key in paths.endpoints:
            downstream.append(paths.capture[key] + abs(t - paths.endpoints[key]))
        gain = before - arrival - max(downstream)
        if gain < 2:
            return
        masks = [paths.rows.get((d, r, x), 0) ^ (own[r] if x == lane else 0) for r in (0, 1)]
        overlap = [
            (masks[0] & bits(min(a, t), max(b, t))).bit_count(),
            (masks[1] & bits(min(c, t), max(e, t))).bit_count(),
        ]
        if x != lane:
            overlap.extend((mask & bits(min(v, x), max(v, x))).bit_count() for v, mask in obstacles)
        count = sum(n > 0 for n in overlap)
        cells = sum(overlap)
        if cells > 48 or count > 4:
            return
        # Saturate the prospective gain once another path is likely to
        # become critical. Prefer moving a single short obstruction.
        risk = (
            (0.5 + count) ** 0.9
            * (1 + cells) ** 0.65
            * (1 + 0.02 * (abs(t - launch) + abs(x - lane)))
        )
        return min(35, gain) ** 0.77 / risk, gain, cells, count, key, x, t

    for x in range(lo, hi + 1):
        if x != lane and (trial := evaluate(x, launch)):
            yield trial
    for t in range(max(0, launch - reach), min(p.grid[d % 2], launch + reach + 1)):
        if t != launch and (trial := evaluate(lane, t)):
            yield trial


def _candidate(pack, key, lane, launch, occupied):
    p = copy(pack)
    p.coord = pack.coord.copy()
    p.coord[key] = lane
    p.spans = pack.spans.copy()
    for u in (key, *p.neighbors(key)):
        t = launch if u == key else p.spans[u].launch
        pts = [t, *(p.coord[v] for v in p.neighbors(u))]
        if u in p.left:
            pts.append(p.left[u])
        p.spans[u] = Span(min(pts), max(pts), t - p.turn.get(u, 0), t)
    vias = terrace.crossings(p)
    if occupied or any((p.coord[b], p.coord[a]) in mask for (a, b), mask in vias.items()):
        sat_route.legalize(
            p, 3, budget_s=30, window=(6, 1), blocked_vias=vias, locked=(key,), max_nodes=6400
        )
    else:
        p.length = sum(s.hi - s.lo + 1 for s in p.spans.values())
    p.validate()
    if p.coord[key] != lane or p.spans[key].launch != launch:
        raise ValueError("critical track moved during repair")
    return p


def improve(pack, *, fast=True, rounds=18, reach=48):
    """Recompute all paths and the exact wire count after each local repair."""
    if any(type(n) is not int or n < 1 for n in (rounds, reach)):
        raise ValueError("invalid critical window budget")
    pack.validate()
    current = pack
    tried = set()
    accepted = 0
    length = initial = _steps(pack)
    before = worst = path_balance._Paths(pack, fast).worst()
    if not worst:
        return pack
    for _ in range(rounds):
        paths = path_balance._Moves(current, fast)
        choices = (
            option
            for k in current.keys
            if k[0] and paths.arr[k] + paths.tail[k] == worst
            for option in _options(paths, k, reach)
            if option[4:] not in tried
        )
        for _, _, cells, _, key, x, t in nlargest(12, choices):
            tried.add((key, x, t))
            try:
                candidate = _candidate(current, key, x, t, cells)
            except (Congested, TimeoutError):
                continue
            delay = path_balance._Paths(candidate, fast).worst()
            if delay >= worst:
                continue
            steps = _steps(candidate)
            if steps >= length + min(500, max(1, initial // 250)):
                continue
            current, length, worst = candidate, steps, delay
            accepted += 1
            break
        else:
            break

    # After changing the lane order, restore free local slides. Recheck
    # shelf crossings without changing the new solution in place.
    candidate = path_balance.balance(current, fast=fast, margin=180)
    try:
        terrace.clear(candidate, replay=True)
    except ValueError:
        candidate = current
    delay = path_balance._Paths(candidate, fast).worst()
    steps = _steps(candidate)
    if (delay, steps) < (worst, length):
        current, length, worst = candidate, steps, delay
    if worst >= before or length > initial + 32 * (before - worst):
        return pack
    current.path_balance = pack.path_balance if hasattr(pack, "path_balance") else dict()
    if hasattr(pack, "clearance"):
        current.clearance = pack.clearance.copy()
    current.critical_window = dict(
        attempts=len(tried),
        accepted=accepted,
        before_rt=before,
        after_rt=worst,
        before_steps=initial,
        after_steps=length,
    )
    return current
