"""Limit simultaneous sink tracks of a register-backed redstone display.

The collected pins of a source cannot occupy the same lane on a single
routing plane. A high-fanout row mask can therefore impose a die width larger
than the entire computation. Replicate the source *in its existing layer*,
assign neighbouring consumers to a common local copy, then walk towards the
drivers. Endpoints, time boundaries and input launches are invariant.
"""

import math
from collections import Counter, defaultdict
from copy import copy
from itertools import combinations

from ..synth.fabric import Gate, Plan


def share_decoders(circuit, fanin, *, minimum=8):
    """Factor recurring pairs on a folded panel before scheduling the layers.

    Charge the two rails by their joint use divided by their individual
    fanouts. A column select reused across all rows then wins over a global
    control with a much wider reach. A positive input collector can be
    absorbed subject to the PDK limit. A negative one must remain a tap.
    """
    if type(fanin) is not int or fanin < 2 or type(minimum) is not int or minimum < 2:
        raise ValueError("invalid decoder fan-in or reuse threshold")
    gates = circuit.gates.copy()
    first = max([*gates, *circuit.sources], default=0) + 1
    # Each rewrite shortens at least 'minimum' consumers. Bound the
    # available new drivers by the dimensions of the actual lamp plane.
    for fresh in range(first, first + len(circuit.outputs)):
        pairs = Counter(
            pair
            for g in gates.values()
            if len(g.args) > 2
            for pair in combinations(sorted(set(g.args)), 2)
        )
        counts = Counter(x for g in gates.values() for x in g.args)
        candidates = [(x, k) for k, x in pairs.items() if x >= minimum]
        if not candidates:
            break

        def rank(item):
            times, (a, b) = item
            return times**2 / (counts[a] * counts[b])

        _, (a, b) = max(candidates, key=rank)
        operands = [a, b]
        for arg in (a, b):
            gate = gates.get(arg)
            if gate and not gate.inv and len(operands) - 1 + len(gate.args) <= fanin:
                operands.remove(arg)
                operands.extend(gate.args)
        gates[fresh] = Gate(tuple(dict.fromkeys(operands)))
        for key, g in gates.items():
            if key != fresh and len(g.args) > 2 and a in g.args and b in g.args:
                gates[key] = Gate(tuple(fresh if x == a else x for x in g.args if x != b), g.inv)
    # The process model and any bound physical program pins stay intact.
    # Restore dependency order and discard unused positive collectors.
    live = {}

    def emit(k):
        if k in live or k not in gates:
            return
        for x in gates[k].args:
            emit(x)
        live[k] = gates[k]

    for terminal in circuit.terminals:
        emit(terminal)
    result = copy(circuit)
    result.gates = live
    result.decoder_stats = dict(
        original=len(circuit.gates),
        shared=sum(k >= first for k in live),
        final=len(live),
        minimum=minimum,
    )
    return result


def distribute(plan: Plan, *, limit=16):
    if type(limit) is not int or limit < 4:
        raise ValueError("at least four local row taps are required")
    caps = {}
    if plan.compact:
        from .word_lanes import fanout_limits
        caps = fanout_limits(plan)
    rows = [r.copy() for r in plan.rows]
    clone = max((k for row in rows for k in row), default=0) + 1
    aliases = {}
    # Count before reverse cloning creates new pins on preceding rows.
    before = max(
        (max(Counter(v for g in row.values() for v in g.args).values(), default=0)
         for row in rows[1:]),
        default=0,
    )
    after = 0
    for d in range(len(rows) - 1, 0, -1):
        parents, children = rows[d - 1], rows[d]
        sinks = defaultdict(list)
        for child, gate in children.items():
            for source in gate.args:
                sinks[source].append(child)
        for source, pins in sinks.items():
            bound = caps.get((d, source), limit)
            if len(pins) <= bound or d == 1:
                after = max(after, len(pins))
                continue
            # A repowered line and a replicated collector have exactly the
            # same predecessors and inversion as the original. Do not copy
            # a Q, an external terminal, or a new sink into a different rank.
            driver = parents[source]
            if driver is None:
                raise ValueError("attempt to clone an external terminal")
            groups = (len(pins) + bound - 1) // bound
            stride = (len(pins) + groups - 1) // groups
            after = max(after, stride)
            for start in range(stride, len(pins), stride):
                pins_here = pins[start : start + stride]
                parents[clone] = driver
                aliases[clone] = source
                for child in pins_here:
                    cell = children[child]
                    children[child] = Gate(
                        tuple(clone if x == source else x for x in cell.args), cell.inv
                    )
                clone += 1
    result = Plan(
        plan.c, rows, plan.level, plan.uses, banked=plan.banked,
        compact=plan.compact, returns=plan.returns.copy(), input_pad=plan.input_pad,
    )
    result.copies = aliases
    result.distribution = dict(
        limit=limit, copies=len(aliases), initial_peak=before, final_peak=after
    )
    if caps:
        result.distribution["wordline_overrides"] = len(caps)
    return result


