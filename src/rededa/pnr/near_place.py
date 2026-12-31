"""Pin-constrained placement of vertically overlapping memory and logic.

The upper grid keeps the compute state; a second, much shallower grid
receives only the Qs and levers used by the memory ports. Fixed contacts
are physical routing constraints on both grids, never logical aliases.
"""

from __future__ import annotations

from collections import defaultdict
from copy import copy
from dataclasses import dataclass, replace
from math import ceil, inf, sqrt
from functools import lru_cache

from ..synth import fabric, storage_cut, word_gate
from . import forest, near_bank, pixel_panel, negotiated


def _stack(c):
    """Use real shaft clearances for overlapping arrays and compact write rows."""
    if len(c.partition.banks) > 1 or getattr(c, "program", None):
        return True
    # A row which also feeds the lower deck needs consecutive through-holes.
    # Reserving a whole RAM rectangle can leave fewer sockets than sources,
    # even though its interstitial passages accommodate all of them.
    return word_gate.pitch(c) == 6 and any(
        k in c.ingress.inputs for k in getattr(c, "write_enable", ())
    )


def macro_lift(pack, area):
    """Map the local array reference plane onto its reserved physical tier."""
    return area.plane - area.y


def bank_floor(pack):
    """Lowest clock socket, relative to the first compute plane."""
    return min(area.input("clk")[1] + macro_lift(pack, area) for area in pack.areas.values())


def signal_floor(master):
    """Lowest signal socket outside the physical clock inlet."""
    sockets = master.inputs
    clock = sockets["clk"]
    return min(point[1] for point in sockets.values() if point != clock)


def _write_plane(pack, depth):
    """Nest the sparse write mesh under the actual data and enable pins."""
    if not getattr(pack, "read_turns", None) or not getattr(pack, "sparse", False):
        return bank_floor(pack) - 2
    pins = [signal_floor(a.spec) + macro_lift(pack, a) for a in pack.areas.values()]
    pins.extend(h + toggle_lift(pack) - 2 for _, h, _ in pack.toggle_sites)
    # For a very shallow decoder the first source plane still has to
    # remain below the real clock receiver, one-shot and switch approach.
    return min(min(pins) - 2, bank_floor(pack) - 6 + 4 * depth)


def ingress_drop(pack):
    """Retain one polarity-preserving pair of turns at the lowest write pin."""
    if hasattr(pack.ingress.plan, "inlet_base"):
        return -pack.ingress.plan.inlet_base
    depth = pack.ingress.plan.depth
    return 4 * depth - _write_plane(pack, depth)


def toggle_lift(pack):
    """Restore the two inverter pairs below the level-coded read bus."""
    return 16


@lru_cache(maxsize=1)
def _toggle_shape():
    tile = near_bank.make_toggle()
    return tuple(tile.size), tile.outputs["dout"][2] - 1


def _toggle_sites(pack):
    """Pack independent pulse cells into empty channels at the clock inlet.

    Clock taps occupy different positive phases on one stem. Derive the
    legal columns from actual input risers, register copies and mask edges.
    The write pin is on the first ingress row and the returning contact must
    fit completely inside the frame.
    """
    c = pack.plan.c
    count = len(c.partition.toggles)
    if not count:
        return ()
    (width, _, depth), copy_z = _toggle_shape()
    nx, nz = pack.grid
    if getattr(c.partition, "banks", ()) and _stack(c):
        from .toggle_copy import read_launches

        # The T cells live on the lowest clock approach. The two copy
        # openings are odd/odd and pass between, not through, mask rows.
        phase = bank_floor(pack)
        clock = word_gate.clock_offset(c)
        inlet = forest.plan(x + clock for x, _ in pack.sites.values()).location
        x0 = min(x for x, _ in pack.sites.values())
        pitch = word_gate.pitch(c)
        occupied = {area.input("clk")[0] for area in pack.areas.values()}
        legal = [
            x for x in range((x0 + 4) % pitch, 2 * nx - width, pitch)
            if abs(x - inlet) > 1 and x not in occupied and x + 4 not in occupied
        ]
        north = min(area.z for area in pack.areas.values())
        receiver_rows = {z for _, z in pack.sites.values()}
        gaps = [z for z in range(width, north - depth - 11, 2)
                if z + copy_z not in receiver_rows]
        protected = {pack.sites[name] for name in read_launches(c)}
        placed = []
        for x in sorted(legal, key=lambda x: (-abs(x - inlet), x)):
            i = len(placed)
            if not gaps:
                break
            # A copper bulb is not a valid brace. Its comparator must
            # not occupy a protected wall's opposing side either.
            candidates = [z for z in gaps if (x - 4, z + 7) not in protected
                          and (x + 4, z + copy_z) not in getattr(pack, "lower_pins", {}).values()]
            if not candidates:
                continue
            z = min(candidates, key=lambda v: (abs(v - gaps[i % len(gaps)]), v))
            placed.append((x, phase + 10 + 4 * i - toggle_lift(pack), z))
            if len(placed) == count:
                return tuple(placed)
        raise ValueError(f"only {len(placed)} low-deck toggle sockets for {count} controls")
    starts = [2 * pack.left[0, n] for n in c.inputs.values()]
    active = [x for k, (x, _) in pack.sites.items() if k in c.ingress.inputs]
    mask_end = _mask_size(c)[0]
    center = sum(x for x, _ in pack.sites.values()) // len(pack.sites)
    # The trunk can absorb up to four ticks per two blocks. Prioritise
    # terminals beyond the register field with room for compensation.
    open_columns = range(0, 2 * nx - width, 2)
    legal = [x for x in open_columns
             if (not mask_end or x >= mask_end)
             and all(abs(x + width - 1 - v) > 2 for v in starts)
             and all(abs(x - u - 3) > 1 for u in active)]
    margin = 2 * depth
    ideal = max(0, 2 * nx - margin)
    order = sorted(legal, key=lambda x: (abs(x - ideal), -abs(x - center), x))
    placed = []
    for x in order:
        if any(abs(x - u) < width + 2 for u, _, _ in placed):
            continue
        i = len(placed)
        z = width + 4 * i
        if z + depth > 2 * nz or any(
            area.z - 12 <= z + depth and area.x - width < x <= area.right
            for area in pack.areas.values()
        ):
            continue
        phase = min(area.input("clk")[1] - area.y - 16 for area in pack.areas.values())
        placed.append((x, phase + 10 + 4 * i - 16, z))
        if len(placed) == count:
            return tuple(placed)
    raise ValueError(f"only {len(placed)} isolated pulse cells fit for {count} controls")


def toggle_position(pack, index=0):
    """Return a reserved position shared by timing, routing and emission."""
    if type(index) is not int or index < 0 or index >= len(pack.toggle_sites):
        raise ValueError("unreserved toggle position")
    return pack.toggle_sites[index]


