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
from .clocktree import SOUTH, ring, ring_path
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
    sites = getattr(p, "clock_sites", p.pack.sites)
    groups = {}
    for name, xy in sites.items():
        layer = p.plan.returns.get(name, p.depth)
        groups.setdefault(layer, []).append(xy)
    tiers = [(k, p.stages[k]["y"], groups[k]) for k in sorted(groups)]
    raw = tuple(p.pack.sites.values())
    pins = [(x + 1, z + 2) for x, z in sites.values()]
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


def _clock_socket_clear(pack, x, z):
    """Only unoccupied holes through an alternating pair of voltage rows.

    At an odd X the two odd lanes on the injecting side hold a subtractor
    and a writable reference. The nearer lane on the other side abuts the
    next row's programmable redstone block. Only the far lane remains an
    aperture for every image. Stay out of the residual receiver entirely.
    Compute this from the fixed L0 launch shared by the dry and final runs.
    """
    c = pack.plan.c
    if not (getattr(c, "program", None) or {}).get("hex"):
        return True
    from .program_rom import Shape

    shape = Shape.circuit(c.program)
    first = 2 * shape.data_rows.start
    if not first - 1 <= z < first + 8 * (shape.width // 4):
        return True
    key = 0, next(iter(c.program_pins.values()))
    launch = 2 * pack.left[key]
    u = launch + shape.lift_span - x
    if x < launch or u < 0:
        return True
    if not (1 <= u < 2 * shape.depth and u % 2 and z % 2):
        return False
    side = (u // 2) % 2
    return (z - first) % 8 == (5 if side == 0 else 7)


def _shaft(p, tiers, ax, az, order, available):
    """Find a free vertical passage through every lower tree.

    A root can lie under a later, pruned branch of its own tree. Walk the
    actual lower paths in projection, excluding the initial split's start
    only. If necessary, feed the center over an ordinary parallel approach
    from the nearest safe odd/odd hole.
    """
    cx, cz = ax.location, az.location
    # Standalone clock trees have no routed pack.plan. Inspect the
    # circuit first, and require the exact routed launch for a Hex table.
    voltage = (getattr(p.plan.c, "program", None) or {}).get("hex")

    def clear(x, z):
        return not voltage or _clock_socket_clear(p.pack, x, z)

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
    if getattr(p, "clock_shift", 0):
        # An early gated shelf carries a second fanout one lane behind
        # the leaf taps. Include the actual projections of those arms,
        # the one-shot and the local supports before selecting a shaft.
        from . import gated_word
        from .die import Geometry

        preview = Geometry(clock=p.clock, base=p.base)
        preview.plan, preview.pack = p.plan, p.pack
        preview.clock_shift, preview.strip_roots = p.clock_shift, p.strip_roots
        for site, top in p.strip_tops.items():
            if top < tiers[-1][1]:
                gated_word.control(preview, site, top + 4)
        used.update((x, z) for x, _, z in preview.blocks)
        if getattr(p.pack, "sparse", False):
            for _, _, sites in tiers[:-1]:
                for x, z in sites:
                    if (x, z) not in p.strip_roots:
                        used.update((x + i, z + 3) for i in (1, 2, 3))
    first = order[0][1]
    if (cx, cz) not in used and cx not in skip_x and clear(cx, cz):
        return cx, cz, first
    for step in range(2, max(az.leaves + ax.leaves) + 10, 2):
        for axis in ("X", "Z"):
            # The mesh reserves both directions in block coordinates. Stay
            # above the preceding lock shelf even when the approach bends
            # on the other axis. Older planes retain their parity contract.
            inlet = (first - 2 if getattr(p.pack, "sparse", False)
                     else htree._next_plane(first - 2, axis))
            if inlet < 2 - 4 * available:
                continue
            for d in (step, -step):
                x, z = (cx + d, cz) if axis == "X" else (cx, cz + d)
                if (x in skip_x or z in skip_z or (x, z) in used or z < 2
                        or not clear(x, z)):
                    continue
                return x, z, inlet
    raise ValueError("no safe rising clock shaft through the intermediate tiers")


def _inlet(p, ax):
    shared = getattr(p.pack, "lamp_panel", None) or getattr(p.pack, "distributed_io", False)
    return forest.plan(ax.leaves).location if shared else ax.location


def _ring_room(pack, inlet):
    if getattr(pack, "sparse", False) and getattr(pack, "distributed_io", False):
        return 2 * pack.grid[0] - 1 - inlet
    return None


def _source(p, ax, north, *, height=None, step_lane=None):
    inlet = _inlet(p, ax)
    y = getattr(p.pack, "clock_root_y", p.base - 88) if height is None else height
    if p.pack.ring:
        p.pad_x = min(-3, inlet - 5)
        # Keep the east hairpin inside the same rectangle as the data
        # mesh. A long half-period on a narrow bank can need several
        # parallel runs. Their actual placements are checked by Chip/LVS.
        ring(
            p, inlet, y, north, p.pad_x, p.half_rt, north=p.pack.console,
            max_span=_ring_room(p.pack, inlet),
            direct_enable=getattr(p.pack, "console_depth", 10) == 6,
            step_lane=step_lane,
        )
    else:
        switch = inlet, y, north - 1
        p.inputs[p.clock] = switch
        p.put(switch, "lever[face=wall,facing=north]")
        p.solid((inlet, y, north), "clock")
    return inlet, y, north


def _bank_minimum(p, root, rail):
    """Earliest common aperture, before any descent between the two branches."""
    from .near_place import macro_lift

    earliest = 0
    for area in p.pack.areas.values():
        x, y, z = area.input("clk")
        socket = (x, p.base + y + macro_lift(p.pack, area), z)
        earliest = max(earliest, port_delay(root, socket, rail=rail) + area.spec.clock_delay_rt)
    return earliest


_DESCENT_RT = 2 + 2 + 3 + 2 + 2 + 2


def _tier_delays(p, tiers):
    """Equalize lock arrivals including the actual one-shot on each shelf."""
    from .gated_word import extra_rt

    gated = getattr(p, "gated_tops", ())
    topmost = tiers[-1][1]
    # Costs are relative to an ordinary FF at the last capture plane.
    # A lower gated shelf can be slower than an ungated final plane.
    costs = {top: (extra_rt(p.plan.c) if top in gated else 0) - (topmost - top) // 2
             for _, top, _ in tiers}
    target = max(costs.values())
    return target, {top: target - delay for top, delay in costs.items()}


def _inboard(p, inlet, north, shaft_z, source, slack):
    """Share the north approach between the upper and lower clock trees.

    A two-block displacement saves one RT on the compute side and costs
    one RT on the storage side. Keep the external controls fixed and
    use only the clear service strip in front of the first array.
    """
    from .near_place import toggle_lift

    pack = p.pack
    program = getattr(p.plan.c, "program", None)
    if (not getattr(pack, "sparse", False) or not getattr(p, "clock_shift", 0)
            or not pack.console or (program and not program.get("direct"))):
        return north, None
    shafts = set()
    branches = getattr(pack, "branch_names", ())
    for name, (x, z) in pack.sites.items():
        if name in pack.lower_pins:
            shafts.add((x + (3 if name in branches else 7), z + 1))
    for x, y, z in getattr(pack, "toggle_sites", ()):
        # A copper output can rise through this area even though the
        # write decoder lies entirely below it.
        if p.base + y + toggle_lift(pack) + 4 >= source - 1:
            return north, None
        shafts.update(((x + 1, z + 10), (x + 5, z + 10)))
    limit = min(shaft_z - 6, min(a.z for a in pack.areas.values()) - 6, north + slack)
    for shift in range((limit - north) // 2 * 2, 0, -2):
        front = north + shift
        # The east hairpin moves with the final oscillator period. Its
        # short crossing must clear *every* possible column on this row.
        if any(z == front + 3 for _, z in shafts):
            continue
        room = _ring_room(pack, inlet)
        if room is not None:
            bends = ring_path(inlet, front, p.half_rt, room)
            if any(min(x, u) <= a <= max(x, u) and min(z, v) <= b <= max(z, v)
                   for (x, z), (u, v) in zip(bends, bends[1:]) for a, b in shafts):
                continue
        blocked = {x for x, z in shafts if z <= front + 3}
        if inlet in blocked or inlet + 3 in blocked:
            continue
        for lane in range(inlet - 2, 0, -2):
            if lane not in blocked:
                return front, lane
    return north, None


def _wall_plan(p, floor, geometry, north, sx, sz, approach, word_rt, balancing):
    """Move the ring next to the compute inlet when the lower phase can be restored."""
    if (not getattr(p.pack, "read_turns", None) or not p.pack.ring
            or not getattr(p.pack, "distributed_io", False) or p.pack.fast_trunk):
        return None
    from .near_place import macro_lift

    low = p.pack.clock_root_y
    high = max(p.base + a.input("clk")[1] + macro_lift(p.pack, a) for a in p.pack.areas.values())
    source = floor - 6
    # Small register clouds may have too few H-tree repeaters to absorb
    # the farthest SRAM's delay. Lower the launch *and its branch* in
    # pairs of inversions. Each pair adds two RT to the compute path only.
    tiers, ax, az, _, _, _ = geometry
    inlet = _inlet(p, ax)
    top = tiers[-1][1]
    lead = span_delay(abs(sx - inlet), rail=False) + span_delay(abs(sz - north - 4), rail=False)
    logic = (2 + 4 + lead + (top - floor) // 2 + approach
             + ax.cost + az.cost + 5 + word_rt)
    room = _room(ax) + _room(az) - max(balancing.values())
    storage = _bank_minimum(p, (inlet, low, north), False) + _DESCENT_RT
    source -= 4 * ((max(0, storage - logic - room) + 1) // 2)
    if source - low < 24 or (source - low) % 4 or high + 8 > source:
        return None
    launch, step = _inboard(p, inlet, north, sz, source, logic - storage)
    return source, low, high, launch, step


def _storage_clock(p, tap, low, high, north):
    """One isolated level-to-edge-to-level link shared by every lower tap.

    Launch above the parked ring, bend into its unused north corridor and
    restore the original inlet coordinates. Two stable input inversions
    preserve phase. The door is driven by an isolated repeater, never WE.
    """
    from .clocktree import WEST
    from .wallgrid import BRACE, POST

    x, y, z = tap
    p.tag, p.role = "CLK.DESCEND", "clock"
    return_rt = (z - north) // 2
    if return_rt:
        htree._line(p, tap, (x, y, north), return_rt)
        z, tap = north, (x, y, north)
    corner = x, y, z - 4
    cap = x + 6, y, z - 4
    htree._line(p, tap, corner, 2)
    htree._line(p, corner, cap, 3)
    door = cap[0], y + 1, cap[2]
    p.put(door, "iron_trapdoor[half=bottom,facing=north]")
    u, w = cap[0], cap[2] + 1
    for level in range(low + 2, y + 2):
        p.put((u - 1, level, w), BRACE)
        p.put((u + 1, level, w), BRACE)
        arms = "east=low,west=low"
        if level == y:
            p.put((u, level, w + 1), BRACE)
            arms += ",north=low,south=low"
        p.put((u, level, w), f"{POST}[{arms},up=false]")
    bulb = u, low, w
    p.put((u, low + 1, w), "observer[facing=up]")
    p.put(bulb, "waxed_copper_bulb")
    p.diode((u - 1, low, w), WEST, "support_clock", comparator=True)
    pin = u - 2, low, w
    p.solid(pin, "clock")
    p.events.append(dict(kind="wall", source=door, receiver=bulb, destination=pin,
                         folded=True, clock=True))
    # Real comparator and isolated contacts. A three-block approach has
    # two level diodes, including the one adjacent to the final socket.
    bend = x, low, w
    root = x, low, z
    htree._line(p, pin, bend, 2)
    htree._line(p, bend, root, 2)
    p.clock_stem = root, forest.rise(p, root, (high - low) // 2)
    p.clock_down_rt = _DESCENT_RT + return_rt


def emit_tiers(p, geometry, stem, branch_plane, approach, *, balance_rt=0):
    """Use the same occupied sites before routing and during final clock emission."""
    from . import clock_planes

    tiers, ax, az, order, _, _ = geometry
    _, balancing = _tier_delays(p, tiers)
    summary = []
    compact = bool(not approach and getattr(p.pack, "sparse", False)
                   and getattr(p, "clock_shift", 0))
    planar = compact and clock_planes.enabled(p.pack)
    room = _room(ax) + _room(az) - max(balancing.values()) if planar else 0
    if planar and hasattr(p, "clock_corridors"):
        room = clock_planes.adjustment_limit(p, geometry, room)
    for layer, top, sites in tiers:
        p.tag, p.role = "CLK.H", "clock"
        extra = balancing[top] + balance_rt
        a, b = balanced_axes(ax, az, extra)
        first = top + branch_plane
        if first < stem[1] or (first - stem[1]) % 2:
            raise ValueError("overlapping clock tiers")
        stem = forest.rise(p, stem, (first - stem[1]) // 2)
        pins = [(x + 1, z + 2) for x, z in sites]
        fork = ax.location, first, az.location
        htree._line(p, stem, fork, approach)
        item = dict(layer=layer, registers=len(sites), balance_rt=extra)
        folded = None
        if planar:
            x, z = balanced_axes(ax, az, balancing[top])
            folded = clock_planes.emit(p, fork, x, z, order, pins, sites, top, balance_rt, room)
        if folded is None:
            taps = htree.branches(p, fork, a, b, order, pins, top, compact=compact)
        else:
            stem, taps, item["folded"] = folded
        forest.phases(p, taps, top=top + 4, sites=sites)
        summary.append(item)
    return summary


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
    geometry = _geometry(p)
    tiers, ax, az, order, plane, available = geometry
    sx, sz, branch_plane = _shaft(p, tiers, ax, az, order, available)
    floor = p.base - 6 if floor is None else floor
    north = -4 if p.pack.console and getattr(p.pack, "console_depth", 10) in (6, 8) else -6
    rail = getattr(p.pack, "fast_trunk", False)
    p.bank_top = p.top + 4
    p.tag, p.role = "CLK.H", "clock"
    word_rt, balancing = _tier_delays(p, tiers)
    approach = htree.stages(abs(sx - ax.location) + abs(sz - az.location))
    wall = (_wall_plan(p, floor, geometry, north, sx, sz, approach, word_rt, balancing)
            if root is None else None)
    if root is None:
        root = (_source(p, ax, wall[3], height=wall[0], step_lane=wall[4])
                if wall else _source(p, ax, north))
    p.tag, p.role = "CLK.H", "clock"
    rise = floor - 2 - root[1]
    if rise < 4 or rise % 4 or (p.base - floor) % 4 != 2:
        raise ValueError("ring, trunk and register phases are incompatible")
    stem = forest.rise(p, root, rise // 2)
    p.clock_stem = root, stem
    if wall:
        _storage_clock(p, (root[0], root[1] + 4, root[2]), wall[1], wall[2], north)
        p.tag, p.role = "CLK.H", "clock"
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
    topmost = tiers[-1][1]
    base_delay = (rise // 2 + 4 + dogleg + line + (topmost - floor) // 2
                  + approach + ax.cost + az.cost + 5 + word_rt)
    if getattr(p.pack, "areas", None):
        # A slower conventional clock must still reach *every* storage
        # element on the same aperture. Balance against the real sockets.
        minimum = _bank_minimum(p, p.clock_stem[0], rail) + getattr(p, "clock_down_rt", 0)
        balance_rt = max(balance_rt, minimum - base_delay)
    summary = emit_tiers(p, geometry, stem, branch_plane, approach, balance_rt=balance_rt)
    insertion = base_delay + balance_rt
    p.clock_schedule = dict(
        axes="".join(a for a, _ in order), planes=[y for _, y in order],
        trunk=plane, center=[ax.location, az.location], wire_rt=ax.cost + az.cost,
        shaft=[sx, sz], branch_plane=branch_plane, approach_rt=approach,
        tiers=summary, floor=floor, lead_rt=dogleg + line, insertion_rt=insertion,
    )
    if wall:
        p.clock_schedule["storage_wall_rt"] = p.clock_down_rt
    return insertion
