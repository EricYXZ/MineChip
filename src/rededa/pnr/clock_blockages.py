"""Reserve the real latch and clock voxels before the XYZ data-plane search."""

from __future__ import annotations

from copy import copy
from math import isqrt
from types import SimpleNamespace

from ..synth import registers
from . import clustered, fast_trunk, gated_word, htree
from .die import Geometry
from .voxel import deck_levels


def _critical_launches(pack, stages, protected):
    """Reserve the few most exposed compute launches before data routing.

    A wide first fanout can be expensive even when its local collector is
    close. Estimate the longest path through each placed tree and include
    the complete descent of the source register. Neither this estimate nor
    a reservation authorizes a wall. The independent timing graph chooses
    the actual conversions after every intervening voxel is known.
    """
    pos = getattr(pack, "mesh_seed", None)
    if not pos:
        return ()
    c = pack.plan.c
    limit = isqrt(len(c.state)) // 2
    if not limit:
        return ()
    delay = {}
    for key in reversed(pack.keys):
        x, z = pos[key]
        y = stages[key[0]]["y"]
        delay[key] = max((
            delay[v] + 1.2 * (abs(x - pos[v][0]) + abs(z - pos[v][1]))
            + (stages[v[0]]["y"] - y) // 2 + int(pack.plan.rows[v[0]][v[1]].inv)
            for v in pack.sinks[key]
        ), default=0.)
    costs = {}
    for name, node in c.state.items():
        key = getattr(pack.plan, "state_layers", {}).get(node, 0), node
        if name in protected or not pack.sinks[key]:
            continue
        branches = max([len(pack.sinks[key])] + [len(pack.sinks[k]) for k in pack.sinks[key]])
        reach = min(branches, max(pack.grid) // 3)
        descent = stages[pack.plan.end(name)]["y"] - stages[key[0]]["y"]
        costs[name] = delay[key] + descent + 2 * reach
    return sorted(costs, key=costs.get, reverse=True)[:limit]


def clock_blockages(pack):
    """Return occupied physical positions, relative to the compute launch height.

    Mesh junctions own the conductive D, Q and WE contacts. This dry run
    contains their loads and drivers but leaves those contacts unclaimed.
    The lower path to a memory bank has no voxels on the compute planes.
    Its optional branch only changes the route *below* the local Q base.
    """
    plan = pack.plan
    c = plan.c
    if not getattr(pack, "sites", None) or not getattr(c, "clock", None):
        return frozenset()
    scratch = copy(pack)
    scratch.htree = scratch.tree = True
    scratch.ring = scratch.console = False
    scratch.lamp_panel = getattr(pack, "lamp_panel", None)
    # A physical input has a fixed launch even before the first placement.
    # The clock shaft must avoid the same switch risers on both passes.
    scratch.spans = {
        (0, pin): SimpleNamespace(launch=pack.left[0, pin])
        for pin in c.inputs.values() if (0, pin) in pack.left
    }
    chip = Geometry(clock=c.clock, base=0)
    chip.plan, chip.pack = plan, scratch
    chip.depth = plan.depth
    chip.front, chip.distributed_io = False, True
    chip.pins = {}
    clustered_design = hasattr(c, "partition")
    gaps = (clustered.clearances(plan) if clustered_design
            else dict.fromkeys(plan.returns.values(), 4))
    chip.stages = list(deck_levels(plan, 0, gaps))
    chip.top = chip.stages[-1]["y"]
    chip.bank_top = chip.top + 4
    if clustered_design:
        gated_word.prepare(chip)
        geometry = fast_trunk._geometry(chip)
        tiers, ax, az, order, _, available = geometry
        sx, sz, plane = fast_trunk._shaft(chip, tiers, ax, az, order, available)
        approach = htree.stages(abs(sx - ax.location) + abs(sz - az.location))
        # Above Y=-2 the stem has the same coordinates for every legal
        # inlet and delay balance. Delay settings cannot move a fork.
        chip.clock_corridors = set()
        fast_trunk.emit_tiers(chip, geometry, (sx, -2, sz), plane, approach)
        if chip.top in chip.gated_tops:
            chip.bank_top += gated_word.extra_height(c)
        scratch.lower_pins, scratch.branch_names = {}, ()
        registers.bank_tiles(chip)
    else:
        registers.columns(chip)
    from .toggle_copy import read_launches, reserve
    occupied = {pos for pos in chip.blocks if pos[1] >= -1}
    if clustered_design:
        occupied.update(chip.clock_corridors)
        # A bank read is on the path from Q through the address decoder,
        # back up the data lift, and through the next-state logic. Reserve
        # the *primary* return as well as its lower-deck branch before
        # negotiating any lanes. A repeater abutting both axes would make
        # the two opposing arms required by the physical wall impossible.
        urgent = read_launches(c) | set((getattr(c, "program", None) or {}).get("address", ()))
        urgent.update(_critical_launches(pack, chip.stages, urgent))
        contacts = {chip.registers[k].get("feedback", chip.registers[k]["q"]) for k in urgent}
        for link in chip.events:
            if link["kind"] != "column" or link["destination"] not in contacts:
                continue
            x, top, z = link["source"]
            bottom = max(-1, link["receiver"][1] + 2)
            occupied.update((x + dx, h, z + dz) for h in range(bottom, top)
                            for dx, dz in ((-1, 0), (1, 0), (0, 1), (0, -1)))
    else:
        # Non-register outputs on a pad board must reach the surface
        # above the clock tree. Keep their vertical pickups clear. D and
        # WE already have their own built-in risers at fixed positions.
        own = {(2 * pack.left[k], 2 * lane) for k, lane in pack.fixed.items()
               if k[0] == plan.depth and k in pack.left}
        occupied.update((x, chip.top, z) for x, y, z in chip.blocks
                        if chip.top < y <= chip.bank_top and (x, z) not in own)
    # Mechanisms see strong power on *any* neighboring conductor. Reserving
    # the block itself is insufficient on an unrestricted X/Z routing plane.
    # Also keep the head and actuator of a preplanned braced downlink clear.
    for pos, raw in chip.blocks.items():
        if not raw.startswith(("iron_trapdoor", "waxed_copper_bulb")):
            continue
        x, y, z = pos
        if y < -2:
            continue
        for dx, dy, dz in ((-1, 0, 0), (1, 0, 0), (0, 0, -1), (0, 0, 1),
                           (0, -1, 0), (0, 1, 0)):
            occupied.add((x+dx, y+dy, z+dz))
        if raw.startswith("iron_trapdoor"):
            occupied.update(((x, y + 2, z), (x, y + 1, z - 1), (x, y + 1, z + 1),
                             (x, y + 2, z - 1), (x, y + 1, z - 2),
                             (x - 1, y + 1, z - 1), (x + 1, y + 1, z - 1)))
    return frozenset(occupied) | reserve(pack)
