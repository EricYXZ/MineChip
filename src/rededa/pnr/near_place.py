"""Pin-constrained two-deck placement of the compact read and write cones.

The upper grid keeps the compute state; a second, much shallower grid
receives only the Qs and levers used by the memory ports. Fixed contacts
are physical routing constraints on both grids, never logical aliases.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import ceil, sqrt
from functools import lru_cache

from ..synth import fabric, storage_cut
from . import near_bank, pixel_panel, negotiated

def macro_lift(pack, area):
    """Align all Q faces, leaving the read turn below the compute keepout."""
    return -16 - area.y


def bank_floor(pack):
    """Lowest clock socket, relative to the first compute plane."""
    return min(area.input("clk")[1] + macro_lift(pack, area) for area in pack.areas.values())


def ingress_drop(pack):
    """Leave a support plane below all clock sockets and preserve write phase."""
    return 4 * pack.ingress.plan.depth - bank_floor(pack) + 2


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

    def point(self, pos):
        x, y, z = pos
        return x + self.x, y, z + self.z

    def input(self, pin):
        return self.point(self.spec.inputs[pin])

    def output(self, pin):
        return self.point(self.spec.outputs[pin])


    @property
    def left(self):
        return self.x + min(pos[0] for pos in self.spec.inputs.values())

    @property
    def right(self):
        return self.x + max(pos[0] for pos in self.spec.inputs.values())

    @property
    def back(self):
        return self.z + self.spec.words.leaves[-1] + 1


def _mask_size(c):
    if not getattr(c, "program", None):
        return 0, 0
    from .program_bus import direct_rows

    words, address = len(c.program["words"]), len(c.program["address"])
    # Decoder pitch, data lift, ordered address bends and one service gap.
    return 2 * words + 8 + 2 * (address + 1) + 28, 2 * direct_rows(c.program).stop


def _tiles(c):
    for b in sorted(c.partition.banks, key=lambda b: (-len(b.rows), -b.width)):
        spec = near_bank.plan(b.rows, b.width, len(b.we), q_y=-16)
        xs = [p[0] for p in spec.inputs.values()]
        yield b.name, spec, min(xs), max(xs), spec.words.leaves[-1] + 1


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


def minimum_grid(c):
    """Account for bank area, reserved read rows, Q shafts and any mask tile."""
    tiles = list(_tiles(c))
    if not tiles:
        raise ValueError("no synchronous storage to fold")
    mask_w, mask_d = _mask_size(c)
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
    """Place complete memory masters at a shared read height, under logic."""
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
    if 4 * nc > nx or 3 * nr > nz:
        raise ValueError("register island exceeds grid")
    left = min(nx - 4 * nc, max(0, (nx - 4 * nc) * 3 // 4))
    front = max(0, (nz - 3 * nr) // 4)
    if getattr(c, "cluster_cover", None) in ("shared", "grouped","native"):
        left = (nx - 4 * nc) * 3 // 5
        front = (nz - 3 * nr) * 3 // 10
    return [left + 4 * i for i in range(nc)], [front + 3 * i for i in range(nr)]


def _locations(c, grid):
    nx, nz, nc = grid
    xs, zs = sites(c, grid)
    return [(2 * xs[j % nc], 2 * zs[j // nc]) for j in range(len(c.state))]


def _eligible(c, xy, areas):
    """Do not let a long shaft punch through ROM, a row or a port riser."""
    x, z = xy
    mask_x, mask_z = _mask_size(c)
    if z <= mask_z and x < mask_x:
        return False
    for area in areas.values():
        if (area.left - 6 <= x <= area.right
                and area.z - 14 <= z <= area.back + 2):
            return False
    return True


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
        minimum = _mask_size(c)[0] - 8
        candidates = [i for i in range(min(nc, len(loc))) if loc[i][0] >= minimum
                      and (1 + len(address)) * nc + i < len(loc)]
        if not candidates:
            raise ValueError("no aligned register column beside the address decoder")
        col = candidates[0]
        for k in address:
            slots.pop(initial.index(k))
        slots.update({(i + 2) * nc + col: k for i, k in enumerate(address)})
        pc_x, pc_z = loc[(1 + len(address)) * nc + col]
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
    eligible = {
        i for i in free if _eligible(c, loc[i], areas)
        and not (loc[i][1] <= pc_z and _mask_size(c)[0] - 34 <= loc[i][0] < pc_x)
    }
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
            positions[c.ingress.outputs[pin]] = [(pos[0], pos[2] - 12)]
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
    from .locality import arrange
    names = [slots[i] for i in range(len(c.state))]
    return arrange(c, loc, names, fixed, eligible_all, areas, grid=grid)


def read_contacts(pack, *, replay=False):
    """Assign a free short X row to each asynchronous read pin."""
    c = pack.plan.c
    nx, nz = pack.grid
    pack.areas = regions(c, pack.grid)
    pack.read_lanes = {}
    occupied = {z for key,z in pack.fixed.items() if key[1] not in c.read_pins.values()}
    for b in c.partition.banks:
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
    pack.lower_pins = {
        k: (x + 4, z) for k, (x, z) in pack.sites.items() if k in c.ingress.inputs
    }
    pack.lower_pins.update({
        name: (2 * pack.left[0, v], 4 * i) for i, (name, v) in enumerate(c.inputs.items())
        if name in c.ingress.inputs
    })
    if len(set(pack.lower_pins.values())) != len(pack.lower_pins):
        raise ValueError("duplicate registered input contact")
    pack.lower_targets = {}
    for b in c.partition.banks:
        area = pack.areas[b.name]
        for name in b.inputs():
            pin = name.split(".")[-1]
            x, y, z = area.input(pin)
            # Cross above the clock approach only after leaving its X lane.
            bend = 2 if x == area.input("clk")[0] else 0
            pack.lower_targets[name] = (x + bend, z - (8 if pin.startswith("din") else 12))
    pack.toggle_sites = _toggle_sites(pack)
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

    PC and visible words keep their reserved horizontal package turns.
    An auxiliary column has a two-block eastern offset at the second grid.
    """
    c = pack.plan.c
    external = set(c.outputs.values()) | {c.state[k] for k in (c.program or {}).get("address", ())}
    pack.branch_names = {
        k for k in c.state if k in pack.lower_pins and c.state[k] not in external
    }
    for name in pack.branch_names:
        x, z = pack.sites[name]
        pack.lower_pins[name] = (x + 6, z)


