"""Legal, joint channel moves for memory-coupled three-dimensional dies.

One coordinate represents an entire conductor lane or its launch socket. A
directed cut moves sets of interlocked lanes together. Channel order, register
sites and both sides of every memory contact are constraints, not soft costs.
"""

from __future__ import annotations

from copy import copy
from collections import Counter

from . import compact_route, cluster_timing, terrace
from .delay_cut import _Cost
from ..synth.packing import Span


def _projection(pack, axis):
    # A hard socket can end at either side of a plane on either deck. In
    # particular the last ingress row is odd, unlike a register landing.
    order = compact_route._Order()
    lock = set()
    positions = {}
    outputs = {}
    wires = []
    for k in pack.keys:
        lane = k[0] % 2 != axis
        value = pack.coord[k] if lane else pack.spans[k].launch
        i = order.var(value)
        positions[k] = i, 0
        if (lane and k in pack.fixed) or (not k[0] and k in pack.left):
            lock.add(i)
        if not lane and k in pack.left:
            out = order.var(pack.left[k])
            outputs[k] = out, 0
            lock.add(out)
    for d, row in enumerate(pack.plan.rows):
        keys = [(d, n) for n in row]
        if d % 2 != axis:
            compact_route._lanes(pack, keys, axis, order, positions)
            continue
        compact_route._taps(pack, keys, order, positions, outputs)
        for k in keys:
            for part, others in enumerate((pack.sources[k], pack.sinks[k])):
                pins = [positions[k], *(positions[v] for v in others)]
                if part and k in outputs:
                    pins.append(outputs[k])
                if len(pins) > 1:
                    wires.append(pins)
    return order, positions, wires, lock


def _place(pack, axis, positions, points):
    result = copy(pack)
    result.coord = pack.coord.copy()
    result.spans = {}
    for k, (i, _) in positions.items():
        if k[0] % 2 != axis:
            result.coord[k] = points[i]
    for k, (i, _) in positions.items():
        span = pack.spans[k]
        t = span.launch if k[0] % 2 != axis else points[i]
        collect = t - span.step
        pins = [t, collect, *(result.coord[u] for u in pack.neighbors(k))]
        if k in pack.left:
            pins.append(pack.left[k])
        result.spans[k] = Span(min(pins), max(pins), collect, t)
    result.length = sum(s.hi - s.lo + 1 for s in result.spans.values())
    return result


