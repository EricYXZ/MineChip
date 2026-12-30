"""Equal-delay alternating-axis clock distribution in the unused grid lanes.

Each subproblem owns a rectangle of register sites. Binary X and Z forks
are planned independently, then interleaved to minimize the actual number
of powered repeaters and vertical inverters. One rail feeds the centre of
the grid. Final forks land directly on the phase splitters, two registers
per riser where possible. Empty rectangles emit no devices.
"""

from __future__ import annotations

from functools import lru_cache

from ..clocktree import ring, straight
from .forest import Fork, plan, rise


def stages(distance):
    """Minimum repeaters on a line between two conductive endpoints."""
    return (distance + 1) // 2


def plan_axis(points, forbidden, *, surface=False, nested_root=None):
    """Balance repeater delays and avoid shafts holding register feedback.

    Internal locations have odd parity. Only the final (surface) Z split
    goes to even coordinates, with at least two repeaters on each branch.
    At a fork the common arrival must lie within each child's actual 1..4
    RT adjustment range. Consider the middle splits and their neighbours
    so an odd tail can share a surface rise instead of padding every leaf.
    A fixed root additionally asks for non-overlapping child projections
    below it, allowing successive forks to share a horizontal clock plane.
    """
    values = tuple(sorted(set(points)))
    if (
        not values
        or any(x % 2 != (0 if surface else 1) for x in values)
        or any(b - a < (6 if surface else 4) for a, b in zip(values, values[1:]))
    ):
        raise ValueError("H-tree needs separated odd X / even Z terminal lanes")
    depth = max(int(surface), (len(values) - 1).bit_length())

    @lru_cache(None)
    def choose(items, h):
        if h == 0:
            return Fork(items[0], items, 0), 0
        if len(items) == 1:
            child, devices = choose(items, h - 1)
            if surface and h == 1:
                options = [items[0] + d for d in (3, -3) if items[0] + d not in forbidden]
                if not options:
                    return None, 0
                return Fork(options[0], items, h, 2, ((child, 2),)), 2
            if child is None:
                return None, 0
            return Fork(child.location, items, h, child.cost, ((child, 0),)), devices
        capacity = 1 << (h - 1)
        mid = len(items) // 2
        best, best_key, count = None, None, 0
        for split in range(
            max(1, mid - 1, len(items) - capacity), min(len(items), mid + 3, capacity + 1)
        ):
            a, na = choose(items[:split], h - 1)
            b, nb = choose(items[split:], h - 1)
            if not a or not b:
                continue
            gap = 3 if surface and h == 1 else 2
            for pos in range(a.location + gap, b.location - gap + 1, 2):
                if pos in forbidden:
                    continue
                if nested_root is not None:
                    if h == depth and pos != nested_root:
                        continue
                    if h < depth and not a.leaves[-1] < pos < b.leaves[0]:
                        continue
                left = stages(pos - a.location)
                right = stages(b.location - pos)
                common = max(left + a.cost, right + b.cost)
                if common > min(4 * left + a.cost, 4 * right + b.cost):
                    continue
                size = na + nb + left + right
                key = (common + size, common, abs(left - right), pos)
                if best_key is None or key < best_key:
                    best_key = key
                    count = size
                    best = Fork(pos, items, h, common, ((a, common - a.cost), (b, common - b.cost)))
        return best, count

    tree = choose(values, depth)[0]
    if not tree:
        raise ValueError("no balanced H-tree fork outside the feedback columns")
    return tree


def _next_plane(ceiling, axis):
    # Even data layers use X rails at even Z, leaving odd Z free.
    # Odd data layers use Z rails at even X, leaving odd X free.
    while (ceiling % 8 in (0, 6)) != (axis == "X"):
        ceiling -= 2
    return ceiling


def _levels(node):
    grid = {}

    def assign(n):
        for leaf in n.leaves:
            grid[n.height, leaf] = n
        for child, _ in n.routes:
            assign(child)

    assign(node)
    return grid