def lower(pack, *, seed=17, iters=280, replay=None):
    c = pack.plan.c
    plan = ingress_plan(c, fold=getattr(pack, "fold_ingress", False))

    def pinout(sub):
        for name, n in plan.c.inputs.items():
            x, z = pack.lower_pins[name]
            sub.left[0, n], sub.fixed[0, n] = x // 2, z // 2
        for name, n in plan.c.outputs.items():
            x, z = pack.lower_targets[name]
            sub.left[plan.depth, n], sub.fixed[plan.depth, n] = z // 2, x // 2

    sub = negotiated.Packed(
        plan, *pack.grid, seed=seed, iters=iters, padding=0,
        pinout=pinout, escape=3, diagnose=True, checkpoint=replay,
    )
    return sub


def fold_ingress(pack, *, seed=17, iters=430):
    """Place bank outputs directly on the last active Z plane of a copy."""
    from copy import copy
    from . import sat_route

    if not getattr(pack, "stacked", False):
        raise ValueError("ingress folding requires stacked decks")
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
    if replay:
        read_contacts(pack, replay=True)
    if progress:
        progress("compute", pack)
    if not replay:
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
    pack.fast_trunk = True if replay is None else replay["fast_trunk"]
    if replay and not (replay.get("compact_decks") and replay.get("stacked")):
        raise ValueError("legacy deck coordinates cannot drive Weave 3 emission")
    pack.compact_decks = pack.stacked = True
    pack.fold_ingress = bool(replay and replay.get("fold_ingress"))
    if ((not replay and c.cluster_cover != "compact") or (replay and replay.get("branched"))):
        branch_inputs(pack)
    upper = replay and replay["ingress"]
    pack.ingress = lower(pack, seed=seed, iters=max(160, iters // 2), replay=upper)
    if progress:
        progress("ingress", pack.ingress)
    _legalize(pack.ingress, upper)
    if getattr(c,"native_cells",None):
        from .compact_compound import reserve
        pack.native_turns = reserve(pack)
    return pack
