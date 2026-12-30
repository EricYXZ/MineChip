"""Place memory interface logic in the free volumes between physical arrays.

The uncompressed ingress graph only defines its Boolean terminals. Each
write/address socket has its own deadline, measured from the real pin, and
each registered launch can stop descending when all its loads are reachable.
The ordinary mesh solver then sees the actual elevated contacts and obstacles.
"""

from __future__ import annotations

from collections import defaultdict
from copy import copy
from dataclasses import replace

from ..synth import storage_cut, word_gate
from . import mesh_route, near_bank, near_emit, near_place, negotiated
from .die import Geometry


def _pins(pack):
    c = pack.plan.c
    for bank in c.partition.banks:
        area = pack.areas[bank.name]
        for name in bank.inputs():
            yield name, area.input(name.rsplit(".", 1)[-1])
    for index, name in enumerate(c.partition.toggles):
        x, y, _ = near_place.toggle_position(pack, index)
        yield storage_cut.enable(name), (x + 4, y + near_place.toggle_lift(pack) - 2,
                                          pack.toggle_rows[name])


def _obstructions(pack, pins, base, outlets):
    """Dry-fit the bare macros and all permanent connections above the mesh."""
    top = base + 4 * max(outlets.values())
    scratch = Geometry(base=0)
    scratch.pack = pack
    mask = set()

    def body(blocks):
        for x, h, z in blocks:
            if base - 1 <= h <= top:
                mask.add((x, h - base, z))

    def stem(pin):
        x, h, z = pin
        # All optional balancing bends are north of the routing frame.
        body((x, y, t) for t in range(z) for y in (h - 1, h))

    for bank in pack.plan.c.partition.banks:
        area = pack.areas[bank.name]
        if area.clock_y - 1 > top:
            continue
        tile = near_bank.Array(replace(area.spec, q_y=0), None)
        body(area.point((x, y + area.plane, z)) for x, y, z in tile.blocks)
        stem(area.input("clk"))
        for name in bank.outputs():
            start = area.output(name.rsplit(".", 1)[-1])
            if start[1] <= top:
                near_emit._read(scratch, name, start)
    for index, name in enumerate(pack.plan.c.partition.toggles):
        x, h, _ = near_place.toggle_position(pack, index)
        z = pack.toggle_rows[name]
        h += near_place.toggle_lift(pack)
        tile = near_bank.make_toggle(q_y=0)
        body((x + u, y + h, z + v) for u, y, v in tile.blocks)
        stem((x, tile.inputs["clk"][1] + h, z))
        # A copper bulb also responds to a directly powered neighbor.
        for reg in tile.registers.values():
            u, y, v = reg["q"]
            body((x + u + dx, y + h + dy, z + v + dz) for dx, dy, dz in (
                (0, -1, 0), (0, 1, 0), (-1, 0, 0), (1, 0, 0), (0, 0, 1), (0, 0, -1)
            ))
    starts = set()
    for name, end in pins.items():
        x, z = pack.lower_targets[name]
        start = x, base + 4 * outlets[name], z
        scratch.solid(start, "register")
        near_emit._write(scratch, start, end)
        starts.add(start)
    body(scratch.blocks.keys() - starts)
    return mask


def _receiver(x, y, z):
    """Bulb, reader, relay and two restoring turns underneath an input."""
    metal = ((3, -3, 1), (4, -4, 1), (4, -3, 1), (5, -4, 1), (5, -3, 1),
             (6, -3, 1), (6, -3, 0), (6, -2, 0), (6, -1, 0))
    empty = ((2, -3, 1), (3, -4, 1), (3, -3, 0), (3, -3, 2))
    return {(x + dx, y + dy, z + dz) for dx, dy, dz in (*metal, *empty)}


