"""Dedicated level lines for the clock and captured inter-cluster data.

Always launch from a buffered *level*. The observers in the middle of a
line carry pulses, so there are no taps there. The final bulb and comparator
restore a level before any turn, fork or logic load. Independent LVS checks
the actual launch cone after identifying all the storage and clock cuts.
"""

from __future__ import annotations

from collections import ChainMap
from copy import copy
from dataclasses import replace

from . import forest, htree
from .clocktree import SOUTH, ring
from .fastline import tracks
from .layout import TORCH
from .voxel import FACE


def span_delay(n, *, rail=True):
    """Minimum RT between level contacts separated by n horizontal blocks."""
    if type(n) is not int or n < 0 or n == 1:
        raise ValueError("trunk requires zero or at least two horizontal blocks")
    # One launch repeater, then one observer per section and a final reader.
    if rail and n >= 8:
        return 2 + (n - 4 + 10) // 11
    return (n + 1) // 2


def _plan(n, delay, rail):
    """Keep only as many rail sections as needed for the requested delay.

    A prefix of k repeaters ends at offset 2*k-1. The remaining distance
    accommodates two to nine rails, a socket and an observer per section,
    plus the bulb, reader and final contact. Only level repeaters are tunable.
    """
    minimum = span_delay(n, rail=rail)
    ordinary = span_delay(n, rail=False)
    if delay is None:
        delay = minimum
    if type(delay) is not int or not minimum <= delay <= 4 * ordinary:
        raise ValueError(f"trunk needs {minimum}..{4 * ordinary} RT, got {delay}")
    if delay >= ordinary:
        return ordinary, (), delay
    for k in range(min((n - 6) // 2, delay - 2), 0, -1):
        span = n - 2 * k + 1
        cost = (span - 3 + 10) // 11 + 1
        if k <= delay - cost <= 4 * k:
            return k, tracks(span), delay
    raise ValueError("no level-restoring trunk meets requested delay")


def connect(chip, start, end, *, delay_rt=None, rail=True, role="clock", existing_end=False):
    """Emit a straight isolated X or Z line, returning its realized delay.

    The start conductor already exists. Set existing_end for a preplaced
    destination. Keeping the endpoints unchanged allows matched DC and
    rail candidates to use exactly the same branch and storage landings.
    """
    x, y, z = start
    dx, dz = end[0] - x, end[2] - z
    if dx * dz or end[1] != y:
        raise ValueError("trunk must be a horizontal straight line")
    n = abs(dx + dz)
    k, parts, delay = _plan(n, delay_rt, rail)
    if not n:
        return delay
    unit = dx // n, dz // n
    support = "support_" + role if role in ("x", "z", "register", "clock") else "support_io"

    def point(i, height=0):
        return x + unit[0] * i, y + height, z + unit[1] * i

    extra = delay - k - (len(parts) + 1 if parts else 0)
    last = 2 * k - 1 if parts else n - 1
    for i in range(1, last + 1):
        if i % 2 or i == last:
            add = min(extra, 3)
            chip.diode(point(i), unit, support, delay=1 + add)
            extra -= add
        else:
            chip.solid(point(i), role)
    if parts:
        shape = "east_west" if dx else "north_south"
        i = last
        for count in parts:
            i += 1
            chip.solid(point(i), role)
            for _ in range(count):
                i += 1
                chip.solid(point(i, -1), support)
                chip.put(point(i), f"powered_rail[shape={shape}]")
            i += 1
            chip.put(point(i), f"observer[facing={FACE[unit]}]")
        if i != n - 3:
            raise ValueError("trunk terminator missed the destination")
        bulb = point(n - 2)
        chip.put(bulb, "waxed_copper_bulb")
        chip.diode(point(n - 1), unit, support, comparator=True)
        chip.events.append(dict(kind="rail", source=point(last), receiver=bulb, destination=end))
    if not existing_end:
        chip.solid(end, role)
    return delay


def cross_q(chip, start, end, *, idle=0, rail=True, delay_rt=None, existing_end=False):
    """Transport registered data with either preset through a four-block lift.

    A preset one is inverted at the transmitter and again at the receiver.
    For a preset zero both torches are at the transmitter. This keeps every
    rail clear at power-on and the delay independent of the stored value.
    """
    if type(idle) is not int or idle not in (0, 1) or end[1] != start[1] + 4:
        raise ValueError("Q crossing requires a binary preset and a four-block rise")
    if delay_rt is not None and type(delay_rt) is not int:
        raise ValueError("Q crossing delay must be an integer")

    def invert(p):
        x, y, z = p
        dest = x, y + 2, z
        chip.put((x, y + 1, z), TORCH)
        if dest != end or not existing_end:
            chip.solid(dest, "register")
        return dest

    # The upper tap of a folded DFF is recognized by the torch on its cap.
    # Both polarities retain that physical state cut.
    source = invert(start)
    if not idle:
        source = invert(source)
    target = end[0], source[1], end[2]
    cost = connect(
        chip, source, target, rail=rail, role="register",
        delay_rt=None if delay_rt is None else delay_rt - 2,
    )
    if idle:
        invert(target)
    return cost + 2


def port_delay(root, socket, *, rail=True):
    """Earliest positive-level bank arrival from the main stem's bottom."""
    height = socket[1] - root[1]
    if height < 4 or height % 4:
        raise ValueError("bank tap must be above the ring on a positive clock phase")
    return height // 2 + sum(span_delay(abs(socket[i] - root[i]), rail=rail) for i in (0, 2))


def bank_corridor(pack, start, socket, available_rt, *, rail):
    """Inset distant eastern taps by half a chunk, sharing two parallel rows.

    Split only where both turns have space for real repeaters. The fourth
    leg ends on the bank's original contact. No level or pulse is shared
    between clocks on different Y planes. A short budget keeps the direct
    approach. The caller checks occupancy before publishing the turns.
    """
    x, y, z = start
    a, _, b = socket
    direct = [start, (a, y, z), socket]
    if not getattr(pack, "fold_ingress", False) or b - z < 16:
        return direct
    turn = x + 2 * ((2 * pack.grid[0] - x) // 6)
    if turn < x + 2 or turn > a - 2:
        return direct
    lengths = (turn - x, 8, a - turn, b - z - 8)
    minimum = sum(span_delay(n, rail=rail) for n in lengths)
    if minimum > available_rt:
        return direct
    return [start, (turn, y, z), (turn, y, z + 8), (a, y, z + 8), socket]


def connect_port(chip, socket, *, delay_rt=None, rail=True):
    """Feed an existing bank clock socket from the shared rising stem.

    The stem is built by distribute. Each tap owns an X channel on the
    north face and a Z approach to its socket. The source to socket delay
    includes the stem, excluding all local bank decoding and write delays.
    """
    root, high = chip.clock_stem
    minimum = port_delay(root, socket, rail=rail)
    if socket[1] > high[1]:
        raise ValueError("clock tap above shared stem")
    if delay_rt is None:
        delay_rt = minimum
    if type(delay_rt) is not int or delay_rt < minimum:
        raise ValueError("bank clock delay outside the available range")
    start = root[0], socket[1], root[2]
    available = delay_rt - (socket[1] - root[1]) // 2
    path = bank_corridor(getattr(chip, "pack", None), start, socket, available, rail=rail)
    if len(path) > 3:
        # Test the exact repeater beds, rail supports and observer footprints
        # without copying or partially editing a full die. An occupied turn
        # may still have a legal straight approach at the original delay.
        trial = copy(chip)
        trial.blocks = ChainMap({}, chip.blocks)
        trial.tags = ChainMap({}, chip.tags)
        trial.classes = ChainMap({}, chip.classes)
        trial.events = []
        try:
            _emit_bank(trial, path, rail, available)
        except ValueError:
            path = [start, (socket[0], socket[1], root[2]), socket]
        else:
            chip.blocks.update(trial.blocks.maps[0])
            chip.tags.update(trial.tags.maps[0])
            chip.classes.update(trial.classes.maps[0])
            chip.events.extend(trial.events)
            return delay_rt
    _emit_bank(chip, path, rail, available)
    return delay_rt


def _emit_bank(chip, path, rail, available):
    socket = path[-1]
    legs = list(zip(path, path[1:]))
    lengths = [abs(b[0] - a[0]) + abs(b[2] - a[2]) for a, b in legs]
    budgets = [span_delay(n, rail=rail) for n in lengths]
    maximum = [4 * span_delay(n, rail=False) for n in lengths]
    if available > sum(maximum):
        raise ValueError("bank clock delay outside the available range")
    extra = available - sum(budgets)
    for i in range(len(legs)):
        add = min(maximum[i] - budgets[i], extra)
        budgets[i] += add
        extra -= add
    previous = chip.tag, chip.role
    chip.tag, chip.role = "CLK.BANK", "clock"
    try:
        for (a, b), delay in zip(legs, budgets, strict=True):
            connect(chip, a, b, rail=rail, delay_rt=delay, existing_end=b == socket)
    finally:
        chip.tag, chip.role = previous


def _room(node):
    """Additional common RT realizable on all paths of a frozen axis."""
    return min((
        4 * htree.stages(abs(node.location - child.location)) - delay + _room(child)
        for child, delay in node.routes
    ), default=0)


def _balance(node, delay_rt):
    """Add identical delay to every leaf without changing a fork's coordinates."""
    if delay_rt == 0:
        return node
    if not node.routes:
        raise ValueError("no tuning range left on a clock branch")
    routes = []
    for child, delay in node.routes:
        width = abs(child.location - node.location)
        add = min(4 * htree.stages(width) - delay, delay_rt)
        routes.append((_balance(child, delay_rt - add), delay + add))
    return replace(node, cost=node.cost + delay_rt, routes=tuple(routes))


def balanced_axes(ax, az, delay_rt):
    """Distribute additional tier alignment over the two disjoint axes."""
    if type(delay_rt) is not int or delay_rt < 0 or delay_rt > _room(ax) + _room(az):
        raise ValueError("tier delay outside the H-tree tuning range")
    first = min(_room(ax), delay_rt)
    return _balance(ax, first), _balance(az, delay_rt - first)


def _turn_up(chip, point):
    """Two wall torches move two units south and up without changing phase."""
    x, y, z = point
    for _ in range(2):
        z += 1
        chip.wall_torch((x, y, z), SOUTH)
        y += 1
        chip.solid((x, y, z), "clock")
    return x, y, z


def _geometry(p):
    """One axis plan, pruned separately at every physical register height."""
    sites = p.pack.sites
    groups = {}
    for name, xy in sites.items():
        layer = p.plan.returns.get(name, p.depth)
        groups.setdefault(layer, []).append(xy)
    tiers = [(k, p.stages[k]["y"], groups[k]) for k in sorted(groups)]
    raw = tuple(sites.values())
    pins = [(x + 1, z + 2) for x, z in raw]
    ax = htree.plan_axis((x for x, _ in pins), {x + 7 for x, _ in raw})
    az = htree.plan_axis((z for _, z in pins), {z + 1 for _, z in raw}, surface=True)
    last = p.base
    available = []
    for _, top, _ in tiers:
        if (top - p.base) % 4 or top <= last:
            raise ValueError("invalid register shelf heights")
        available.append((top - last) // 4)
        last = top + 4
    order, plane = htree.schedule(ax, az, pins, min(available))
    return tiers, ax, az, order, plane, min(available)


def _shaft(p, tiers, ax, az, order, available):
    """Find a free vertical passage through every lower tree.

    A root can lie under a later, pruned branch of its own tree. Walk the
    actual lower paths in projection, excluding the initial split's start
    only. If necessary, feed the center over an ordinary parallel approach
    from the nearest safe odd/odd hole.
    """
    cx, cz = ax.location, az.location
    used = set()
    raw = tuple(p.pack.sites.values())
    skip_x = {x + 7 for x, _ in raw}
    skip_z = {z + 1 for _, z in raw}
    if getattr(p.pack, "lower_pins", None):
        # The full-length Q copy is a second odd/odd shaft. Keep the
        # horizontal trunk below the address exits and instruction mask.
        skip_x.update(x + 3 for x, _ in raw)
    for value in p.plan.c.inputs.values():
        line = getattr(p.pack, "spans", {}).get((0, value))
        if line is not None:
            skip_x.update((2 * line.launch - 1, 2 * line.launch + 1))
    xmap, zmap = htree._levels(ax), htree._levels(az)
    segments = set()
    for _, _, sites in tiers[:-1]:
        for x, z in sites:
            i, j = ax.height, az.height
            for k, (axis, _) in enumerate(order):
                start = xmap[i, x + 1].location, zmap[j, z + 2].location
                i -= axis == "X"
                j -= axis == "Z"
                end = xmap[i, x + 1].location, zmap[j, z + 2].location
                segments.add((k, start, end))
    for k, (x, z), (u, v) in segments:
        n = abs(u - x) + abs(v - z)
        dx, dz = (u - x) // max(n, 1), (v - z) // max(n, 1)
        used.update((x + m * dx, z + m * dz) for m in range(int(k == 0), n + 1))
    first = order[0][1]
    if (cx, cz) not in used and cx not in skip_x:
        return cx, cz, first
    for step in range(2, max(az.leaves + ax.leaves) + 10, 2):
        for axis in ("X", "Z"):
            inlet = htree._next_plane(first - 2, axis)
            if inlet < 2 - 4 * available:
                continue
            for d in (step, -step):
                x, z = (cx + d, cz) if axis == "X" else (cx, cz + d)
                if x in skip_x or z in skip_z or (x, z) in used or z < 2:
                    continue
                return x, z, inlet
    raise ValueError("no safe rising clock shaft through the intermediate tiers")


def _source(p, ax, north):
    shared = getattr(p.pack, "lamp_panel", None) or getattr(p.pack, "distributed_io", False)
    inlet = forest.plan(ax.leaves).location if shared else ax.location
    y = getattr(p.pack, "clock_root_y", p.base - 88)
    if p.pack.ring:
        p.pad_x = min(-3, inlet - 5)
        ring(
            p, inlet, y, north, p.pad_x, p.half_rt, north=p.pack.console,
            direct_enable=getattr(p.pack, "console_depth", 10) == 6,
        )
    else:
        switch = inlet, y, north - 1
        p.inputs[p.clock] = switch
        p.put(switch, "lever[face=wall,facing=north]")
        p.solid((inlet, y, north), "clock")
    return inlet, y, north


def distribute(chip, *, floor=None, root=None, balance_rt=0):
    """Emit a staged H-tree from a low physical ring or an existing level root.

    Reserve one horizontal approach under the logic. The clock rises on
    the common odd/odd center shaft and branches once per occupied tier.
    The same plan handles any number of physical shelves. Their missing
    vertical delays are compensated on ordinary level repeaters after the
    fork, so no faster tier can reach a lock early. No observer touches
    a buried data lane. Bank clocks can be connected later to clock_stem.
    """
    p = chip
    if type(balance_rt) is not int or balance_rt < 0:
        raise ValueError("additional clock balance must be non-negative RT")
    tiers, ax, az, order, plane, available = _geometry(p)
    sx, sz, branch_plane = _shaft(p, tiers, ax, az, order, available)
    floor = p.base - 6 if floor is None else floor
    north = -4 if p.pack.console and getattr(p.pack, "console_depth", 10) in (6, 8) else -6
    rail = getattr(p.pack, "fast_trunk", False)
    p.bank_top = p.top + 4
    p.tag, p.role = "CLK.H", "clock"
    if root is None:
        root = _source(p, ax, north)
    p.tag, p.role = "CLK.H", "clock"
    rise = floor - 2 - root[1]
    if rise < 4 or rise % 4 or (p.base - floor) % 4 != 2:
        raise ValueError("ring, trunk and register phases are incompatible")
    stem = forest.rise(p, root, rise // 2)
    p.clock_stem = root, stem
    lead = _turn_up(p, stem)
    turn = sx, floor, lead[2]
    dogleg = connect(p, lead, turn, rail=rail)
    # Two turns in pairs keep the long line idle-low while preserving the
    # active-low phase required by the stock master/slave phase splitters.
    end = sx, floor, sz - 2
    if end[2] < turn[2] + 2:
        raise ValueError("center too close to the front of the clock trunk")
    line = connect(p, turn, end, rail=rail)
    stem = _turn_up(p, end)
    approach = htree.stages(abs(sx - ax.location) + abs(sz - az.location))
    topmost = tiers[-1][1]
    base_delay = (rise // 2 + 4 + dogleg + line + (topmost - floor) // 2
                  + approach + ax.cost + az.cost + 5)
    if getattr(p.pack, "areas", None):
        # A slower conventional clock must still reach *every* storage
        # element on the same aperture. Balance against the real sockets.
        from .near_place import macro_lift
        for area in p.pack.areas.values():
            lift = macro_lift(p.pack, area)
            x, y, z = area.input("clk")
            socket = (x, p.base + y + lift, z)
            minimum = port_delay(root, socket, rail=rail) + area.spec.clock_delay_rt
            balance_rt = max(balance_rt, minimum - base_delay)
    summary = []
    for layer, top, sites in tiers:
        p.tag, p.role = "CLK.H", "clock"
        extra = (topmost - top) // 2 + balance_rt
        a, b = balanced_axes(ax, az, extra)
        first = top + branch_plane
        if first < stem[1] or (first - stem[1]) % 2:
            raise ValueError("overlapping clock tiers")
        stem = forest.rise(p, stem, (first - stem[1]) // 2)
        pins = [(x + 1, z + 2) for x, z in sites]
        fork = ax.location, first, az.location
        htree._line(p, stem, fork, approach)
        taps = htree.branches(p, fork, a, b, order, pins, top)
        forest.phases(p, taps, top=top + 4, sites=sites)
        summary.append(dict(layer=layer, registers=len(sites), balance_rt=extra))
    insertion = base_delay + balance_rt
    p.clock_schedule = dict(
        axes="".join(a for a, _ in order), planes=[y for _, y in order],
        trunk=plane, center=[ax.location, az.location], wire_rt=ax.cost + az.cost,
        shaft=[sx, sz], branch_plane=branch_plane, approach_rt=approach,
        tiers=summary, floor=floor, lead_rt=dogleg + line, insertion_rt=insertion,
    )
    return insertion