def schedule(ax, az, sites, depth):
    """Search axis orders backwards, sharing each level's horizontal work.

    For every occupied subrectangle there is one vertical connection to
    the next fork. Its torch count is the plane separation divided by two.
    The cost of the single stem below the root also depends on that plane.
    """
    xmap, zmap = _levels(ax), _levels(az)
    occupied = tuple(set(sites))

    @lru_cache(None)
    def cells(i, j):
        return {(xmap[i, x].location, zmap[j, z].location) for x, z in occupied}

    @lru_cache(None)
    def route(i, j, y):
        if i == ax.height and j == az.height:
            lead = _next_plane(y - 2, "Z")
            if lead < 2 - 4 * depth:
                return None
            return (y // 2, (), lead)
        best = None
        for axis in ("X", "Z"):
            di, dj = int(axis == "X"), int(axis == "Z")
            # The even Z leaf contacts are reserved for the final split.
            if i + di > ax.height or j + dj > az.height or (not j and di):
                continue
            plane = 2 if j == 0 else _next_plane(y - 2, axis)
            preceding = route(i + di, j + dj, plane)
            if preceding is None:
                continue
            total, order, lead = preceding
            current = cells(i, j)
            total += len(current) * ((y - plane) // 2)
            if di:
                branches = {
                    (xmap[i + 1, x].location, xmap[i, x].location, zmap[j, z].location)
                    for x, z in occupied
                }
            else:
                branches = {
                    (zmap[j + 1, z].location, zmap[j, z].location, xmap[i, x].location)
                    for x, z in occupied
                }
            total += sum(stages(abs(a - b)) for a, b, _ in branches)
            candidate = (total, order + ((axis, plane),), lead)
            if best is None or candidate < best:
                best = candidate
        return best

    result = route(0, 0, 2)
    if result is None:
        raise ValueError("logic stack too shallow for a buried H-tree")
    return result[1], result[2]


def _line(p, start, end, delay):
    """Put the extra repeater next to the endpoint for an odd distance."""
    x, y, z = start
    dx, dz = end[0] - x, end[2] - z
    n = abs(dx + dz)
    if dx * dz or end[1] != y or n == 1 or not stages(n) <= delay <= 4 * stages(n):
        raise ValueError("invalid H-tree timing or bend")
    if n == 0:
        return
    unit = dx // n, dz // n
    extra = delay - stages(n)
    for k in range(1, n + 1):
        pt = x + k * unit[0], y, z + k * unit[1]
        if k < n and (k % 2 or k == n - 1):
            add = min(3, extra)
            p.diode(pt, unit, "support_clock", delay=1 + add)
            extra -= add
        else:
            p.solid(pt, "clock")


def distribute(p):
    raw = tuple(p.pack.sites.values())
    sites = tuple((x + 1, z + 2) for x, z in getattr(p, "clock_sites", p.pack.sites).values())
    ax = plan_axis((x for x, _ in sites), {x + 7 for x, _ in raw})
    az = plan_axis((z for _, z in sites), {z + 1 for _, z in raw}, surface=True)
    order, plane = schedule(ax, az, sites, p.depth)
    p.clock_schedule = dict(
        axes="".join(a for a, _ in order),
        planes=[y for _, y in order],
        trunk=plane,
        center=[ax.location, az.location],
        wire_rt=ax.cost + az.cost,
    )
    p.tag, p.role = "CLK.H", "clock"
    p.bank_top = p.top + 4
    depth = getattr(p.pack, "console_depth", 10) if p.pack.console else 10
    north = -4 if depth in (6, 8) else -6
    level = p.top + plane
    x, z = ax.location, az.location
    if z - north < 2:
        raise ValueError("H-tree centre too close to the clock rail")
    # Anchor RUN and STEP to the same panel sockets as the column tree.
    # A short dogleg outside the die can then clear feedback shafts.
    inlet = plan(ax.leaves).location if getattr(p.pack, "lamp_panel", None) else x
    if p.pack.ring:
        from .pixel_panel import DEEP
        y = p.base - (40 if getattr(p.pack, "lamp_panel", None) in DEEP else 8)
        if (p.top + 2 - y) % 4 == 0:
            y -= 2
        p.pad_x = min(-3, inlet - 5)
        ring(p, inlet, y, north, p.pad_x, p.half_rt, north=p.pack.console, direct_enable=depth == 6)
    else:
        y = level - 2 * (((p.top + 2 - level) // 2 + 1) % 2)
        switch = p.inputs[p.clock] = (inlet, y, north - 1)
        p.put(switch, "lever[face=wall,facing=north]")
        p.solid((inlet, y, north), "clock")
    p.tag, p.role = "CLK.H", "clock"
    start = rise(p, (inlet, y, north), (level - y) // 2)
    if inlet != x:
        bend = (x, level, north)
        p.solid(bend, "clock")
        straight(p, start, bend)
        start = bend
    center = (x, level, z)
    p.solid(center, "clock")
    straight(p, start, center)
    return branches(p, center, ax, az, order, sites, p.top)


def _reserve_run(occupied, origin, steps):
    """Keep every bed and vertical torch in a possible clock adjustment."""
    x, y, z = origin
    for (u, h, v), _ in steps:
        occupied.update((x, t, z) for t in range(y + 1, h + 1))
        n = abs(u - x) + abs(v - z)
        if n:
            dx, dz = (u - x) // n, (v - z) // n
            for j in range(1, n + 1):
                occupied.add((x + dx * j, h, z + dz * j))
                if j < n and (j % 2 or j == n - 1):
                    occupied.add((x + dx * j, h - 1, z + dz * j))
        x, y, z = u, h, v


def _straighten(origin, path, reserve=None):
    """Remove excursions inside one unbranched rectangle, preserving its RT.

    Keep the last odd-to-even Z arm intact. Interior forks and both ends
    of a straightened leg stay on the original safe odd coordinates. A
    shorter leg is legal only when real repeaters can pay its full delay.
    """
    split = len(path) - int(path[-1][0][2] % 2 == 0)
    if split < 2:
        return path
    end = path[split - 1][0]
    axes = {}
    count = budget = 0
    prev = origin
    for point, cost in path[:split]:
        for i in (0, 2):
            if prev[i] != point[i]:
                axes.setdefault(i, (point[1], point[i]))
                count += stages(abs(point[i] - prev[i]))
        prev = point
        budget += cost
    direct = sum(stages(abs(end[i] - origin[i])) for i in axes)
    if not 0 < direct < count:
        return path
    point = list(origin)
    short = []
    extra = budget - direct
    for i, (plane, first) in axes.items():
        # A later split can turn back across the original fork on a
        # different plane. Never send the shortened arm down its sibling.
        if (end[i] - origin[i]) * (first - origin[i]) <= 0:
            return path
        width = stages(abs(end[i] - origin[i]))
        if width:
            add = min(3 * width, extra)
            extra -= add
            point[i], point[1] = end[i], plane
            short.append((tuple(point), width + add))
    if point[1] < end[1]:
        short.append((end, 0))
    short.extend(path[split:])
    if reserve is not None:
        # The actual bank sockets can add delay after mesh negotiation.
        # Reserve both shapes independently of which adjustment fits now.
        _reserve_run(reserve, origin, short if extra else path)
    return path if extra else short


def branches(p, center, ax, az, order, sites, top, *, compact=False, lift=rise, wire=_line):
    """Emit only paths to the specified terminal subset on the frozen tree."""
    taps = {}
    shifted = set()
    roots = getattr(p, "strip_roots", {})
    fast = {(x + 1, z + 2) for x, z in roots if p.strip_tops[x, z] == top}
    from .gated_word import extra_rt

    def arms(a, b, points, k):
        along_x = order[k][0] == "X"
        for child, delay in (a if along_x else b).routes:
            active = [pt for pt in points if pt[0 if along_x else 1] in child.leaves]
            if active:
                yield child if along_x else a, b if along_x else child, active, delay

    def emit(at, a, b, points, k, owed):
        if k == len(order):
            if len(points) != 1 or at != (points[0][0], top + 2, points[0][1] + int(points[0] in shifted)):
                raise ValueError("misplaced H-tree clock contact")
            taps[points[0]] = at
            if fast and points[0] not in fast:
                p.phase_residual[at[0] - 1, at[2] - 2] = owed
            return
        at = lift(p, at, (top + order[k][1] - at[1]) // 2)
        for branch in arms(a, b, points, k):
            index, remaining, prev = k, owed, at
            path = []
            while True:
                u, v, active, delay = branch
                dest = u.location, top + order[index][1], v.location
                if remaining and fast.isdisjoint(active):
                    # Only normal FFs remain. Absorb their alignment on the
                    # DC path, leaving zero, two or >=4 RT for a local stub.
                    distance = abs(dest[0] - prev[0]) + abs(dest[2] - prev[2])
                    add = min(remaining, 4 * stages(distance) - delay)
                    if remaining - add in (1, 3):
                        add -= 1
                    delay += add
                    remaining -= add
                path.append((dest, delay))
                index += 1
                prev = dest
                if not compact or index == len(order):
                    break
                children = list(arms(u, v, active, index))
                if len(children) != 1:
                    break
                branch, = children
            if compact:
                path = _straighten(at, path, getattr(p, "clock_corridors", None))
            if (index == len(order) and not remaining and active[0] not in fast
                    and getattr(p, "clock_shift", 0) and getattr(p.pack, "sparse", False)):
                # Put the phase splitter one lane farther south when the
                # final Z arm can still realize its exact tuned delay.
                tip, weight = path[-1]
                moved = tip[0], tip[1], tip[2] + 1
                prev = path[-2][0] if len(path) > 1 else at
                length = abs(moved[2] - prev[2])
                if (moved[0] == prev[0] and length >= 2
                        and stages(length) <= weight <= 4 * stages(length)):
                    if hasattr(p, "clock_corridors"):
                        _reserve_run(p.clock_corridors, prev, path[-1:])
                    shifted.add(active[0])
                    path[-1] = moved, weight
            current = at
            for dest, delay in path:
                current = lift(p, current, (dest[1] - current[1]) // 2)
                wire(p, current, dest, delay)
                current = dest
            emit(current, u, v, active, index, remaining)

    emit(center, ax, az, sites, 0, extra_rt(p.plan.c) if fast else 0)
    return taps
