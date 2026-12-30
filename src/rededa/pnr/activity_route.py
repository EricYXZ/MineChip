"""Profile a bounded synchronous workload and shorten active redstone paths.

Costs measure transitions on steady-state collector and distribution rails.
They exclude glitches, clock wiring and actual neighbor callbacks. All output
layouts must be re-extracted, proved and measured in the game separately.
"""

from __future__ import annotations
from collections import defaultdict
from copy import copy
from ..synth.packing import Span


def profile(c, cycles, inputs=None, *, state_changes=None):
    if type(cycles) is not int or not 1 <= cycles <= 65536 or not c.state:
        raise ValueError("activity profiling needs 1..65536 clock edges on a stateful design")
    if inputs is None:
        # Choose a deterministic excitation from Boolean support, not
        # user identifiers. A switch sharing a hold arm is a control.
        from ..synth.stimulus import active_word
        inputs = active_word(c)
    if not isinstance(inputs, str) or len(inputs) != len(c.inputs) or set(inputs) - set("01"):
        raise ValueError("wrong profiling input word")
    presets = getattr(c, "initial_state", {})
    values = {v: presets.get(k, 0) for k, v in c.state.items()}
    values.update((v, int(x)) for v, x in zip(c.inputs.values(), inputs, strict=True))
    values.update((v, int(x)) for x, v in c.ties.items())
    gates = list(c.gates.items())
    enables = getattr(c, "write_enable", {})
    ports = [(v, c.next[n], enables.get(n)) for n, v in c.state.items()]
    previous = {}
    changes = {}
    program = getattr(c, "program", None)
    for cycle in range(cycles + 1):
        if program:
            addr = sum(values[c.state[name]] << i for i, name in enumerate(program["address"]))
            word = program["words"][addr]
            for bit, v in enumerate(c.program_pins.values()):
                values[v] = word >> bit & 1
        for v, g in gates:
            x = 1
            for u in g.args:
                if not values[u]:
                    x = 0
                    break
            values[v] = x ^ int(g.inv)
        if cycle:
            if state_changes is not None:
                for dest, _, _ in ports:
                    if values[dest] != previous[dest]:
                        state_changes[dest].append(cycle - 1)
            for n, v in values.items():
                if previous[n] != v:
                    changes[n] += 1
        else:
            changes = dict.fromkeys(values, 0)
        previous = values.copy()
        for dest, src, enable in ports:
            if enable is None or previous[enable]:
                values[dest] = previous[src]
    return changes


def extra_walls(chip, required, cycles, inputs, peak, budget=None):
    """Replace frequently toggled receivers without stacking extra wall bursts.

    A falling wall changes many blocks at once. Account for every sampled
    register edge, retaining the timing-critical set even if one of its
    edges already exceeds the admission threshold. This is a switching
    proxy on a defined input trace. The game meter measures actual GT peaks.
    """
    from .. import wallgrid

    c = chip.plan.c
    history = defaultdict(list)
    profile(c, cycles, inputs, state_changes=history)
    names = {tuple(r.get("feedback", r["q"])): k for k, r in chip.registers.items()}
    chosen = set(required)
    load = [0] * cycles
    candidates = []
    for event in chip.events:
        if event["kind"] != "column":
            continue
        dest = tuple(event["receiver"])
        name = names[tuple(event["destination"])]
        edges = history[c.state[name]]
        height = event["source"][1] - dest[1]
        if dest in required:
            for i in edges:
                load[i] += 1
        elif len(edges) * 32 >= cycles:
            candidates.append(((height - 2) * len(edges), name, dest, height, edges))

    critical_peak = max(load)
    selected = []
    steps = 0
    for cost, name, dest, height, edges in sorted(candidates, key=lambda q: (-q[0], q[1])):
        if budget is not None and len(chosen) >= budget:
            break
        if any(load[i] >= peak for i in edges):
            continue
        if wallgrid.path(chip.blocks, dest, dest[1] + height) is None:
            continue
        chosen.add(dest)
        steps += cost
        selected.append(name)
        for i in edges:
            load[i] += 1
    return chosen, dict(
        model="registered-edge-concurrency-1",
        edges=cycles,
        allowance=peak,
        critical_peak=critical_peak,
        combined_peak=max(load),
        optional=selected,
        bypassed_observer_stages=steps,
    )