def bank_affinity(c, names, nc, nx, nz):
    """Shorten register feedback and the route from the instruction lifts.

    A bounded backward cone assigns a weight to each nearby launch pin.
    Exchange a pair of uncommitted locations only for a strict reduction
    of weighted Manhattan length. Pixel columns and PC taps never move.
    """
    if nc < 2 or len(names) <= nc or nx < nc * 4 or nz < 2 * ((len(names) + nc - 1) // nc):
        raise ValueError("register array does not fit the panel grid")
    sources = {v: k for k, v in c.state.items()}
    fixed = set(c.outputs.values())
    program = getattr(c, "program", {})
    fixed.update(c.state[k] for k in program.get("address", []))
    pinned = {sources[t] for t in fixed}
    nr = (len(names) + nc - 1) // nc
    points = {
        name: (round((nx - 4) * (j % nc) / (nc - 1)) + 1, round((nz - 2) * (j // nc) / (nr - 1)))
        for j, name in enumerate(names)
    }
    sources.update({v: k for k, v in c.inputs.items()})
    points.update({k: (nx // 2 + 8 - 2 * j, 10 + j) for j, k in enumerate(c.inputs)})
    if program:
        sources.update({v: k for k, v in c.program_pins.items()})
        start = points[c.program["address"][-1]][1] + 4
        points.update({k: (nx - 74, start + j) for j, k in enumerate(c.program_pins)})
    # Rank the nearby launch pins feeding each D, discounting wide cones.
    cones = {v: {k: 1.0} for v, k in sources.items()}
    for v in c.ties:
        cones[v] = {}
    for v, g in c.gates.items():
        mass = defaultdict(float)
        weight = 0.85 / math.sqrt(len(g.args))
        for x in g.args:
            for k, val in cones[x].items():
                mass[k] += val * weight
        cones[v] = dict(sorted(mass.items(), key=lambda x: -x[1])[:13])
    edge = defaultdict(Counter)
    for n, v in c.next.items():
        for k, t in cones[v].items():
            if k == n or t < 0.015 or (k in pinned and n in pinned):
                continue
            edge[n][k] += t
            edge[k][n] += t

    def cost(x, q):
        a, b = q
        return sum(w * (abs(a - points[k][0]) + abs(b - points[k][1])) for k, w in edge[x].items())

    moving = [n for n in names if n not in pinned and edge[n]]
    order = sorted(moving, key=lambda n: -sum(edge[n].values()))
    slots = [points[n] for n in names]
    for it in range(6):
        changes = 0
        for n in order if it % 2 == 0 else reversed(order):
            old = points[n]
            peers = edge[n]
            t = sum(peers.values())
            x = sum(points[k][0] * w for k, w in peers.items()) / t
            z = sum(points[k][1] * w for k, w in peers.items()) / t
            choices = sorted(moving, key=lambda k: abs(points[k][0] - x) + abs(points[k][1] - z))[
                :19
            ]
            best = 0
            other = None
            orig = cost(n, old)
            for m in choices:
                if m == n:
                    continue
                there = points[m]
                gain = orig + cost(m, there) - cost(n, there) - cost(m, old)
                gain -= 2 * peers[m] * (abs(there[0] - old[0]) + abs(there[1] - old[1]))
                if gain > best + 0.00001:
                    best = gain
                    other = m
            if other:
                points[n], points[other] = points[other], old
                changes += 1
        if not changes:
            break
    cells = {points[name]: name for name in names}
    return [cells[p] for p in slots]


def bank_seed(pack, fallback):
    """Place through-rails near Q/D and center logic on its local register group."""

    def anchors(nodes, edges):
        locations = {}
        for k in nodes:
            if k in pack.left:
                a, b = pack.left[k], pack.fixed[k]
                locations[k] = (b, a, 1) if k[0] % 2 else (a, b, 1)
                continue
            points = [locations[t] for t in edges[k] if t in locations]
            if not points:
                continue
            if len(points) == 1:
                locations[k] = points[0]
                continue
            total = sum(1 / w for x, y, w in points)
            x = sum(x / w for x, y, w in points) / total
            z = sum(y / w for x, y, w in points) / total
            locations[k] = (x, z, min(16, sum(w for x, y, w in points)))
        return locations

    source = anchors(pack.keys, pack.sources)
    target = anchors(reversed(pack.keys), pack.sinks)
    coords = fallback.copy()
    for k in pack.keys:
        if k in pack.fixed:
            continue
        axis = 1 - k[0] % 2
        a = source.get(k)
        b = target.get(k)
        if a and b:
            fraction = k[0] / pack.plan.depth
            start = (1 - fraction) / a[2]
            end = fraction / b[2]
            coords[k] = (start * a[axis] + end * b[axis]) / (start + end)
        elif a or b:
            coords[k] = (a or b)[axis]
    return coords
