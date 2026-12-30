"""Route independent copper pulse cells from a common level clock."""

from __future__ import annotations

from copy import copy

from . import clustered, fast_trunk, gated_word, near_bank, near_place, voxel
from .die import Geometry


def _arm(start, sockets, delay):
    """Intersect feasible arrival intervals, then select real diode delays.

    A fork can spend 1..4 RT per repeater on its approach and on its
    separate Z leg. Keep the entire feasible interval until the last tap,
    so a short leg at the far end cannot invalidate an earlier choice.
    """
    x, y, z = start
    lo = hi = 0
    links = []
    for tap in sorted(sockets, key=lambda q: abs(q[0] - start[0])):
        width = fast_trunk.span_delay(abs(tap[0] - x), rail=False)
        depth = fast_trunk.span_delay(tap[2] - z, rail=False)
        if not width or not depth or tap[1] != y:
            raise ValueError("invalid common clock terminal")
        links.append((x, tap, width, hi))
        lo = max(lo + width, delay - 4 * depth)
        hi = min(hi + 4 * width, delay - depth)
        if lo > hi:
            raise ValueError("no balanced arrival interval on the copper clock")
        x = tap[0]

    arrival = hi
    for previous, tap, width, limit in reversed(links):
        before = min(limit, arrival - width)
        branch = tap[0], y, z
        yield (previous, y, z), branch, arrival - before, False
        yield branch, tap, delay - arrival, True
        arrival = before


def connect(p, sockets):
    """Share the horizontal trunk, leaving each one-shot electrically separate."""
    root, high = p.clock_stem
    y = sockets[0][1]
    if y < root[1] + 4 or (y - root[1]) % 4 or y > high[1]:
        raise ValueError("unreachable copper clock level")
    start = root[0], y, root[2]
    delay = (p.clock_schedule["insertion_rt"] - getattr(p, "clock_down_rt", 0)
             - near_bank.make_toggle().clock_delay_rt - (y - root[1]) // 2)
    if any(a[0] == start[0] for a in sockets):
        raise ValueError("copper clock inlet shares the stem")
    p.tag, p.role = "CLK.BANK", "clock"
    for sign in (-1, 1):
        group = [q for q in sockets if sign * (q[0] - start[0]) > 0]
        for a, b, cost, end in _arm(start, group, delay):
            fast_trunk.connect(p, a, b, rail=False, delay_rt=cost, existing_end=end)
    p.clock_schedule["shared_toggle_taps"] = len(sockets)


def place(pack):
    """Preflight a shared clock before the ingress router fixes tap heights."""
    sites = getattr(pack, "toggle_sites", ())
    if (len(sites) < 2 or not getattr(pack, "read_turns", None)
            or not getattr(pack, "sparse", False) or getattr(pack, "fast_trunk", False)
            or not getattr(pack, "distributed_io", False)):
        return
    # The nearest admissible positive phase also minimizes the depth of
    # the post-bulb feedback links. Coordinates in the launch plane stay put.
    plane = min(y for _, y, _ in sites)
    tile = near_bank.make_toggle(q_y=0)
    level = plane + near_place.toggle_lift(pack) + tile.inputs[tile.clock][1]
    if any(a.clock_y == level for a in pack.areas.values()):
        return
    p = Geometry(clock=pack.plan.c.clock, base=0)
    p.pack, p.plan = copy(pack), pack.plan
    p.pack.toggle_sites = tuple((x, plane, z) for x, _, z in sites)
    p.pack.clock_root_y = near_place.bank_floor(pack) - 4
    p.depth, p.front, p.distributed_io = p.plan.depth, False, True
    p.stages = list(voxel.deck_levels(p.plan, p.base, clustered.clearances(p.plan)))
    # Oscillator length only affects the external ring. Use the shortest
    # physical ring while measuring the unchanged clock tree and its taps.
    p.top, p.half_rt = p.stages[-1]["y"], 0
    try:
        gated_word.prepare(p)
        fast_trunk.distribute(p, floor=p.base - 30)
        x0 = p.clock_stem[0][0]
        if len({x < x0 for x, _, _ in sites}) == len(sites):
            return
        connect(p, [(x, level, z) for x, _, z in sites])
    except ValueError:
        # Separate heights retain independent tuning on small or obstructed
        # frames. Never mark a failed placement as having a shared clock.
        return
    pack.toggle_sites = p.pack.toggle_sites
    pack.shared_toggle_clock = True