@dataclass(frozen=True)
class Region:
    name: str
    x: int
    y: int
    z: int
    spec: near_bank.Plan
    plane: int = -16
    tier: int = 0
    reflect_x: int | None = None

    def local_x(self, x):
        return x if self.reflect_x is None else self.reflect_x - x

    def point(self, pos):
        x, y, z = pos
        return self.local_x(x) + self.x, y, z + self.z

    def input(self, pin):
        return self.point(self.spec.inputs[pin])

    def output(self, pin):
        return self.point(self.spec.outputs[pin])


    @property
    def left(self):
        return self.x + min(self.local_x(pos[0]) for pos in self.spec.inputs.values())

    @property
    def right(self):
        return self.x + max(self.local_x(pos[0]) for pos in self.spec.inputs.values())

    @property
    def back(self):
        return self.z + self.spec.words.leaves[-1] + (3 if self.spec.south_read else 1)

    @property
    def clock_y(self):
        return self.input("clk")[1] + self.plane - self.y


def _mask_size(c):
    if not getattr(c, "program", None):
        return 0, 0
    from .program_bus import direct_rows

    from .program_rom import Shape
    shape = Shape.circuit(c.program)
    # Decoder pitch, data lift, ordered address bends and one service gap.
    # The strength receiver sits on the same seven layers as the mask.
    # Charge two free launch tracks plus a register, not another receiver
    # width in the service gap. The outer rise is checked in _direct_column.
    gap = 12 if shape.strength else 28
    return shape.lift_span + shape.turns + gap, 2 * direct_rows(c.program).stop


def _strength_clear(c, x, z):
    """Conservative keepout for vertical copies and lower-bank read shafts.

    The binary matrix has a continuous odd/odd via mesh. A voltage channel
    puts two editable references, diode beds and subtraction taps in those
    holes. Reserve the complete live strip before register assignment, even
    for an all-zero image. The last programmable column is bounded by the
    north address approach, independently of the final switch placement.
    """
    if not (getattr(c, "program", None) or {}).get("hex"):
        return True
    from .program_rom import Shape

    shape = Shape.circuit(c.program)
    rows = shape.data_rows
    stop = rows.start + shape.width // 4 * 4
    # The outer low references protrude one block on the north and
    # south sides of the four read tracks.
    return not (0 <= x <= shape.lift_span + 2 * (rows.start - 1)
                and 2 * rows.start - 1 <= z < 2 * stop)


def _tiles(c):
    for b in sorted(c.partition.banks, key=lambda b: (-len(b.rows), -b.width)):
        spec = near_bank.plan(b.rows, b.width, len(b.we), q_y=-16, south_read=_stack(c))
        xs = [p[0] for p in spec.inputs.values()]
        # A mirrored master must not change the launch phase of its bit
        # columns when the write decoder moves into the middle of the row.
        left = min(xs) // 4 * 4
        yield b.name, spec, left, max(xs), spec.words.leaves[-1] + (3 if spec.south_read else 1)


def _shelves(c, width):
    """First-fit decreasing by physical depth with real decoder and clock keepouts."""
    shelves = []
    for name, spec, left, right, back in _tiles(c):
        span = right - left + 2
        if span > width:
            raise ValueError("storage master wider than frame")
        for shelf in shelves:
            if shelf[0] + span <= width:
                break
        else:
            shelf = [0, back + 14, []]
            shelves.append(shelf)
        shelf[2].append((name, spec, left, right, back))
        shelf[0] += span
    return shelves


def _tiers(c):
    """Partition the actual masters into at most three physical levels.

    The program mask occupies its own top level. Within a RAM level, choose
    the lightest strip by occupied width. Distinct clock taps on a shared
    strip are offset by whole inverter pairs.
    """
    tiles = list(_tiles(c))
    count = min(len(tiles), 2 if getattr(c, "program", None) else 3)
    rows = [[] for _ in range(count)]
    widths = [0] * count
    for tile in tiles:
        i = min(range(count), key=lambda j: (widths[j], j))
        rows[i].append(tile)
        widths[i] += tile[3] - tile[2] + 4
    return rows, widths


def _north(c):
    if not c.partition.toggles:
        return 16
    (width, _, depth), _ = _toggle_shape()
    return 4 * ceil((width + 2 * (len(c.partition.toggles) - 1) + depth + 12) / 4)


def _east_decoders(c):
    """Identify banks driven directly from the fixed eastern address column."""
    address = (getattr(c, "program", None) or {}).get("address", ())
    if not address:
        return set()
    anchored = {c.ingress.inputs[k] for k in address if k in c.ingress.inputs}
    for n, gate in c.ingress.gates.items():
        if len(gate.args) == 1 and gate.args[0] in anchored:
            anchored.add(n)
    return {
        bank.name for bank in c.partition.banks
        if all(c.ingress.outputs[k] in anchored for k in list(bank.inputs())[:len(bank.raddr)])
    }


@lru_cache(maxsize=32)
def _clearance(rows, width, groups):
    """Measure the bare master's actual underside and through-holes.

    The sparse balanced write tree only reaches its full depth near the
    north inlet. A rear bank may sit beside that stem, above the level
    implied by the bounding box of the entire upper tile.
    """
    tile = near_bank.make(rows, width, groups, q_y=0, south_read=True)
    depth = [0] * (tile.high[2] + 1)
    shafts = set()
    for x, y, z in tile.blocks:
        depth[z] = min(depth[z], y)
        if x % 2 and z % 2:
            shafts.add((x, z))
    for i in range(len(depth) - 2, -1, -1):
        depth[i] = min(depth[i], depth[i + 1])
    lowest = signal_floor(tile)
    basement = tuple(p for p in tile.blocks if p[1] <= lowest - 2)
    return tuple(depth), frozenset(shafts), basement