def _pressure(pack, axis):
    """Envelope at the 2.5/97.5 percentiles; charge whole chunk crossings.

    The one-block halo is included on both sides. For fixed X/Z the penalty
    is separable. The exact all-phase count is evaluated after voxelization.
    """
    lanes = sorted(pack.coord[k] for k in pack.keys if k[0] % 2 != axis)
    low = lanes[len(lanes) // 40]
    high = lanes[-1 - len(lanes) // 40]

    def penalty(i):
        outside = max(0, low - i, i - high)
        steps = max(
            0, (2 * low - 1) // 16 - (2 * i - 1) // 16, (2 * i + 1) // 16 - (2 * high + 1) // 16
        )
        return outside + steps * 5

    return [penalty(i) for i in range(pack.grid[axis])]


def _times(pack):
    """All real inlet-to-outlet Manhattan paths, omitting fixed decoder costs."""
    end = pack.plan.depth
    arr = {}
    for k in pack.keys:
        arr[k] = max(
            (
                arr[j]
                + abs(pack.coord[k] - pack.spans[j].launch)
                + abs(pack.coord[j] - pack.spans[k].launch)
                + 2
                for j in pack.sources[k]
            ),
            default=0,
        )
    return {
        name: arr[end, n] + abs(pack.spans[end, n].launch - pack.left[end, n])
        for name, n in pack.plan.c.outputs.items()
    }


def _caps(pack):
    guarded = copy(pack)
    guarded.guard_caps = True
    return terrace.crossings(guarded)


def cap_conflicts(pack):
    return [
        (a, b) for (a, b), mask in _caps(pack).items() if (pack.coord[b], pack.coord[a]) in mask
    ]


def _axis(pack, axis, steps, *, memory=False, prepare_caps=False):
    order, positions, wires, locked = _projection(pack, axis)
    pressure = _pressure(pack, axis)
    width = pack.grid[axis]
    previous = order.original
    current = pack
    admitted = 0
    crossings = {} if memory else terrace.crossings(pack)
    caps = _caps(pack) if prepare_caps else {}
    ports = _times(pack) if memory else None
    timing = None if memory else cluster_timing.Paths(pack)
    wire = compact_route._steps(pack)
    for step in steps:
        cost = _Cost(previous, step)
        for pins in wires:
            cost.span(pins, weight=3)
        for k, (i, _) in positions.items():
            x = previous[i]
            if 0 <= x + step < width:
                cost.unary[i] += pressure[x + step] - pressure[x]
        # Weight the true arrival cone on both sides of the cut. Only real
        # source-to-sink arcs are priced, not an all-to-all bounding box.
        if timing is not None:
            peak = timing.worst()
            for k in pack.keys:
                if timing.arr[k] + timing.tail[k] < peak - 55:
                    continue
                for u in pack.sources[k]:
                    margin = peak - timing.arr[u] - timing.arc(u, k) - timing.tail[k]
                    if margin < 55:
                        cost.pair(positions[k], positions[u], max(1, (55 - margin) // 3))
        blocked = locked.copy()
        for (a, b), mask in crossings.items():
            x, z = current.coord[b], current.coord[a]
            if (x + step * (1 - axis), z + step * axis) in mask:
                blocked.add(positions[a if axis else b][0])
        if prepare_caps:
            # One candidate via coordinate per axis, so cap clearance is a
            # unary term. A lane can serve several independently blocked vias.
            for (a, b), mask in caps.items():
                x, z = current.coord[b], current.coord[a]
                i = positions[a if axis else b][0]
                here = (x, z) in mask
                there = (x + step * (1 - axis), z + step * axis) in mask
                if there and not here:
                    blocked.add(i)
                if here and not there:
                    cost.unary[i] -= 50000
        if len(cost.unary) > 400_000:
            break
        points, gain = cost.solve(blocked, order, width)
        if gain >= 0:
            continue
        trial = _place(pack, axis, positions, points)
        steps_now = compact_route._steps(trial)
        repaired = (len(cap_conflicts(current)) - len(cap_conflicts(trial))) if prepare_caps else 0
        if steps_now > wire + max(0, repaired) * 100:
            continue
        if memory:
            # Read address changes can affect all the following logic.
            # Do not trade increased bitline arrival for a shorter data pin.
            times = _times(trial)
            if any(times[n] > ports[n] for n in ports if "addr" in n) or max(times.values()) > max(
                ports.values()
            ):
                continue
            ports = times
        else:
            after = cluster_timing.Paths(trial)
            if after.worst() > timing.worst() + min(2, max(0, repaired)):
                continue
            timing = after
        current, previous, wire = trial, points, steps_now
        admitted += 1
    current.validate()
    if not memory:
        terrace.clear(current, replay=True)
    return current, admitted


def reserve_caps(pack, *, passes=2):
    """Make room above folded-wall launch points without moving bank pins."""
    trial = pack
    for i in range(passes):
        for axis in (1, 0):
            if not cap_conflicts(trial):
                break
            trial, _ = _axis(
                trial,
                axis,
                (1, -1, 2, -2, 3, -3) if i == 0 else (-1, 1, -3, 3, -2, 2),
                prepare_caps=True,
            )
    trial = copy(trial)
    trial.guard_caps = not bool(cap_conflicts(trial))
    return trial


def optimize_ingress(pack):
    result = copy(pack)
    for axis in (0, 1):
        result.ingress, _ = _axis(result.ingress, axis, (4, -4, 2, -2, 1, -1, 1, -1), memory=True)
    if cluster_timing.Paths(result).worst() > cluster_timing.Paths(pack).worst():
        return pack
    return result


def optimize(pack, *, passes=2):
    """Find an admissible interior solution before materializing physical cells."""
    if not 1 <= passes <= 8:
        raise ValueError("request 1..8 die refinement passes")
    original = pack
    accepted = Counter()
    for i in range(passes):
        for axis in (0, 1) if i % 2 == 0 else (1, 0):
            pack, n = _axis(pack, axis, (4, -4, 2, -2, 1, -1) if not i else (2, -2, 1, -1))
            accepted[axis] += n
    result = copy(optimize_ingress(pack))
    result.outline_optimization = dict(
        x_cuts=accepted[0],
        z_cuts=accepted[1],
        before=[compact_route._steps(original), compact_route._steps(original.ingress)],
        after=[compact_route._steps(result), compact_route._steps(result.ingress)],
        before_rt=cluster_timing.Paths(original).worst(),
        after_rt=cluster_timing.Paths(result).worst(),
    )
    return result