def _bits(a, b):
    return ((1 << (b - a + 1)) - 1) << a


def balance_walls(jobs, cycles, phases):
    """Spread simultaneous wall transitions within proven per-path slack.

    Jobs map a state name to (wall height, extra RT available, active edges).
    Assign the least flexible walls first and break ties by simultaneous
    pressure. A local pass minimizes peak before squared load, then delay.
    This is a prediction of changes to walls only, never a whole-tick meter.
    """
    if type(phases) is not int or not 1 <= phases <= 4 or not 1 <= cycles <= 65536:
        raise ValueError("expected one to four post-slave phases and a bounded clock profile")
    before = [0] * cycles
    load = [[0] * phases for _ in range(cycles)]
    for weight, slack, edges in jobs.values():
        if (
            type(weight) is not int
            or weight < 1
            or type(slack) is not int
            or slack < 0
            or any(type(e) is not int or not 0 <= e < cycles for e in edges)
            or len(set(edges)) != len(edges)
        ):
            raise ValueError("invalid wall toggle profile")
        for edge in edges:
            before[edge] += weight

    def order(name):
        weight, slack, edges = jobs[name]
        return (
            min(slack, phases - 1),
            -max((before[i] for i in edges), default=0),
            -weight * len(edges),
            name,
        )

    assigned = {}
    priority = sorted(jobs, key=order)
    for iteration in range(6):
        moved = False
        for name in reversed(priority) if iteration % 2 else priority:
            weight, slack, edges = jobs[name]
            if not edges:
                continue
            old = assigned.get(name)
            if old is not None:
                for edge in edges:
                    load[edge][old] -= weight

            def cost(phase):
                touched = [load[i][phase] for i in edges]
                return max(touched), sum(touched), phase

            phase = min(range(min(phases, slack + 1)), key=cost)
            for edge in edges:
                load[edge][phase] += weight
            assigned[name] = phase
            moved |= phase != old
        if not moved:
            break
    return dict(
        model="wall-post-slave-1",
        phases=phases,
        edges=cycles,
        before=max(before),
        after=max(map(max, load)),
        shifts_rt={name: s for name, s in sorted(assigned.items()) if s},
    )


def stagger_walls(chip, margins, cycles, inputs, phases):
    """Set the existing final diode, after the slave, for folded walls only."""
    c = chip.plan.c
    history = defaultdict(list)
    profile(c, cycles, inputs, state_changes=history)
    names = {tuple(r.get("feedback", r["q"])): k for k, r in chip.registers.items()}
    jobs = {}
    diodes = {}
    for event in chip.events:
        if event["kind"] != "wall" or not event.get("folded"):
            continue
        base = tuple(event["receiver"])
        name = names[tuple(event["destination"])]
        x, y, z = event["source"]
        diode = x - 1, y - 1, z
        if base not in margins or chip.blocks.get(diode) != "repeater[delay=1,facing=west]":
            raise ValueError("unexpected folded-wall output path")
        jobs[name] = (y - base[1] - 1, margins[base], history[c.state[name]])
        diodes[name] = diode
    result = balance_walls(jobs, cycles, phases)
    for name, shift in result["shifts_rt"].items():
        chip.blocks[diodes[name]] = f"repeater[delay={1 + shift},facing=west]"
    return result