def _under(area, z, approach):
    """Leave air between active faces and keep the write phase unchanged."""
    spec = area.spec
    depth, _, _ = _clearance(spec.rows, spec.width, spec.groups)
    first = max(0, z - area.z - 1)
    # The lower tile's north decoder reaches Q height, while its read
    # collector rises four blocks above Q only after the first word.
    # Measure both envelopes separately, including a gap above each.
    inlet = depth[first] if first < len(depth) else 0
    body = depth[first + approach] if first + approach < len(depth) else 0
    ceiling = min(inlet - 2, body - 6)
    return area.plane + min(-12, ceiling // 4 * 4)


def _stacked_regions(c, grid):
    """Allocate overlapping arrays with separate read and write approaches.

    Four-block row alignment leaves the same odd/odd pass-through holes in
    every overlapping SRAM. Alternate bit columns by two blocks between
    tiers. A bank addressed from the fixed mask inlet can use a short
    north approach and lift its data through the overlying master.
    """
    nx, nz = grid[:2]
    strips, widths = _tiers(c)
    if len(grid) == 3:
        columns, _ = sites(c, grid)
        clock = word_gate.clock_offset(c)
        inlet = forest.plan(2 * x + clock for x in columns).location
    else:
        inlet = None
    front = _north(c)
    east = _east_decoders(c)
    # A wide logic-side retry must not push a narrow memory all the way
    # to the opposite edge. Limit the shelf span to its masters plus one
    # four-block service row, keeping the clock approach close to its root.
    deepest = max(tile[-1] for strip in strips for tile in strip)
    limit = min(2 * nz, front + deepest + 8 * (len(strips) - 1) + 10)
    # The mask and the common H-tree lead are above this top Q plane.
    q = -40
    result = {}
    prior = front - 8
    for tier, (entries, used) in enumerate(zip(strips, widths, strict=True)):
        back = max(item[-1] for item in entries)
        z = (limit - 6 - back - 8 * (len(strips) - tier - 1)) // 4 * 4
        split = False
        if tier and all(item[0] in east for item in entries):
            # Keep address and control at the north edge. Bringing the
            # much wider data input around to the opposite face keeps its
            # write traffic out of the overlying bank's launch rows.
            near = max(prior + 8, 4 * ceil((_mask_size(c)[1] - back) / 4))
            if near < z and near + back + 8 < 2 * nz:
                z = near
                split = True
        if z < prior + 8 or used > 2 * nx:
            raise ValueError("insufficient north approach or read clearance for stacked memory")
        prior = z
        if result:
            approach = min(tile[1].words.leaves[0] - 1 for tile in entries)
            q = min(_under(a, z, approach) for a in result.values())
        cursor = 0
        clocks = set()
        for name, local, left, right, _ in entries:
            origin = cursor - left + ((2 * tier - cursor + left) % 4)
            axis = left + right if name in east else None
            clock_x = local.inputs["clk"][0]
            if axis is not None:
                clock_x = axis - clock_x
                if len(entries) == 1:
                    room = min(2 * nx - 2, _mask_size(c)[0] - 12) - right - origin
                    origin += 4 * max(0, room // 4)
            if inlet is not None and abs(origin + clock_x - inlet) == 1:
                origin += 4
            level = q
            while level + local.inputs["clk"][1] - local.q_y in clocks:
                level -= 4
            spec = replace(local, q_y=level, south_data=split)
            area = Region(name, origin, level, z, spec, level, tier, axis)
            if area.left < 0 or area.right >= 2 * nx:
                raise ValueError("storage contacts outside stacked frame")
            clocks.add(area.clock_y)
            result[name] = area
            cursor = area.right + 4
    return result


def minimum_grid(c):
    """Account for bank area, reserved read rows, Q shafts and any mask tile."""
    tiles = list(_tiles(c))
    if not tiles:
        raise ValueError("no synchronous storage to fold")
    mask_w, mask_d = _mask_size(c)
    if _stack(c):
        strips, widths = _tiers(c)
        width = max(mask_w, max(widths) + 6)
        # One independent launch per bit column. X-disjoint ports may
        # share a row, including with the western instruction lift.
        depth = max(mask_d + 6, _north(c) + 8 * (len(strips) - 1)
                    + max(item[-1] for item in tiles) + 6,
                    2 * max(b.width for b in c.partition.banks))
        return ceil(width / 2), ceil(depth / 2)
    widths = [right - left + 2 for _, _, left, right, _ in tiles]
    area = sum(w * (tile[-1] + 14) for w, tile in zip(widths, tiles, strict=True))
    lower = max(max(widths), mask_w, ceil(sqrt(area)))
    best = None
    for width in range((lower + 1) // 2 * 2, max(lower, sum(widths)) + 3, 2):
        shelves = _shelves(c, width)
        depths = sum(row[1] + 10 for row in shelves)
        # Read bitlines on the same X require either separate parity
        # corridors or a full break between the two groups of lifts.
        # Charge each folded shelf for its approach and regeneration lane.
        if len(shelves) > 1:
            depths += 4 * max(b.width for b in c.partition.banks)
        read_rows = sum(b.width for b in c.partition.banks)
        reserve = ceil(sqrt(len(c.state))) + len(c.inputs)
        depth = max(mask_d + depths, mask_d + 2 * (read_rows + reserve + 2))
        key = max(width, depth) + abs(width - depth) // 4, width * depth
        if best is None or key < best[0]:
            best = key, (ceil(width / 2), ceil(depth / 2))
    return best[1]


def regions(c, grid):
    """Place complete memory masters, with physical clearance for every tier."""
    if _stack(c):
        return _stacked_regions(c, grid)
    nx, nz = grid[:2]
    shelves = _shelves(c, 2 * nx)
    limit = 2 * nz
    result = {}
    for shelf_index, (used, height, entries) in enumerate(shelves):
        available = 2 * nx - used
        cursor = 0
        for i, (name, spec, left, right, back) in enumerate(entries):
            gap = available * i // max(1, len(entries) - 1)
            x = cursor + gap // 2 * 2 - left
            if shelf_index % 2:
                x += 2 if x + right + 2 < 2 * nx else -2
            # Stagger approaches according to the number of independent
            # byte strobes. Each decoder needs an even terminal phase.
            margin = 8 + 2 * len(spec.bits)
            z = (limit - back - margin) // 2 * 2
            region = Region(name, x, spec.q_y, z, spec)
            if z < 12 or region.left < 0 or region.right >= 2 * nx:
                raise ValueError("storage terminals fall outside the physical frame")
            if region.left < _mask_size(c)[0] and z < _mask_size(c)[1]:
                raise ValueError("storage overlaps a constant mask")
            result[name] = region
            cursor += right - left + 2
        limit -= height + 10
    return result


def sites(c, grid):
    nx, nz, nc = grid
    nr = (len(c.state) + nc - 1) // nc
    stride = word_gate.pitch(c) // 2
    # A compact shelf still has a west-facing receiver at local x+7.
    room = nx - (stride * (nc - 1) + 4)
    if room < 0 or 3 * nr > nz:
        raise ValueError("register island exceeds grid")
    left = room * 3 // 4
    front = max(0, (nz - 3 * nr) // 4)
    if getattr(c, "cluster_cover", None) in ("shared", "grouped","native"):
        left = room * 3 // 5
        front = (nz - 3 * nr) * 3 // 10
    if (getattr(c, "program", None) or {}).get("hex"):
        # Keep the last register column past every address bend. One
        # additional westbound step is left for the data lift at X=2.
        from .program_rom import Shape
        shape = Shape.circuit(c.program)
        target = (shape.lift_span + shape.turns) // 2 + 1
        left = max(left, min(room, target - stride * (nc - 1)))
    xs = [left + stride * i for i in range(nc)]
    if getattr(c, "partition", None) and _stack(c):
        # A six-block pitch shortens the H-tree along the clear approach.
        # Beyond the north strip, align every odd/odd copy to an open row
        # between stored words. Keep the phase consistent across all tiers.
        tight = 2 * ceil(_north(c) / 12)
        rows = [3 + 4 * i - min(i, tight) for i in range(nr)]
        if rows[-1] + 2 < nz:
            return xs, rows
    return xs, [front + 3 * i for i in range(nr)]


def _locations(c, grid):
    nx, nz, nc = grid
    xs, zs = sites(c, grid)
    return [(2 * xs[j % nc], 2 * zs[j // nc]) for j in range(len(c.state))]


def _eligible(c, xy, areas):
    """Do not let a long shaft punch through ROM, a row or a port riser."""
    x, z = xy
    if _stack(c):
        if not _strength_clear(c, x + 3, z + 1):
            return False
        # Program rows, bitlines and their DC lifts have at least one even
        # coordinate. The thin feedback leg uses the remaining parity.
        for area in areas.values():
            s = area.spec
            probe = area.local_x(x + 3 - area.x), z + 1 - area.z
            if probe in _clearance(s.rows, s.width, s.groups)[1]:
                return False
        return True
    mask_x, mask_z = _mask_size(c)
    if z <= mask_z and x < mask_x:
        return False
    for area in areas.values():
        if (area.left - 6 <= x <= area.right
                and area.z - 14 <= z <= area.back + 2):
            return False
    return True


def _inlet_site(c, xy, areas, east, last):
    """Keep the footprint of every westbound program bend clear of Q copies."""
    x, z = xy
    return _eligible(c, xy, areas) and not (
        z <= last and _mask_size(c)[0] - 34 <= x < east
    )


def movable_inputs(pack):
    """Register origins accepting a new return into the memory network.

    The same test applies in both directions of a later whole-word swap.
    Only newly occupied shafts need the move checks. An existing source has
    already reserved its aperture, including ordered address launch sites.
    """
    c = pack.plan.c
    sources = c.ingress.inputs.keys() & pack.sites.keys()
    existing = {pack.sites[k] for k in sources}
    address = (getattr(c, "program", None) or {}).get("address", ())
    east, last = pack.sites[address[-1]] if address else (-1, -1)
    occupied = {point for k, point in pack.lower_pins.items() if k not in pack.sites}
    # A column runs from the base Q through every permanent obstruction.
    # The write mesh itself is solved later with the resulting mask.
    columns = set()
    for name, (dx, dz) in getattr(pack, "read_shafts", {}).items():
        x, _ = pack.read_lanes[name]
        z, _ = pack.read_turns[name]
        columns.add((x + dx, z + dz))
    for i, k in enumerate(c.partition.toggles):
        x, _, _ = toggle_position(pack, i)
        z = pack.toggle_rows[k] + 10
        columns.add((x + 1, z))
        if storage_cut.sense(k) in c.read_pins:
            columns.add((x + 5, z))
    # The H-tree reserves its descending and ascending stems for the
    # entire register lattice, even at sites with no current ingress.
    # Each array's internal clock branches are part of _eligible's mask.
    return existing | {
        (x, z) for x, z in pack.sites.values()
        if (x + 3, z + 1) not in columns
        and (x + 4, z) not in occupied and (x + 6, z) not in occupied
        and _inlet_site(c, (x, z), pack.areas, east, last)
    }


def _port_loads(c, areas):
    """Back-propagate distinct bank contacts through the actual ingress DAG.

    An address transaction traverses the decoder and readout before the
    compute cone can start. Charge that extra traversal independently of
    the number of times a shared selector occurs in the write cone.
    """
    probes, demands = {}, defaultdict(set)
    for bank in c.partition.banks:
        area = areas[bank.name]
        for index, pin in enumerate(bank.inputs()):
            x, _, z = area.input(pin.rsplit(".", 1)[1])
            probes[pin] = x, z + (8 if z > area.z else -10), index < len(bank.raddr)
            demands[c.ingress.outputs[pin]].add(pin)
    for node, gate in reversed(c.ingress.gates.items()):
        for arg in gate.args:
            demands[arg].update(demands[node])
    loads = {}
    for name, node in c.ingress.inputs.items():
        if name not in c.state:
            continue
        reached = [k for k in probes if k in demands[node]]
        reads = [k for k in reached if probes[k][2]]
        targets = reads or reached
        if targets:
            # Address setup precedes both the array and the return logic.
            # A write has the whole cycle and should not pull a whole word
            # away from the upper consumers of its registered value.
            w = (10.0 if reads else 0.3125) / len(targets)
            loads[name] = [(k, *probes[k][:2], w) for k in targets]
    return loads


def _place_strips(c, grid, loc, slots, eligible, loads):
    """Exchange whole gated strips, keeping every shared-enable run intact."""
    from . import gated_word

    fixed = set(slots.values())
    slots = gated_word.place(c, grid, loc, slots, eligible)
    words = [w for w in c.word_strips.values() if fixed.isdisjoint(w)]
    if not words or not loads:
        return slots
    width = gated_word.WIDTH
    count = len(words)
    pos = {k: i for i, k in slots.items()}
    starts = [pos[w[0]] for w in words]
    i = 0
    while i + width <= len(loc):
        if i % grid[2] + width <= grid[2] and all(j not in slots for j in range(i, i + width)):
            starts.append(i)
            i += width
        else:
            i += 1
    need = len((set(c.ingress.inputs) & c.state.keys()) - pos.keys())
    extra = len(eligible - slots.keys()) - need
    free = [sum(i in eligible for i in range(j, j + width)) for j in starts]

    def cost(word, start):
        total = 0.0
        for i, name in enumerate(word, start):
            if name in c.ingress.inputs and i not in eligible:
                return inf
            x, z = loc[i]
            for _, u, v, weight in loads.get(name, ()):
                total += weight * (abs(x + 6 - u) + abs(z - v))
        return total

    # An empty interval has zero energy, but consuming it must leave enough
    # usable shafts for the ungrouped address and data sources.
    table = [[cost(w, j) for j in starts] for w in words] + [[0.0] * len(starts)]
    order = list(range(count)) + [count] * (len(starts) - count)
    for _ in range(3 * count):
        move = None
        for a, wa in enumerate(order):
            for b in range(a):
                wb = order[b]
                if wa == wb:
                    continue
                delta = (free[a] - free[b]) * ((wa != count) - (wb != count))
                if extra + delta < 0:
                    continue
                score = table[wa][b] + table[wb][a] - table[wa][a] - table[wb][b]
                if score < -0.001 and (move is None or score < move[0]):
                    move = score, a, b, delta
        if move is None:
            break
        _, a, b, delta = move
        extra += delta
        order[a], order[b] = order[b], order[a]
    for j in starts[:count]:
        for i in range(j, j + width):
            del slots[i]
    for j, w in zip(starts, order, strict=True):
        if w < count:
            slots.update(enumerate(words[w], j))
    return slots


def order(c, grid, *, distributed=True, fixed_sites=None, panel=None):
    """Keep DOUT consumers and DIN producers near their own bit columns."""
    nx, nz, nc = grid
    loc = _locations(c, grid)
    areas = regions(c, grid)
    initial = list(c.state) if distributed else pixel_panel.bank_order(c, list(c.state), nc, panel)
    address = (getattr(c, "program", None) or {}).get("address", ())
    fixed = set(address)
    if not distributed:
        fixed.update(k for k, v in c.state.items() if v in c.outputs.values())
    slots = {i: k for i, k in enumerate(initial) if k in fixed}
    # Keep the address leads in a single column by the ROM decoder.
    # On a bare die all other bits remain free to trade positions.
    pc_x = pc_z = -1
    if address:
        from .program_rom import Shape

        shape = Shape.circuit(c.program)
        preferred = _mask_size(c)[0] - 8
        # The first shaft is at X+3. Even a narrow mixed circuit needs
        # one whole ordered column, but no compulsory blank leading rows.
        minimum = max(shape.lift_span + shape.turns - 4,
                      max(a.right for a in areas.values()) - 2)
        reserved = set((fixed_sites or {}).values())
        reserved.update(i for i, k in slots.items() if k not in address)
        candidates = []
        for first in (2, 1, 0):
            for col in range(min(nc, len(loc))):
                last = (first + len(address) - 1) * nc + col
                if loc[col][0] < minimum or last >= len(loc):
                    continue
                indices = range(first * nc + col, last + 1, nc)
                if reserved.isdisjoint(indices):
                    candidates.append((loc[col][0] < preferred, -first, col, last))
        if not candidates:
            raise ValueError("no aligned register column beside the address decoder")
        _, reverse, col, last = min(candidates)
        for k in address:
            slots.pop(initial.index(k))
        slots.update({(i - reverse) * nc + col: k for i, k in enumerate(address)})
        pc_x, pc_z = loc[last]
    if fixed_sites:
        if not distributed or not set(fixed_sites) <= c.state.keys() - fixed:
            raise ValueError("output constraints require independent register sites")
        reserved = {i: k for k, i in fixed_sites.items()}
        if (len(reserved) != len(fixed_sites) or reserved.keys() & slots.keys()
                or not reserved.keys() <= set(range(len(loc)))):
            raise ValueError("duplicate, occupied or unavailable output site")
        for index, key in reserved.items():
            if key in c.ingress.inputs and not _eligible(c, loc[index], areas):
                raise ValueError("output constraint crosses a memory shaft")
        slots.update(reserved)
        fixed.update(fixed_sites)
    free = set(range(len(loc))) - slots.keys()
    eligible = {i for i in free if _inlet_site(c, loc[i], areas, pc_x, pc_z)}
    loads = _port_loads(c, areas) if _stack(c) else {}
    if getattr(c, "word_strips", None):
        slots = _place_strips(c, grid, loc, slots, eligible, loads)
        fixed.update(slots.values())
        free.difference_update(slots)
        eligible.difference_update(slots)
    eligible_all = eligible.copy()
    ports = set(c.ingress.inputs) & c.state.keys() - fixed
    if len(eligible) < len(ports):
        raise ValueError(f"only {len(eligible)} free write shafts for {len(ports)} registered sources")
    preferences = {}
    # Walk real connectivity, including shared decoder roots and control bits.
    positions = {}
    for b in c.partition.banks:
        area = areas[b.name]
        for pin in b.inputs():
            pos = area.input(pin.split(".")[-1])
            positions[c.ingress.outputs[pin]] = [(pos[0], pos[2] + (8 if pos[2] > area.z else -12))]
    for n, gate in reversed(c.ingress.gates.items()):
        if n in positions:
            for u in gate.args:
                positions.setdefault(u, []).extend(positions[n][:32])
    for name in ports:
        points = positions[c.ingress.inputs[name]]
        preferences[name] = (
            sum(x for x, _ in points) / len(points),
            sum(z for _, z in points) / len(points),
        )
    # Place the most constrained targets first; break ties in source order.
    rank = {k: i for i, k in enumerate(c.state)}
    for key in sorted(ports, key=lambda k: (preferences[k][0], preferences[k][1], rank[k])):
        x, z = preferences[key]
        i = min(eligible, key=lambda j: (abs(loc[j][0] - x) + abs(loc[j][1] - z), j))
        slots[i] = key
        eligible.remove(i)
        free.remove(i)
    occupied = set(slots.values())
    remaining = [n for n in c.state if n not in occupied]
    cluster_order = {v: i for i, v in enumerate(dict.fromkeys(c.clusters.values()))}
    remaining.sort(key=lambda n: (cluster_order[c.clusters[n]], rank[n]))
    slots.update(zip(sorted(free), remaining, strict=True))
    from .locality import arrange, coupling
    names = [slots[i] for i in range(len(c.state))]
    if loads:
        if not hasattr(c, "coupling"):
            c.coupling = coupling(c)
        c = copy(c)
        c.coupling = [*c.coupling, *((name, key, weight) for name, points in loads.items()
                                   for key, _, _, weight in points)]
    return arrange(c, loc, names, fixed, eligible_all, areas, grid=grid)


def _through_exit(pack, area, x, origin, occupied, blocked, *, row=None):
    """Find a clear odd/odd rise between two pairs of diagonal inverters."""
    for dz in (-1, 1):
        for dx in (1, -1):
            u, v = x + dx, origin + dz
            if not (0 <= u < 2 * pack.grid[0] and 0 <= v < 2 * pack.grid[1]):
                continue
            if (u, v) in occupied or not _strength_clear(pack.plan.c, u, v):
                continue
            if any(
                (a.local_x(u - a.x), v - a.z) in _clearance(
                    a.spec.rows, a.spec.width, a.spec.groups
                )[1] for a in pack.areas.values() if a.tier < area.tier
            ):
                continue
            for target in (origin, origin + 2 * dz):
                if not 0 <= target < 2 * pack.grid[1] or (x, target) in blocked:
                    continue
                if row is None or target == 2 * row:
                    occupied.add((u, v))
                    return dx, dz, target
    return None


def _read_exits(pack, *, replay):
    """Reuse rows by physical interval, never by logical signal identity.

    An internal rise first tries a real opening through the upper arrays.
    An outside rise uses the nearest unobstructed south gallery. Distinct
    X contacts can share a launch row without sharing a conductor.
    """
    from .toggle_copy import read_launches

    c = pack.plan.c
    _, nz = pack.grid
    mask_w, mask_z = _mask_size(c)
    taken, stops = defaultdict(set), defaultdict(set)
    sources = set(c.read_pins.values())
    for key, row in pack.fixed.items():
        if key[0] == 0 and key[1] not in sources:
            x = 2 * pack.left[key]
            taken[row].add(x)
            if key[1] in c.inputs.values() or key[1] in c.program_pins.values():
                stops[x].add(2 * row)
    for x, _, z in pack.toggle_sites:
        taken[(z + 9) // 2].add(x + 4)
    # A storage output rising directly south of a wall actuator can feed
    # the trapdoor via its last strongly powered block. Preserve the air
    # gap even when the two L0 contacts themselves would be disjoint.
    guard = {(x + 4, z + 2) for name in read_launches(c) for x, z in (pack.sites[name],)}
    pack.read_turns = {}
    pack.read_shafts = {}
    occupied = {(x + 3, z + 1) for k, (x, z) in pack.sites.items() if k in c.ingress.inputs}
    blocked = guard | {(x, 2 * row) for row, xs in taken.items() for x in xs}
    reservations = defaultdict(set)
    for bank in c.partition.banks:
        area = pack.areas[bank.name]
        used = set()
        taps = [None] * bank.width
        for bit, name in enumerate(bank.outputs()):
            x, _, origin = area.output(name.rsplit(".", 1)[-1])
            key = 0, c.read_pins[name]
            if replay and 2 * pack.spans[key].launch != x:
                raise ValueError("misaligned stacked memory bitline")
            if area.spec.south_data:
                route = _through_exit(pack, area, x, origin, occupied, blocked,
                                      row=pack.coord[key] if replay else None)
                if route:
                    dx, dz, target = route
                    taken[target // 2].add(x)
                    blocked.add((x, target))
                    reservations[x].add(target)
                    pack.fixed[key], pack.left[key] = target // 2, x // 2
                    pack.read_lanes[name] = x, target
                    pack.read_turns[name] = origin, -6
                    pack.read_shafts[name] = dx, dz
                    continue
            limit = max([mask_z + 4 if x < mask_w else 0] + [
                a.back + 4 for a in pack.areas.values()
                if a.tier < area.tier and a.left <= x <= a.right
            ])
            candidates = []
            for row in ([pack.coord[key]] if replay else range(nz)):
                if row in used or x in taken[row] or (x, 2 * row) in guard:
                    continue
                target = 2 * row
                turn = max(limit, target)
                if turn >= 2 * nz or any(target <= p <= turn for p in stops[x]):
                    continue
                # Avoid sending a final leg through another rise or using
                # the same bitline aperture twice on a third RAM tier.
                if any(target <= p <= turn for p in reservations[x]):
                    continue
                distance = abs(origin - turn) + (turn - target)
                near = min((abs(x - v) for v in taken[row]), default=32)
                cost = distance + 14 * len(taken[row]) + 5 * max(0, 16 - near)
                candidates.append((cost, row, turn))
            if not candidates:
                raise ValueError(f"no isolated readout shaft for {name}")
            _, row, turn = min(candidates)
            used.add(row)
            taken[row].add(x)
            blocked.add((x, 2 * row))
            reservations[x].update((turn, 2 * row))
            pack.fixed[key], pack.left[key] = row, x // 2
            pack.read_lanes[name] = (x, 2 * row)
            pack.read_turns[name] = turn, (-10, -6, -14)[area.tier]
            if not area.tier and turn == 2 * row and area.z + 10 <= turn <= origin - 2:
                taps[bit] = turn - area.z
        if any(t is not None for t in taps):
            spec = replace(area.spec, read_taps=tuple(taps))
            pack.areas[bank.name] = replace(area, spec=spec)


def _stack_switches(pack):
    """Reserve the actual low tap and its two-block approach below each Q.

    A branched Q lands two blocks farther east on the lower grid. A switch
    that cleared its top contact may still pierce the lower receiver.
    """
    from . import htree, program_bus

    c = pack.plan.c
    if not c.inputs:
        return
    sites = pack.sites
    xs = {x for x, _ in sites.values()}
    addresses = set((c.program or {}).get("address", ()))
    blocked = {sites[n][0] + 4 for n in addresses}
    # Under a two-level receiver the comparator and its relay occupy
    # x+4..x+6. A free x+2 strip passes below the first L0 conductor.
    blocked.update(x + 4 for x in xs)
    clock = word_gate.clock_offset(c)
    axis = htree.plan_axis((x + clock for x in xs), {x + 7 for x in xs})
    inlet = forest.plan(axis.leaves).location
    reserved = {
        (x + (4 if name in addresses else 6), z)
        for name, (x, z) in sites.items() if name in c.ingress.inputs
    }
    nx, _ = pack.grid
    available = [
        x for x in range(0, 2 * nx - 2, 2)
        if x not in blocked and abs(x - axis.location) > 1
        and all(abs(u - pin) > 1 for u in (x, x + 2) for pin in (inlet - 2, inlet + 3))
    ]
    # Favour the original landing. If possible avoid the entire set of
    # auxiliary columns, including those used only by a later input.
    chosen = []
    for j, node in enumerate(c.inputs.values()):
        old = 2 * pack.left[0, node]
        valid = [
            x for x in available if all(abs(x - u) >= 4 for u in chosen)
            and all((x, 4 * j + dz) not in reserved for dz in (-2, 0))
        ]
        if not valid:
            raise ValueError("no separated two-level switch landing")
        selected = min(valid, key=lambda x: (x - 2 not in xs, x - 6 in xs, abs(x - old), x))
        chosen.append(selected)
        pack.left[0, node] = selected // 2
    if c.program:
        program_bus.reserve(pack, *pack.grid)


def read_contacts(pack, *, replay=False):
    """Assign a free short X row to each asynchronous read pin."""
    c = pack.plan.c
    nx, nz = pack.grid
    grid = (*pack.grid, pack.columns) if getattr(pack, "columns", 0) else pack.grid
    pack.areas = regions(c, grid)
    if _stack(c) and not replay:
        _stack_switches(pack)
    pack.read_lanes = {}
    pack.lower_pins = {
        k: (x + 4, z) for k, (x, z) in pack.sites.items() if k in c.ingress.inputs
    }
    pack.lower_pins.update({
        name: (2 * pack.left[0, v], 4 * i) for i, (name, v) in enumerate(c.inputs.items())
        if name in c.ingress.inputs
    })
    if len(set(pack.lower_pins.values())) != len(pack.lower_pins):
        raise ValueError("duplicate registered input contact")
    pack.toggle_sites = _toggle_sites(pack)
    occupied = {z for key,z in pack.fixed.items() if key[1] not in c.read_pins.values()}
    tiered = _stack(c)
    if tiered:
        _read_exits(pack, replay=replay)
    for b in (() if tiered else c.partition.banks):
        area = pack.areas[b.name]
        rows = sorted(
            (row for row in range(_mask_size(c)[1] // 2 + 2, nz) if row not in occupied),
            key=lambda t: (abs(2 * t - area.z - 4), t),
        )[:b.width]
        if replay:
            rows = [pack.coord[0, c.read_pins[k]] for k in b.outputs()]
            if rows != sorted(set(rows)) or set(rows).intersection(occupied):
                raise ValueError("crossed memory exit contacts")
        if len(rows) != b.width:
            raise ValueError("short of near-memory readout lanes")
        occupied.update(rows)
        for name, row in zip(b.outputs(), sorted(rows), strict=True):
            x, _, _ = area.output(name.split(".")[-1])
            key = 0, c.read_pins[name]
            if replay and 2 * pack.spans[key].launch != x:
                raise ValueError("misaligned memory bitline")
            pack.fixed[key], pack.left[key] = row, x // 2
            pack.read_lanes[name] = (x, 2 * row)
    pack.lower_targets = {}
    for b in c.partition.banks:
        area = pack.areas[b.name]
        leads = defaultdict(list)
        for name in b.inputs():
            pin = name.split(".")[-1]
            x, y, z = area.input(pin)
            # Cross above the clock approach only after leaving its X lane.
            clocks = {a.input("clk")[0] for a in pack.areas.values() if a.tier >= area.tier}
            bend = next((d for d in (0, 2, -2) if x + d not in clocks), None)
            if bend is None:
                raise ValueError("no free write column beside the bank clock")
            approach = (8 if z > area.z else -8) if pin.startswith("din") else -12
            pack.lower_targets[name] = (x + bend, z + approach)
            if z == area.z:
                leads[x + bend].append((y, name))
        # A data pin and a low write literal can now share an X column.
        # Approach the higher socket from farther north so that its rise
        # cannot intersect the lower socket's horizontal elbow.
        for x, pins in leads.items():
            if len(pins) > 1:
                for index, (_, name) in enumerate(sorted(pins, key=lambda item: item[0])):
                    pack.lower_targets[name] = x, area.z - 8 - 4 * index
    pack.toggle_rows = {}
    for index,name in enumerate(c.partition.toggles):
        x, _, z = toggle_position(pack, index)
        node = storage_cut.sense(name)
        if node in c.read_pins:
            key = 0, c.read_pins[node]
            if replay:
                z = 2 * pack.coord[key] - 9
                if not 0 <= z < 2 * nz or 2 * pack.spans[key].launch != x + 4:
                    raise ValueError("moved copper Q tap")
            pack.fixed[key], pack.left[key] = (z+9)//2, (x+4)//2
            pack.read_lanes[node] = (x+4,z+9)
        pack.toggle_rows[name] = z
        pack.lower_pins[name] = (x+4,z+9)
        pack.lower_targets[storage_cut.enable(name)] = (x + 4, 0)
    if len(set(pack.lower_pins.values())) != len(pack.lower_pins):
        raise ValueError("copper return collides with an ingress port")


def ingress_plan(c, *, fold=False):
    """Give each binding one isolated exit, including shared data and Q bits."""
    source = storage_cut.independent_contacts(c.ingress)
    base = fabric.plan(source, "balanced")
    depth = base.depth + 2 + int(base.depth % 2 == 0)
    rows = [base.rows[0], {v: fabric.Gate((v,)) for v in base.rows[0]}, *base.rows[1:]]
    ids = list(source.outputs.values())
    while len(rows) <= depth:
        rows.append({v: fabric.Gate((v,)) for v in ids})
    if fold:
        # Both orthogonal egress relays can disappear together only when
        # every bank output already has an independent, odd-plane driver.
        if (depth < 3 or set(rows[-3]) != set(ids)
                or any(g.args != (v,) or g.inv for row in rows[-2:] for v, g in row.items())):
            raise ValueError("cannot fold a live ingress gate into a bank pin")
        rows = rows[:-2]
    return fabric.Plan(source, rows, base.level, base.uses, compact=True, input_pad=1)


def branch_inputs(pack):
    """Tap a post-slave Q locally before its long leg to the write deck.

    A direct-address branch is four blocks below its westbound mask lead.
    It need not first descend to the write deck and climb all the way back.
    """
    c = pack.plan.c
    external = {c.state[k] for k in (c.program or {}).get("address", ())}
    if _stack(c) and pack.distributed_io and (c.program or {}).get("direct"):
        pack.address_branch_drop = 4
        external.clear()
    if not _stack(c) or not pack.distributed_io:
        external.update(c.outputs.values())
    pack.branch_names = {
        k for k in c.state if k in pack.lower_pins and c.state[k] not in external
    }
    for name in pack.branch_names:
        x, z = pack.sites[name]
        pack.lower_pins[name] = (x + 6, z)
    if len(set(pack.lower_pins.values())) != len(pack.lower_pins):
        raise ValueError("branched return crosses a lower input contact")


def _buried_clocks(pack, depth):
    """Reserve real clock branches, their beds and their north approaches."""
    top = _write_plane(pack, depth)
    base = top - 4 * depth
    blocked = set()
    for a in pack.areas.values():
        if a.clock_y - 1 > top:
            continue
        spec = a.spec
        _, _, basement = _clearance(spec.rows, spec.width, spec.groups)
        for x, y, z in basement:
            if base - 1 <= a.plane + y <= top:
                blocked.add((a.x + a.local_x(x), a.plane + y - base, a.z + z))
        x, _, z = a.input("clk")
        for y in (a.clock_y - 1, a.clock_y):
            if base - 1 <= y <= top:
                blocked.update((x, y - base, u) for u in range(z))
    return frozenset(blocked)


def _column_guards(pack):
    """Insulate return shafts and both arms of fast address downlinks."""
    from .toggle_copy import read_launches

    c = pack.plan.c
    active = read_launches(c)
    protected = set()
    for name in pack.lower_pins.keys() & pack.sites.keys():
        x, z = pack.sites[name]
        protected.add((x + 3, z + 1))
        if name not in getattr(pack, "branch_names", ()):
            protected.add((x + 7, z + 1))
        elif name in active:
            protected.update(((x + 2, z + 1), (x + 4, z + 1), (x + 3, z), (x + 3, z + 2)))
    for i, name in enumerate(c.partition.toggles):
        x, _, _ = toggle_position(pack, i)
        z = pack.toggle_rows[name] + 10
        protected.add((x + 1, z))
        if storage_cut.sense(name) in c.read_pins:
            protected.add((x + 5, z))
    return frozenset(protected)


def lower(pack, *, seed=17, iters=280, replay=None):
    from . import memory_mesh, toggle_clock

    c = pack.plan.c
    toggle_clock.place(pack)
    nominal = ingress_plan(c, fold=getattr(pack, "fold_ingress", False))
    nominal.folded = "mesh" in replay if replay else _stack(c) or getattr(pack, "sparse", False)
    guards = _column_guards(pack) if nominal.folded else frozenset()
    tiered = (nominal.folded and nominal.depth > 1 and getattr(pack, "branch_names", None)
              and getattr(pack, "read_turns", None)
              and len({a.tier for a in pack.areas.values()}) > 1)

    def candidates():
        if tiered and (not replay or "memory_mesh" in replay):
            from .checkpoint import fingerprint

            for compact in (True, False):
                layout = memory_mesh.schedule(pack, nominal, guards, compact=compact)
                if layout and (not replay or fingerprint(layout[0]) == replay.get("binding")):
                    yield layout
        if not replay or "memory_mesh" not in replay:
            yield nominal, _buried_clocks(pack, nominal.depth) if nominal.folded else ()

    def pinout(sub):
        if plan.folded:
            sub.memory_guards = guards
            sub.memory_blocks = blocked

        def terminal(d, n, point):
            x, z = point
            sub.left[d, n], sub.fixed[d, n] = (z // 2, x // 2) if d % 2 else (x // 2, z // 2)

        for name, n in plan.c.inputs.items():
            terminal(getattr(plan, "input_layers", {}).get(n, 0), n, pack.lower_pins[name])
        for name, n in plan.c.outputs.items():
            terminal(getattr(plan, "output_layers", {}).get(n, plan.depth), n, pack.lower_targets[name])

    # Vary the analytic start before enlarging a tier. All attempts retain
    # exactly the same physical terminals and an independently verified DAG.
    retries = 3 if nominal.folded and not replay else 1
    failure = None
    for plan, blocked in candidates():
        for trial in range(retries):
            try:
                routed = negotiated.Packed(
                    plan, *pack.grid, seed=seed + 19 * trial,
                    iters=min(iters, 56) if plan.folded else iters,
                    padding=0, pinout=pinout, escape=3, diagnose=True, checkpoint=replay,
                )
            except negotiated.Congested as exc:
                failure = exc
                continue
            layers = getattr(plan, "input_layers", {})
            pack.inlet_lifts = {name: 4 * layers[n] for name, n in plan.c.inputs.items() if n in layers}
            return routed
    if failure is not None:
        raise failure
    raise ValueError("invalid elevated memory checkpoint")


def fold_ingress(pack, *, seed=17, iters=430):
    """Place bank outputs directly on the last active Z plane of a copy."""
    from copy import copy
    from . import sat_route

    if not getattr(pack, "stacked", False):
        raise ValueError("ingress folding requires stacked decks")
    if getattr(pack, "fold_ingress", False):
        pack.ingress.validate()
        return pack
    result = copy(pack)
    result.fold_ingress = True
    result.ingress = lower(result, seed=seed, iters=iters)
    if result.ingress.collisions:
        sat_route.legalize(result.ingress, 5, budget_s=30, window=(7, 2))
    result.ingress.validate()
    return result


def _continue(pack, seed, rounds, *, reach=15, preserve=False):
    """Reheat only the neighborhood of the remaining crossings."""
    from ..synth import refine

    nx, nz = pack.grid
    step = refine.Pass(
        nx, nz, seed, rounds, escape=0 if preserve else pack.escape,
        heat=5 if preserve else 7, quiet_skip=150 if preserve else 95,
        exchange_radius=9 if preserve else 6, history_divisor=2 if preserve else 3,
        reheat_period=11 if preserve else 19, relay_radius=10 if preserve else 8,
        preserve_launch=preserve,
    )
    windows = {
        k: (max(0, pos - reach), min((nx if k[0] % 2 else nz) - 1, pos + reach))
        for k, pos in pack.coord.items()
        if k not in pack.fixed and (preserve or not any(u in pack.left for u in pack.neighbors(k)))
    }
    refine.compact(pack, refine.ROOT / "build/bin", [step], limits=windows,
                   allow_congested=True, timeout=900)


def _split_in_frame(pack):
    """Separate crossing routes without translating a single macro contact."""
    from . import frame_repair, terrace, track_split

    if pack.collisions <= 24:
        trial = frame_repair.repair(pack)
        if trial is not None:
            try:
                terrace.clear(trial)
                return trial
            except (negotiated.Congested, TimeoutError):
                pass
    # Ordered splitting moves a whole lane group. Unordered splitting can
    # use a gap halfway along that lane and leave both extremities fixed.
    for ordered in (True, False):
        try:
            trial = track_split.split(pack, ordered=ordered)
            if (trial.grid != pack.grid or trial.left != pack.left or
                    trial.fixed != pack.fixed or trial.sites != pack.sites):
                continue
            read_contacts(trial, replay=True)
            terrace.clear(trial)
            trial.validate()
            return trial
        except (ValueError, TimeoutError):
            continue
    return None


def _legalize(pack, replay, *, gates=False):
    from . import sat_route, terrace

    if getattr(pack, "sparse", False):
        if pack.collisions:
            raise negotiated.Congested(f"{pack.collisions} unresolved direct shaft incidences")
        pack.validate()
        if gates and not hasattr(pack, "clearance"):
            pack.clearance = dict(crossings=0, repaired=0)
        return pack
    if pack.collisions > 500:
        raise negotiated.Congested(f"overloaded placement, {pack.collisions} incidences")
    if pack.collisions:
        if gates and pack.collisions <= 128:
            split = _split_in_frame(pack)
            if split is not None:
                return split
            from .local_jog import solve
            detailed = solve(pack)
            if detailed is not None:
                terrace.clear(detailed, replay=True)
                return detailed
        for radius in (2, 4, 7):
            try:
                sat_route.legalize(pack, radius, budget_s=35, window=(radius + 2, 1),
                                   blocked_vias=terrace.crossings(pack) if gates else None)
                break
            except (TimeoutError, negotiated.Congested):
                if radius == 7:
                    raise
    pack.validate()
    if gates:
        terrace.clear(pack, replay=bool(replay))
    return pack


def route(plan, grid, *, seed=17, iters=600, padding=1, escape=3, replay=None, progress=None,
          distributed=True, permutation=None, panel=None):
    """Replay uses independent fingerprints for each grid and fixed pin sets."""
    if padding < 1:
        raise ValueError("near-memory routing requires a separate pin escape plane")
    c = plan.c
    if replay:
        distributed = replay.get("distributed_io", False)
    if permutation is not None:
        if replay or not distributed:
            raise ValueError("a custom register order requires a new distributed route")
        names = list(permutation)
    else:
        names = list(c.state) if replay else order(c, grid, distributed=distributed, panel=panel)

    def contacts(pack):
        if distributed:
            pixel_panel.switch_sites(pack, *pack.grid)
        read_contacts(pack)

    pack = negotiated.Packed(
        plan, *grid, seed=seed, iters=iters, padding=padding, permutation=names,
        diagnose=True, escape=escape, lamp_panel=None if distributed else panel, checkpoint=replay,
        pinout=contacts if not replay else None,
    )
    if replay and not hasattr(pack, "read_lanes"):
        read_contacts(pack, replay=True)
    if progress:
        progress("compute", pack)
    if not replay and not getattr(pack, "sparse", False):
        # Initial negotiation may leave a few long buses with no legal
        # one-track move. Refresh prices rather than let a local split
        # shift the fixed bitline columns or pierce a capture shelf.
        from copy import copy

        best = pack
        detailed = None
        for index in range(11):
            if not pack.collisions or pack.collisions > 800:
                break
            if pack.collisions <= 16 and pack.collisions <= best.collisions:
                split = _split_in_frame(pack)
                if split is not None:
                    best = split
                    break
                if detailed is None:
                    from .local_jog import solve
                    detailed = solve(pack)
            # The free movement pass keeps every terminal and capture
            # immutable. Only its neighbouring junctions can now leave
            # their initial escape windows to route around a long bus.
            free = index >= 3 and best.collisions <= 64
            pack = copy(best if free else pack)
            pack.coord = pack.coord.copy()
            restart = (seed + index * (index + 9)) & 0x7FFFFFFF
            radius = 9 + 7 * ((index - 3) % 4) if free else 15
            rounds = min(iters, 300) if free else min(2 * iters, 2400)
            _continue(pack, restart, rounds, reach=radius, preserve=free)
            if (pack.collisions, pack.length) < (best.collisions, best.length):
                best = pack
            if progress:
                progress("repair", pack)
        pack = detailed if best.collisions and detailed is not None else best
    pack = _legalize(pack, replay, gates=True)
    if progress:
        progress("shelves", pack)
    pack.tree = pack.buried = pack.htree = pack.ring = pack.console = True
    pack.distributed_io = distributed
    pack.console_depth = 10
    pack.fast_trunk = False if replay is None else replay["fast_trunk"]
    if replay and not (replay.get("compact_decks") and replay.get("stacked")):
        raise ValueError("legacy deck coordinates cannot drive Weave 3 emission")
    pack.compact_decks = pack.stacked = True
    pack.fold_ingress = bool(replay.get("fold_ingress")) if replay else _stack(c)
    if ((not replay and c.cluster_cover != "compact") or (replay and replay.get("branched"))):
        branch_inputs(pack)
    upper = replay and replay["ingress"]
    try:
        pack.ingress = lower(pack, seed=seed, iters=max(160, iters // 2), replay=upper)
    except (ValueError, TimeoutError):
        if replay or not pack.fold_ingress:
            raise
        pack.fold_ingress = False
        pack.ingress = lower(pack, seed=seed, iters=max(160, iters // 2))
    if progress:
        progress("ingress", pack.ingress)
    _legalize(pack.ingress, upper)
    if getattr(c,"native_cells",None) and not getattr(pack, "sparse", False):
        from .compact_compound import reserve
        pack.native_turns = reserve(pack)
    return pack
