"""Soft bit-slice templates on the ordinary powder-free collector grid.

The word-enable rail runs on X. Give each destination its own turn to
the orthogonal Z bitline. Otherwise the shared Z enable forces one X
row per bit of a single word. All conductors still go through negotiation,
interval legalization, block extraction and the ordinary RedProof miter.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import median

from .compact_schedule import shared_pin, words


def _aligned(plan):
    if not plan.compact or plan.input_pad % 2 == 0:
        return
    c = plan.c
    for group in words(c, plan.uses).values():
        hold = shared_pin(c, group, "hold")
        enable = shared_pin(c, group, "write")
        if hold is None or enable is None:
            continue
        for cell in group:
            h = plan.level[cell.hold] + plan.input_pad
            w = plan.level[cell.write] + plan.input_pad
            if h % 2 == 0 or w % 2 == 1 or w != h + 1:
                continue
            if plan.level[enable] + plan.input_pad > w - 2:
                continue
            yield cell, h, w, hold, enable


def fanout_limits(plan):
    """Bounded per-layer overrides. Only a unary relay gets one copy per bit."""
    caps = {}
    for cell, h, w, hold, en in _aligned(plan):
        q = plan.c.state[cell.name]
        if plan.rows[w - 1][en].args != (en,):
            continue
        caps[w, en] = 1
        caps[w - 1, en] = caps[h, hold] = 40
        for x in plan.c.gates[cell.write].args:
            if x != en:
                caps[w, x] = 16
        for n in cell.read:
            for x in plan.c.gates[n].args:
                if x != q:
                    caps[plan.level[n] + plan.input_pad, x] = 40
    return caps


def seed(pack, coords):
    """Match wordlines to Q rows, and bitlines to the adjacent D landing.

    Positions are proposals: every horizontal tap can still move or turn
    independently. This also works when panel pins fragment a logical word.
    """
    plan = pack.plan
    targets = defaultdict(list)

    def aim(k, value):
        if k in coords and k not in pack.fixed:
            targets[k].append(value)

    def origin(n):
        while n in plan.copies:
            n = plan.copies[n]
        return n

    for cell, h, w, hold, en in _aligned(plan):
        x, z = (v // 2 for v in pack.sites[cell.name])
        q = plan.c.state[cell.name]
        for d in range(1, h):
            aim((d, q), x + 2 if d % 2 else z)
        aim((h, cell.hold), x + 2)
        aim((h + 1, cell.hold), z + 1)
        for s in pack.sources[h, cell.hold]:
            if origin(s[1]) == hold:
                aim(s, z + 1)
        aim((w, cell.write), z + 2)
        aim((w + 1, cell.output), x)
        for s in pack.sources[w, cell.write]:
            if origin(s[1]) == en:
                aim(s, x + 1)
                for parent in pack.sources[s]:
                    aim(parent, z + 2)
            else:
                aim(s, x + 3)
        for d in range(w + 2, plan.end(cell.name)):
            aim((d, cell.output), x if d % 2 else z)
        for t in cell.read:
            d = plan.level[t] + plan.input_pad
            aim((d, t), x + 1)
            for s in pack.sources[d, t]:
                if origin(s[1]) != q:
                    aim(s, z + 1)
            until = min((plan.level[u] + plan.input_pad for u in plan.uses[t]), default=d)
            for j in range(d + 1, until):
                aim((j, t), x + 1 if j % 2 else z - 1)
            for u in plan.uses[t]:
                if len(plan.c.gates[u].args) > 2:
                    aim((plan.level[u] + plan.input_pad, u), x + 1)
    for k, choices in targets.items():
        coords[k] = max(0, min(pack.grid[1 - k[0] % 2] - 1, round(median(choices))))
    pack.word_anchors = frozenset(targets)
    return coords