def trim(pack, cycles, inputs=None, rounds=5):
    """Slide rails within free intervals; never change a bank or port site."""
    pack.validate()
    changes = profile(pack.plan.c, cycles, inputs)
    for copy_id, source in getattr(pack.plan, "copies", {}).items():
        changes[copy_id] = changes[source]
    trial = copy(pack)
    lane = trial.coord = pack.coord.copy()
    launch = {k: s.launch for k, s in pack.spans.items()}
    turn = pack.turn
    axes = pack.grid
    rows = defaultdict(int)
    intervals = {}
    count = {}
    weights = {}
    for k in pack.keys:
        d, n = k
        for part, nb in enumerate((pack.sources[k], pack.sinks[k])):
            if d == 0 and not part:
                continue
            pts = [launch[k]] + [lane[v] for v in nb]
            if part and k in pack.left:
                pts.append(pack.left[k])
            a, b = min(pts), max(pts)
            intervals[k, part] = a, b
            rows[d, part, lane[k]] |= _bits(a, b)
            # The input plane ORs complements, the upper plane carries Q.
            # Both have the same steady-state transition count after settling.
            count[k, part] = changes[n]
            weights[k, part] = 1 + changes[n] * 16 // cycles

    def stats():
        return dict(
            rail_steps=sum(b - a for a, b in intervals.values()),
            switched_steps=sum((b - a) * count[k] for k, (a, b) in intervals.items()),
            weighted_steps=sum((b - a) * weights[k] for k, (a, b) in intervals.items()),
        )

    before = stats()
    moves = 0
    keys = list(pack.keys)
    for iteration in range(rounds):
        updated = 0
        for key in reversed(keys) if iteration % 2 else keys:
            if key in pack.fixed:
                continue
            d = key[0]
            old = lane[key]
            lo, hi = 0, axes[int(d % 2 == 0)] - 1
            incoming = []
            for v in pack.neighbors(key):
                part = int(v[0] < d)
                nb = pack.sinks[v] if part else pack.sources[v]
                rem = [launch[v]] + [lane[t] for t in nb if t != key]
                if part and v in pack.left:
                    rem.append(pack.left[v])
                if not part:
                    if turn.get(v) == 1:
                        hi = min(hi, launch[v] - 1)
                    if turn.get(v) == -1:
                        lo = max(lo, launch[v] + 1)
                a, b = intervals[v, part]
                obstacles = rows[v[0], part, lane[v]]
                lo = max(lo, (obstacles & ((1 << a) - 1)).bit_length())
                right = obstacles >> (b + 1)
                if right:
                    hi = min(hi, b + (right & -right).bit_length() - 1)
                incoming.append((v, part, min(rem), max(rem), weights[v, part]))
            if lo >= hi or not incoming:
                continue
            masks = [
                (part, _bits(*intervals[key, part])) for part in (0, 1) if (key, part) in intervals
            ]

            def cost(x):
                return sum(
                    (a - x if x < a else x - b if x > b else 0) * w for _, _, a, b, w in incoming
                )

            best = old
            score = cost(old)
            if not score:
                continue
            # Convex sum of distances to the intervals of the other taps.
            # Once cost stops decreasing past a feasible point, stop searching.
            for delta in (-1, 1):
                for x in range(old + delta, lo - 1 if delta < 0 else hi + 1, delta):
                    value = cost(x)
                    if value > score:
                        break
                    if value == score:
                        continue
                    if any(rows.get((d, part, x), 0) & mask for part, mask in masks):
                        continue
                    best, score = x, value
            if best == old:
                continue
            for part, mask in masks:
                rows[d, part, old] ^= mask
                rows[d, part, best] |= mask
            for v, part, a, b, w in incoming:
                idx = v[0], part, lane[v]
                rows[idx] ^= _bits(*intervals[v, part])
                interval = (min(a, best), max(b, best))
                if rows[idx] & _bits(*interval):
                    raise ValueError("unexpected obstruction during rail move")
                rows[idx] |= _bits(*interval)
                intervals[v, part] = interval
            lane[key] = best
            updated += 1
        moves += updated
        if not updated:
            break
    trial.spans = {}
    for k in keys:
        pts = [launch[k]] + [lane[v] for v in pack.neighbors(k)]
        if k in pack.left:
            pts.append(pack.left[k])
        trial.spans[k] = Span(min(pts), max(pts), launch[k] - turn.get(k, 0), launch[k])
    trial.validate()
    trial.length = sum(s.hi - s.lo + 1 for s in trial.spans.values())
    trial.activity = dict(
        model="settled-rail-transitions-1", edges=cycles, moves=moves, before=before, after=stats()
    )
    return trial