def _sources(pack, plan, late, mask, outlets, guards, slack):
    """Move only registered copies. Hold the switches and T feedback fixed."""
    from .toggle_copy import read_launches

    fixed = {(x, 4 * d, z) for name, d in outlets.items()
             for x, z in (pack.lower_targets[name],)}
    priority = read_launches(pack.plan.c)
    pitch = word_gate.pitch(pack.plan.c)
    stride = pitch // 2
    first_exit = min(outlets.values())
    bands = min(3, first_exit // stride + 1)
    lifted = {}
    for name, node in plan.c.inputs.items():
        if name not in pack.branch_names:
            continue
        x, z = pack.sites[name]
        deadline = late[0, node]
        gap = slack
        if not slack and deadline <= first_exit + 2:
            # Colour neighbouring low receivers across independent routing
            # bands. A two-pitch rise leaves room for both orthogonal feeds.
            # Later high-pin cones still terminate as close as possible to Q.
            gap = stride * ((x // pitch + z // pitch) % bands)
        for d in range(deadline - gap, 0, -1):
            pad = x + 6, 4 * d, z
            box = _receiver(x, 4 * d, z)
            if any(q in mask or q in fixed for q in box | {pad}):
                continue
            if name not in priority and any(
                (u, v) in guards and (u, v) != (x + 3, z + 1) for u, _, v in box
            ):
                continue
            lifted[node] = d
            mask.update(box)
            fixed.add(pad)
            break
    return lifted


def _earliest(parents, sources):
    times = {}
    for k, previous in parents.items():
        times[k] = (1 + max(times[a] for a in previous) if previous else sources.get(k[1], 0))
    return times


def schedule(pack, nominal, guards, *, compact=True):
    """Generate a deterministic staggered write schedule from endpoint geometry."""
    plan = negotiated.prepare_plan(nominal, 0)
    parents = mesh_route.predecessors(plan)
    first = _earliest(parents, {})
    pins = dict(_pins(pack))
    names = {(plan.depth, node): name for name, node in plan.c.outputs.items()}
    if set(pins) != set(names.values()) or not names.keys() <= parents.keys():
        raise ValueError("memory terminal bindings differ from the ingress cut")
    # Keep one physical input plane below the clock, then find the highest
    # common start satisfying every real gate chain and its two final turns.
    base = min(near_place.bank_floor(pack) - 6,
               min(pins[name][1] - 2 - 4 * first[k] for k, name in names.items()))
    # A common strobe ends below the row decoder. Other data can rise
    # alongside the array, up to its first row fork. On a crowded frame
    # the second schedule leaves a complete pair of ranks for fanout
    # beneath the decoder. Both carry the full voxel mask below.
    top = [a.spec for a in pack.areas.values() if a.tier == 0]
    upper = min(a.row_y + a.channel_drop + 2 if compact else a.row_y - 6 for a in top)
    outlets = {name: (min(y, upper) - 2 - base) // 4 for name, (_, y, _) in pins.items()}
    if min(outlets.values()) < 1 or max(outlets.values()) <= min(outlets.values()):
        return None
    children = defaultdict(list)
    for k, previous in parents.items():
        for a in previous:
            children[a].append(k)
    late = {}
    for k in reversed(parents):
        late[k] = (outlets[names[k]] if k in names
                   else min((late[b] - 1 for b in children[k]), default=first[k]))
        if late[k] < first[k]:
            return None
    mask = _obstructions(pack, pins, base, outlets)
    lifted = _sources(pack, plan, late, mask, outlets, guards, 0 if compact else 2)
    if not lifted:
        return None
    early = _earliest(parents, lifted)
    result = copy(plan)
    result.inlet_base = base
    result.input_layers = lifted
    result.output_layers = {k[1]: outlets[name] for k, name in names.items()}
    result.rows = [{} for _ in range(max(outlets.values()) + 1)]
    for k in parents:
        d, node = k
        at = early[k] + round((late[k] - early[k]) / 2) if d else early[k]
        if k in names:
            at = late[k]
        if node in result.rows[at]:
            raise ValueError("ambiguous scheduled memory pin")
        result.rows[at][node] = plan.rows[d][node]
    mesh_route.predecessors(result)
    return result, frozenset(mask)
