"""Schedule and place wide, register-backed word arrays on the folded grid.

The clock boundary is fixed. Layer numbers below describe combinational
redstone rails, including repeaters and torch lifts, never extra flip-flops.
"""

from __future__ import annotations

from collections import defaultdict
import re
from statistics import median

from .panel_distribution import bank_seed


def schedule(circuit, levels, earliest, uses, depth):
    """Move hold muxes away from read wordlines and recover dependency order."""
    gates = circuit.gates
    for name, q in circuit.state.items():
        match = re.fullmatch(r".+\[(\d+)\]\[\d+\]", name)
        if not match:
            continue
        d = circuit.next[name]
        if d not in gates or len(gates[d].args) != 2 or uses.get(d):
            continue
        hold, data = gates[d].args
        if hold not in gates or data not in gates:
            continue
        if q in gates[data].args:
            hold, data = data, hold
        if q not in gates[hold].args or len(uses[hold]) != 1 or len(uses[data]) != 1:
            continue
        # Stagger the write muxes in groups of four adjacent words. Each
        # word retains its own enable. Leave room for one orthogonal data
        # layer and the mux's final collector.
        when = depth - 4 - 2 * ((int(match[1]) // 4) % 6)
        levels[hold], levels[data], levels[d] = when, when + 1, when + 2
        for target in uses[q]:
            args = gates[target].args
            if target == hold or len(args) != 2:
                continue
            selector = args[0] if args[1] == q else args[1]
            if len(uses[selector]) >= 4:
                # With one landing layer, even levels collect across Z.
                levels[target] = earliest[target] + earliest[target] % 2

    for k, gate in gates.items():
        levels[k] = max(levels[k], 1 + max(levels[x] for x in gate.args))
    last = max(levels[n] for n in circuit.terminals)
    return max(depth, last + last % 2)


def word_order(circuit, names, columns):
    """Align complete data words by bit, putting shared logic near the center.

    Perimeter Q contacts and the program address pins stay in their prescribed
    slots. Only rows wide enough for a complete word participate.
    """
    pinned = set(circuit.outputs.values())
    program = getattr(circuit, "program", None)
    if program:
        pinned.update(circuit.state[k] for k in program["address"])
    slots = [name if circuit.state[name] in pinned else None for name in names]
    words = defaultdict(list)
    for name in names:
        if circuit.state[name] in pinned:
            continue
        if m := re.fullmatch(r"(.+)\[(\d+)\]", name):
            words[m[1]].append(name)
    arrays = defaultdict(list)
    controls = []
    for word, bits in words.items():
        if len(bits) != columns:
            continue
        if m := re.fullmatch(r"(.+)\[\d+\]", word):
            arrays[m[1]].append(bits)
        else:
            controls.append(bits)
    if not arrays:
        return names
    for bank in reversed(list(arrays.values())):
        half = (len(bank) + 1) // 2
        controls = bank[:half] + controls + bank[half:]
    rows = iter(controls)
    for i in range(0, len(slots) - columns + 1, columns):
        if any(slots[i : i + columns]):
            continue
        word = next(rows, None)
        if word is None:
            break
        slots[i : i + columns] = word
    placed = set(slots)
    rest = iter(name for name in names if name not in placed)
    return [name or next(rest) for name in slots]


def seed(pack):
    """Minimize projected intervals with relay copies temporarily tied together.

    A track's coordinate fixes the taps of its neighbors on the perpendicular
    axis. Moving one coordinate costs the sum of distances to all other taps'
    intervals. Any point between the two middle endpoints minimizes that sum.
    """
    coords = bank_seed(pack, dict.fromkeys(pack.keys, 0))
    edges = ([], [])
    poses = (defaultdict(list), defaultdict(list))
    locked = ({}, {})
    for k in pack.keys:
        d, n = k
        axis = d % 2
        poses[axis][n].append(coords[k])
        if k in pack.fixed:
            locked[axis][n] = pack.fixed[k]
        group = {v for _, v in pack.neighbors(k)}
        if k in pack.left:
            locked[1 - axis][n] = pack.left[k]
            group.add(n)
        if len(group) > 1:
            edges[1 - axis].append(tuple(sorted(group)))
    for axis in (0, 1):
        values = {n: median(points) for n, points in poses[axis].items()}
        values.update(locked[axis])
        near = defaultdict(list)
        for group in edges[axis]:
            for n in group:
                if n not in locked[axis]:
                    near[n].append(tuple(x for x in group if x != n))
        order = sorted(near, key=lambda n: sum(map(len, near[n])))
        for sweep in range(18):
            for n in order if sweep % 2 else reversed(order):
                ends = []
                for group in near[n]:
                    positions = list(map(values.get, group))
                    ends.extend((min(positions), max(positions)))
                ends.sort()
                mid = len(ends) // 2
                lo, hi = ends[mid - 1], ends[mid]
                current = max(lo, min(hi, values[n]))
                if sweep < 4:
                    current = (lo + hi) / 2
                elif sweep >= 12:
                    current = current * 0.8 + (lo + hi) * 0.1
                values[n] = current
        for k in pack.keys:
            if k[0] % 2 == axis:
                coords[k] = round(values[k[1]])
    result = {k: pack.fixed.get(k, value) for k, value in coords.items()}
    if pack.plan.compact and pack.plan.input_pad:
        from .word_lanes import seed as align
        return align(pack, result)
    return result


def route(pack, iters):
    """Open the search radius in stages, then repair remaining local conflicts."""
    from ..synth import refine

    if type(iters) is not int or iters < 1:
        raise ValueError("banked routing requires at least one iteration")
    nx, nz = pack.grid
    pack.coord = seed(pack)
    pack.history = []
    remaining = iters
    for i, (radius, budget, swap) in enumerate(
        ((28, 24, 0), (76, 60, 2), (0, 85, 4), (32, iters, 5))
    ):
        if not remaining:
            break
        rounds = min(remaining, budget)
        limits = None
        if radius:
            limits = {
                k: (max(0, v - radius), min((nx if k[0] % 2 else nz) - 1, v + radius))
                for k, v in pack.coord.items()
                if k not in pack.fixed and k[0] not in (1, pack.plan.depth - 1)
            }
        step = refine.Pass(
            nx,
            nz,
            pack.seed + i,
            rounds,
            escape=pack.escape,
            peer_penalty=4,
            heat=10,
            quiet_skip=30,
            exchange_radius=swap,
            history_divisor=9,
        )
        refine.compact(
            pack,
            refine.ROOT / "build/bin",
            (step,),
            limits=limits,
            allow_congested=True,
            timeout=1500,
        )
        pack.history.append(
            dict(
                grid=pack.grid,
                operation="banked",
                rounds=rounds,
                incidences=pack.collisions,
                length=pack.length,
            )
        )
        remaining -= rounds
        if not pack.collisions:
            break
