"""Move groups of contacts on a legal die using a directed minimum cut.

Each variable either keeps its coordinate or moves by the same signed step.
The energy is the exact interval length plus a penalty for distances along
near-critical paths. Recompute the longest path after each trial: a weighted
sum alone cannot certify improvement of the actual worst path.
"""

from __future__ import annotations

from . import compact_route, path_balance, terrace
from ..synth import refine


class _Cost:
    def __init__(self, coordinates, step):
        self.x = coordinates
        self.sign = 1 if step > 0 else -1
        self.delta = abs(step)
        self.edges = []
        self.unary = [0] * len(coordinates)

    def pair(self, a, b, weight):
        """Binary energy of a single absolute distance, including a crossing."""
        i, u = a
        j, v = b
        if i == j:
            return
        t = self.delta
        d = (self.x[i] + u - self.x[j] - v) * self.sign
        signed = max(-t, min(t, d))
        self.unary[i] += weight * signed
        self.unary[j] -= weight * signed
        if abs(signed) < t:
            penalty = weight * (t - abs(signed))
            self.edges.extend(((i, j, penalty), (j, i, penalty)))

    def span(self, pins, weight=1):
        """Price a multi-tap conductor once, independent of its fanout.

        A new upper bound costs one unit if ANY of the extremal pins
        cross it. A lower bound saves one unit only if ALL limiting pins
        move. One auxiliary vertex per distinct threshold represents
        these conditions, including ties and non-unit displacements.
        """
        if len(pins) == 2:
            self.pair(*pins, weight)
            return
        for sign in (-1, 1):
            ends = [((self.x[i] + offset) * sign * self.sign, i) for i, offset in pins]
            start = max(x for x, _ in ends) - self.delta
            for end in sorted({x for x, _ in ends if x > start}):
                group = {i for x, i in ends if x >= end}
                charge = (end - start) * sign * weight
                if len(group) == 1:
                    self.unary[next(iter(group))] += charge
                else:
                    h = len(self.unary)
                    self.unary.append(charge)
                    for i in group:
                        self.edges.append((i, h, -1) if sign > 0 else (h, i, -1))
                start = end

    def solve(self, frozen, order, width):
        n = len(self.unary)
        s, t = n, n + 1
        step = self.delta * self.sign
        for i, x in enumerate(self.x):
            if i in frozen or not order.floor[i] <= x + step < width - order.tail[i]:
                self.edges.append((i, t, -1))
        for i, j, gap, _ in order.edges:
            # Even a soft separation in the contraction search is now a
            # hard rule. There is no subsequent rip-up and reroute here.
            if self.x[j] - self.x[i] < gap + self.delta:
                self.edges.append((i, j, -1) if self.sign > 0 else (j, i, -1))
        base = 0
        for i, weight in enumerate(self.unary):
            if weight > 0:
                self.edges.append((i, t, weight))
            elif weight < 0:
                self.edges.append((s, i, -weight))
                base -= weight
        flow, take = refine.min_cut(n, self.edges)
        result = [v + step if take[i] else v for i, v in enumerate(self.x)]
        if flow > base or any(result[v] - result[u] < gap for u, v, gap, _ in order.edges):
            raise ValueError("inconsistent timing cut witness")
        return result, flow - base


def _paths(cost, pack, paths, axis, variables, left, margin, strength):
    """Weight the actual source-to-tap lengths, with no charge on idle branches."""
    peak = paths.worst()

    def weight(length):
        return round(strength * max(0, 1 - (peak - length) / margin) ** 3)

    for k in pack.keys:
        arrival, tail = paths.arr[k], paths.tail[k]
        if not k[0] or min(arrival, tail) < 0 or arrival + tail < peak - margin:
            continue
        if not axis and k in paths.endpoints:
            w = weight(arrival + abs(paths.seam[k] - paths.endpoints[k]) + paths.capture[k])
            if w:
                cost.pair(variables[k], left[k], w)
        for u in pack.sources[k]:
            w = weight(paths.arr[u] + paths.arc(u, k) + tail)
            if w:
                i, delta = variables[k]
                if k[0] % 2 == axis:
                    delta -= pack.spans[k].step
                cost.pair((i, delta), variables[u], w)


def _axis(pack, axis, steps, fast, *, strength=96):
    order, variables, left, anchors = compact_route.axis_order(pack, axis)
    fixed = set(anchors.values())
    fixed.update(variables[k][0] for k in pack.fixed if not k[0])
    wires = []
    for k in pack.keys:
        if k[0] % 2 != axis:
            continue
        for part, neighbors in enumerate((pack.sources[k], pack.sinks[k])):
            if not part and not k[0]:
                continue
            pins = [variables[k], *(variables[v] for v in neighbors)]
            if part and k in left:
                pins.append(left[k])
            if len(pins) > 1:
                wires.append(pins)
    current = pack
    points = order.original
    paths = path_balance._Paths(current, fast)
    vias = terrace.crossings(pack)
    for step in steps:
        cost = _Cost(points, step)
        for wire in wires:
            cost.span(wire)
        if strength:
            _paths(cost, current, paths, axis, variables, left, 140, strength)
        # Each change of axis holds the other one fixed, so forbidden
        # intersections amount to single-variable constraints.
        locked = fixed.copy()
        for (u, v), mask in vias.items():
            x, z = current.coord[v], current.coord[u]
            if ((x, z + step) if axis else (x + step, z)) in mask:
                locked.add(variables[u if axis else v][0])
        if len(cost.unary) > 400_000:
            break
        new, gain = cost.solve(locked, order, pack.grid[axis])
        if not gain:
            continue
        trial = compact_route.apply_axis(pack, axis, variables, left, anchors, new, validate=False)
        trial_paths = path_balance._Paths(trial, fast)
        if not strength or trial_paths.worst() <= paths.worst():
            current, points, paths = trial, new, trial_paths
    current.validate()
    return current


def refine_paths(pack, *, fast=True):
    """A legal pair of sweeps, with the original solution available on a tie."""
    pack.validate()
    steps = (16, -16, 8, -8, 4, -4, 2, -2, 1, -1)
    trial = _axis(_axis(pack, 0, steps, fast), 1, steps, fast)
    before = path_balance._Paths(pack, fast).worst()
    after = path_balance._Paths(trial, fast).worst()
    old = compact_route._steps(pack)
    new = compact_route._steps(trial)
    if (after, new) >= (before, old) or new > old + 32 * (before - after):
        return pack
    trial.delay_cut = dict(before_rt=before, after_rt=after, before_steps=old, after_steps=new)
    return trial
