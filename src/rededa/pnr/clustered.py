"""Assign physical capture decks and place computations in their mobility windows.

The physical graph contains real gates and their fixed terminal landings.
One source tree can span multiple compute decks and clock shelves without
allocating an artificial driver at every intervening elevation.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy
from itertools import combinations, pairwise
from math import ceil, sqrt
import re

from ..synth.fabric import Gate, Plan
from .schedule import spread


def clearances(plan):
    """Reserve one phase splitter and six H-tree planes between physical taps."""
    heights = sorted(set(plan.returns.values()) | {plan.depth})
    if heights[0] < 6 or any(h % 2 for h in heights):
        raise ValueError("incompatible clustered clock heights")
    # With both conductor planes open, a clock split can share a deck
    # with data. Reserve the *actual* clock envelope, including its inlet.
    # An adjacent-rank panel still needs its independent four-block turn.
    overlap = (getattr(plan, "direct_schedule", False)
               and getattr(plan.c, "tiered_mesh", False))
    return {a: max(0 if overlap else 4, 28 - 4 * (b - a)) for a, b in pairwise(heights)}


def dependencies(c):
    """Give every capture an isolated D and every primary port a live driver."""
    used = {u for gate in c.gates.values() for u in gate.args}
    fresh = max([*c.sources, *c.gates], default=0) + 1
    used.update(c.outputs.values())
    for name, v in c.next.items():
        if v in used or v not in c.gates:
            # A physical landing may not double as an unrelated relay.
            c.gates[fresh] = Gate((v,))
            c.next[name] = fresh
            fresh += 1
        used.add(c.next[name])
    if getattr(c, "partition", None):
        # Distributed pins require individual output drivers even when
        # RTL aliases a Q or shares a constant with another port.
        states = set(c.state.values())
        exposed = set()
        for name, v in c.outputs.items():
            if v in exposed or (v not in states and v not in c.gates):
                c.gates[fresh] = Gate((v,))
                c.outputs[name] = fresh
                fresh += 1
            exposed.add(c.outputs[name])
    levels = dict.fromkeys(c.sources, 0)
    uses = defaultdict(list)
    for v, gate in c.gates.items():
        levels[v] = 1 + max(levels[n] for n in gate.args)
        for u in gate.args:
            uses[u].append(v)
    return levels, uses


def _heights(c, earliest):
    groups = defaultdict(list)
    for name in c.state:
        groups[re.sub(r"\[\d+\]$", "", name)].append(name)
    # Only whole words may move. Heights are even because Q and D contacts
    # both live on the X plane. Estimate the additional via and stem cost
    # of placing two H-trees very close together, before making the cut.
    enable = getattr(c, "write_enable", {})
    def arrival(k):
        return max(earliest[c.next[k]], earliest[enable.get(k, c.next[k])])
    depths = {w: max(4, (max(map(arrival, names)) + 1) // 2 * 2) for w, names in groups.items()}
    top = max(depths.values())
    counts = Counter(depths[w] for w in groups for _ in groups[w])

    def cost(cuts):
        waste = sum(n * (next(t for t in cuts if t >= d) - d) for d, n in counts.items())
        return waste + sum(35 + 30 * max(0, 6 - b + a) for a, b in pairwise(cuts))

    choices = [t for t in sorted(counts) if t < top]
    candidates = [
        (*cuts, top)
        for n in range(min(3, len(choices)) + 1)
        for cuts in combinations(choices, n)
        if all(b - a >= 4 for a, b in pairwise((*cuts, top)))
    ]
    cuts = min(candidates, key=cost)
    if getattr(c, "cluster_cover", None) in ("shared", "grouped", "native"):
        # Keep a separate capture group for each occupied four-rank
        # interval. A shared arithmetic cone has fewer relay nodes but
        # many simultaneous D sinks. Coalescing those words onto the
        # deepest plane forces long, overlapping last-stage collectors.
        cuts = tuple(sorted({4 * ((depth + 3) // 4) for depth in counts}))
    heights = {k: next(d for d in cuts if d >= depths[w]) for w in groups for k in groups[w]}
    return heights, groups, cuts


def _partition(c, uses, heights, groups):
    """Backward votes give each shared gate one owner. Merge tightly coupled
    words at one capture height; never raise a short chain just to merge it.
    """
    root = {c.next[k]: w for w, names in groups.items() for k in names}
    root.update({v: root[c.next[k]] for k, v in getattr(c, "write_enable", {}).items()})
    owner = root.copy()
    for n in reversed(c.gates):
        if n not in owner:
            neighbors = Counter(owner[v] for v in uses[n] if v in owner)
            if neighbors:
                owner[n] = neighbors.most_common(1)[0][0]
    arcs = [(u, v) for v in c.gates for u in c.gates[v].args if u in owner and v in owner]
    ordinal = {word: i for i, word in enumerate(groups)}
    weights = Counter(
        tuple(sorted((owner[u], owner[v]), key=ordinal.__getitem__))
        for u, v in arcs if owner[u] != owner[v]
    )
    lead = {w: w for w in groups}
    levels = {w: heights[names[0]] for w, names in groups.items()}
    sizes = Counter(owner.values())
    for (u, v), count in weights.most_common():
        a, b = lead[u], lead[v]
        if a == b or levels[a] != levels[b] or count < 2:
            continue
        if sizes[a] + sizes[b] > max(128, len(c.gates) // 3):
            continue
        if sizes[a] < sizes[b]:
            a, b = b, a
        lead = {n: a if key == b else key for n, key in lead.items()}
        sizes[a] += sizes[b]
    # Attach remaining isolated one-bit controls to a data cluster at the
    # same height. The choice is based on physical connectivity, then load.
    for w in dict.fromkeys(lead.values()):
        if sizes[w] >= 40:
            continue
        others = [r for r in dict.fromkeys(lead.values()) if levels[w] == levels[r] and r != w]
        if others:
            votes = Counter()
            for (a, b), weight in weights.items():
                if lead[a] == w:
                    votes[lead[b]] += weight
                if lead[b] == w:
                    votes[lead[a]] += weight
            chosen = max(others, key=lambda n: (votes[n], sizes[n]))
            lead = {n: chosen if key == w else key for n, key in lead.items()}
            sizes[chosen] += sizes[w]
    nodes = {n: lead[w] for n, w in owner.items()}
    clusters = {k: lead[w] for w, names in groups.items() for k in names}
    inside = sum(nodes[u] == nodes[v] for u, v in arcs)
    report = dict(
        gate_edges=len(arcs), internal_edges=inside, intercluster_edges=len(arcs) - inside,
        groups=[
            dict(name=w, height=levels[w], gates=sum(r == w for r in nodes.values()),
                 words=[n for n, r in lead.items() if r == w],
                 registers=sum(r == w for r in clusters.values()))
            for w in dict.fromkeys(lead.values())
        ],
    )
    return clusters, nodes, report


def compress(plan):
    """Bind real sources directly to their consumers across unused elevations.

    A mesh can change direction between any two conductor planes. A live
    range needs neither an artificial gate nor a lane just to change axis.
    Keep the actual terminals, replicated drivers and Boolean reductions.
    A branch can occur anywhere on a tree of the correct polarity.
    """
    if getattr(plan, "folded_routes", False):
        return plan
    rows = plan.rows
    terminals = {(plan.end(k), n) for k, n in plan.c.next.items()}
    terminals.update((plan.end(k), n) for k, n in getattr(plan.c, "write_enable", {}).items())
    terminals.update((plan.depth, n) for n in plan.c.outputs.values())
    for d, row in enumerate(rows[1:], 1):
        for gate in row.values():
            for pin in gate.args:
                if pin not in rows[d - 1]:
                    raise ValueError("fanout distribution left an undriven input")
    result = copy(plan)
    result.rows = [rows[0].copy()]
    removed = set()
    for d, row in enumerate(rows[1:], 1):
        keep = {}
        for n, gate in row.items():
            if not gate.inv and gate.args == (n,) and (d, n) not in terminals:
                removed.add((d, n))
                continue
            keep[n] = gate
        result.rows.append(keep)
    last, lengths, sinks, covered = {}, Counter(), Counter(), set()
    for d, row in enumerate(result.rows):
        for gate in row.values():
            for pin in gate.args if gate else ():
                if pin not in last or last[pin] >= d:
                    raise ValueError(f"invalid folded input {pin} on plane {d}")
                lengths[d - last[pin]] += 1
                sinks[last[pin], pin] += 1
                covered.update((j, pin) for j in range(last[pin] + 1, d))
        last.update(dict.fromkeys(row, d))
    if covered != removed:
        raise ValueError("a projected trace lost a live vertical crossing")
    result.folded = result.folded_routes = True
    result.folding = dict(removed_turns=len(removed), branch_points=sum(n > 1 for n in sinks.values()),
                          vertical_links=sum(n for k, n in lengths.items() if k > 1),
                          spans={str(k): lengths[k] for k in sorted(lengths)},
                          peak_sites=max(map(len, result.rows)))
    result.distribution = {**getattr(plan, "distribution", {}), **result.folding}
    return result


def landings(plan, padding=0, *, adjacent=False):
    """Place only the Boolean drivers and the actual electrical interfaces.

    A fixed panel has an older adjacent-rank pin contract. Materialize that
    view only on request, before its panel-specific fanout splitting. The
    free mesh owns whole source trees, including simultaneous fanout.
    """
    c = plan.c
    depth = plan.depth + 2 * padding
    returns = {k: d + 2 * padding for k, d in plan.returns.items()}
    times = {n: t + padding if n in c.gates else 0 for n, t in plan.level.items()}
    # A local Q receiver is an electrical input at its own elevation. Use
    # the final (padded) consumer and capture ranks to choose the highest
    # even launch. There is no second Q pin on the base plane.
    permitted = getattr(plan, "movable_states", {}) if not adjacent else {}
    elevated = {}
    for node, name in permitted.items():
        first = min(times[v] for v in plan.uses[node])
        roof = min(first - 1, returns.get(name, depth) - 2)
        if roof >= 2:
            times[node] = elevated[node] = roof - roof % 2
    rows = [dict.fromkeys(n for n in c.sources if n not in elevated)] + [{} for _ in range(depth)]
    ends = {n: returns.get(k, depth) for k, n in c.next.items()}
    ends.update({n: returns.get(k, depth) for k, n in getattr(c, "write_enable", {}).items()})
    ends.update({n: depth for n in c.outputs.values() if n not in c.state.values()})
    if not adjacent and padding and getattr(c, "tiered_mesh", False):
        # A private identity contact is its own D landing. Do not insert
        # another pair of torches merely to cross the final padding rank.
        for n, end in ends.items():
            gate = c.gates.get(n)
            if gate and not gate.inv and len(gate.args) == 1 and not plan.uses[n]:
                times[n] = end
    histogram, loads = Counter(), Counter()
    turns = 0
    for n, d in times.items():
        stop = max((times[v] - 1 for v in plan.uses[n]), default=d)
        if d:
            rows[d][n] = None if n in elevated else c.gates[n]
        if n in ends:
            if ends[n] < d or (ends[n] < depth and stop > ends[n]):
                raise ValueError(f"missed terminal deadline for {n}")
            stop = max(stop, ends[n])
            if ends[n] != d:
                rows[ends[n]][n] = Gate((n,))
        turns += max(0, stop - d) - int(n in ends and ends[n] != d)
        if adjacent:
            for level in range(d + 1, stop + 1):
                rows[level][n] = Gate((n,))
    result = Plan(c, rows, times, plan.uses, banked=True, compact=True, returns=returns,
                  input_pad=plan.input_pad + padding)
    if adjacent:
        return result
    result.movable_states = permitted
    result.state_layers = elevated
    for d, row in enumerate(rows[1:], 1):
        for gate in row.values():
            if gate is None:
                continue
            for pin in gate.args:
                span = d - times[pin]
                if span < 1:
                    raise ValueError("physical input must originate below its collector")
                histogram[span] += 1
                loads[pin] += 1
    result.folded = result.folded_routes = result.direct_schedule = True
    result.folding = dict(removed_turns=turns, branch_points=sum(n > 1 for n in loads.values()),
                          vertical_links=sum(n for k, n in histogram.items() if k > 1),
                          spans={str(k): histogram[k] for k in sorted(histogram)},
                          peak_sites=max(map(len, rows)))
    if elevated:
        result.folding.update(elevated_launches=len(elevated),
                              omitted_return_ranks=sum(elevated.values()))
    peak = max(loads.values(), default=0)
    result.distribution = dict(copies=0, initial_peak=peak, final_peak=peak,
                               topology="branched", **result.folding)
    return result


def _launch_windows(c, uses, limits, heights, depth):
    """Latest legal local Q launches, respecting every terminal deadline.

    Only compute-local state can move vertically. A switch, a memory
    write, a program address, or an external read still owns its real
    interface on the first plane. Each elevated launch is a clocked Q,
    never a replacement value inferred from surrounding combinational logic.
    """
    frozen = set(c.ingress.inputs) | set(getattr(c.partition.main, "fixed_registers", ()))
    frozen.update((getattr(c, "program", None) or {}).get("address", ()))
    output = set(c.outputs.values())
    latest = {}
    for n in reversed(c.gates):
        latest[n] = min(limits.get(n, depth),
                        min((latest[v] - 1 for v in uses[n]), default=depth))
    movable = {}
    for name, node in c.state.items():
        if name in frozen or node in output or not uses[node]:
            continue
        last = min(heights[name] - 2, min(latest[v] for v in uses[node]) - 1)
        if last >= 0:
            movable[node] = name, last
    return movable


def _lift(c, earliest, uses, limits, heights, depth, times, fraction):
    """Relax a whole fanout cone when its receiver can end above the base."""
    windows = _launch_windows(c, uses, limits, heights, depth)
    lower = earliest.copy()
    for node, (_, last) in windows.items():
        start = min(times[v] for v in uses[node]) - 1
        level = min(last, round(start + fraction * (last - start)))
        times[node] = lower[node] = max(0, level)
    for n, gate in c.gates.items():
        lower[n] = 1 + max(lower[k] for k in gate.args)
        times[n] = max(times[n], 1 + max(times[k] for k in gate.args))
    return (_balance(c, lower, uses, limits, depth, times),
            {n: name for n, (name, _) in windows.items()})


def _balance(c, earliest, uses, limits, depth, times):
    """Allocate parallel cones independently of their topological depth.

    Charge the last occupied level of each shared trunk only once. Each
    additional load also pays for its private branch. Keeping those two
    terms separate prevents a high-fanout control from forcing every gate
    in its entire cone onto the launch plane.
    """
    tiered = getattr(c, "tiered_mesh", False)
    rates = {}
    mobile_q = set()
    if tiered:
        from .switching import estimate
        rates = estimate(c)
        fixed = set(c.ingress.inputs) | set(getattr(c.partition.main, "fixed_registers", ()))
        fixed.update((getattr(c, "program", None) or {}).get("address", ()))
        exposed = set(c.outputs.values())
        mobile_q = {n for k, n in c.state.items() if k not in fixed and n not in exposed}
    # An active signal pays for every inverter it crosses, including
    # the common portion of a branched tree. Limit the premium so that
    # an idle boot state can never hide the cost of a real connection.
    price = {n: 1 + 4 * min(rates.get(n, 0.), .5) for n in times}
    load = [0] * (depth + 1)
    for n, d in times.items():
        load[d] += 1 + (len(c.gates[n].args) if n in c.gates else 0)
    desired = max(1, sum(load[1:]) / depth)
    fanout = {n: len(uses[n]) + int(n in limits) for n in times}
    # Early plates already carry the synchronous launches and the first
    # branches of every long-lived control. Give the less occupied upper
    # plates a larger share of the mobile arithmetic and decode cones.
    slope = .47 if tiered else .38 if len(set(limits.values())) >= 3 else 0.
    # Extra room near the capture face compensates for the concurrent
    # lower launches. The integral of x**4 on the unit interval is 1/5.
    capacity = [desired * max(.05, 1 + slope * (2 * d - depth - 1) / depth
                                      + (1.3 * ((d / depth) ** 4 - .2) if tiered else 0))
                for d in range(depth + 1)]
    for step in range(5):
        order = reversed(c.gates) if step % 2 == 0 else iter(c.gates)
        for n in order:
            pins = c.gates[n].args
            start = max(times[v] for v in pins) + 1
            end = min(limits.get(n, depth), min((times[v]-1 for v in uses[n]), default=depth))
            old = times[n]
            if start > old or end < old:
                raise ValueError(f"invalid scheduling window {n}")
            if start == end:
                continue
            weight = 1 + len(pins)
            load[old] -= weight
            # A parent with another, later consumer already crosses the
            # candidate plane. It needs only a local tap here. A move also
            # shortens this gate's own outgoing trunk by the same amount.
            other_ends = [(price[u], max([times[v] for v in uses[u] if v != n]
                                         + [limits.get(u, times[u])])) for u in pins]
            # Only the first consumer can lift a local Q. Credit a move
            # only up to the next consumer and only on a legal even rank.
            first = [min((times[v] for v in uses[u] if v != n), default=depth)
                     for u in pins if u in mobile_q]
            approaches = [(times[v], min(6, fanout[v])) for v in pins]
            approaches.extend((times[v], min(6, len(c.gates[v].args))) for v in uses[n])
            if n in limits:
                approaches.append((limits[n] + 1, 2))
            incoming = sum(price[u] for u in pins)
            outgoing = len(uses[n]) + int(n in limits)
            bias = .35 + .3 * (n in limits) if tiered else .02 if slope else 0.

            def cost(t):
                # Distances to fixed neighbors contribute constants to
                # the objective. Only the coefficient of t can change.
                departure = -t * price[n]
                height = t * incoming + outgoing * departure
                trunk = departure + sum(a * max(0, t - stop) for a, stop in other_ends)
                pressure = (load[t] + weight) / capacity[t]
                if tiered:
                    area = slice(max(1, t - 2), t + 3)
                    pressure = .89 * pressure + .11 * (sum(load[area]) + weight) / sum(capacity[area])
                # Give wide collectors and remote fanouts more than one
                # transition plane when their individual deadlines permit.
                crowd = sum(.15 + .15 * max(0, demand - 2)
                            for d, demand in approaches if abs(t - d) == 1)
                release = sum((min(q, t) - 1) // 2 * 2 for q in first)
                return (.5 * trunk + .15 * height + 2 * pressure**2 + crowd - bias * t
                        - .18 * release,
                        abs(t - old), t)

            best = min(range(max(earliest[n], start), end + 1), key=cost)
            times[n] = best
            load[best] += weight
    return times


def compute_mesh(plan, padding):
    """Schedule a standalone register bank on the same branched XYZ fabric.

    The compact bank decides the capture heights. Per-row fanout caps and
    fixed wordline turns are constraints of a planar register array. In a
    mesh they force many independent cones into the same few early planes.
    Keep every D/WE deadline and spread real drivers over their legal ranges.
    """
    c, uses, depth = plan.c, plan.uses, plan.depth
    earliest = dict.fromkeys(c.sources, 0)
    for n, gate in c.gates.items():
        earliest[n] = 1 + max(earliest[u] for u in gate.args)
    limits = {n: plan.end(k) for k, n in c.next.items()}
    limits.update({n: plan.end(k) for k, n in getattr(c, "write_enable", {}).items()})
    limits.update({n: depth for n in c.outputs.values() if n in c.gates})
    times = spread(c, earliest, uses, depth, deadlines=limits, proportional=True)
    logical = copy(plan)
    logical.level = _balance(c, earliest, uses, limits, depth, times)
    return landings(logical, padding)


def schedule(c, *, launch_fraction=None):
    """Generate separate D landings for each cluster, retaining every Q."""
    earliest, uses = dependencies(c)
    heights, words, cuts = _heights(c, earliest)
    # An output-only cone can be deeper than every next-state cone. Keep
    # the final capture group on the same physical top as the output face.
    terminal_depth = max((earliest[n] for n in c.outputs.values()), default=0)
    terminal_depth += terminal_depth % 2
    if terminal_depth > cuts[-1]:
        heights = {k: terminal_depth if h == cuts[-1] else h for k, h in heights.items()}
        cuts = (*cuts[:-1], terminal_depth)
    # Width is set by storage contacts and the number of actual latch sites.
    # Reuse clearance planes for useful logic, and spread wide, independent
    # cones into the free height instead of growing both horizontal axes.
    physical = {}
    demand = Counter(heights.values())
    mean = len(c.state) / len(cuts)
    dispersion = sqrt(sum((demand[d] - mean) ** 2 for d in cuts) / len(cuts))
    # Count the Q source in addition to the mapped logic of each state
    # bit. A crowded capture needs a further pair of access planes.
    density = 1 + len(c.gates) / max(1, len(c.state))
    separation = 2 * max(3, min(5, ceil(sqrt(density))))
    compact = (getattr(c, "partition", None) is not None
               and getattr(c, "register_pitch", 8) == 6
               and getattr(c, "cluster_cover", None) == "native")
    c.tiered_mesh = bool(compact and len(cuts) >= 3 and getattr(c, "word_strips", None))
    for d in cuts:
        # An isolated logic cut has no array pins or clock tree to price.
        # Its adjacent-rank capacity estimate uses the minimum shelf pitch.
        interval = (separation + 2 * int(len(cuts) >= 3 and demand[d] > mean + dispersion)
                    if getattr(c, "partition", None) else 6)
        if c.tiered_mesh:
            # Widen busy landings by one inverter pair, take one back
            # from the short words. The output face has its own pickups.
            interval = max(6, separation + (2 if demand[d] > mean else -2))
            if d == cuts[-1] and c.outputs:
                interval += 2
        physical[d] = max(d, max(physical.values(), default=d - interval) + interval)
    heights = {k: physical[v] for k, v in heights.items()}
    # Restore the lock phase locally on each selected shelf. A complete
    # strip can capture as soon as its latest D and WE pin are available.
    from .gated_word import balance_strips, capture_heights
    heights = capture_heights(c, words, heights, earliest)
    if c.tiered_mesh:
        heights = balance_strips(c, words, heights, uses)
    cuts = tuple(sorted(set(heights.values())))
    depth = cuts[-1]
    clusters, owner, report = _partition(c, uses, heights, words)
    c.clusters, c.gate_groups, c.cluster_report = clusters, owner, report
    returns = {name: h for name, h in heights.items() if h < depth}
    limits = {c.next[name]: h for name, h in heights.items()}
    limits.update({v: heights[k] for k, v in getattr(c, "write_enable", {}).items()})
    states = set(c.state.values())
    limits.update({n: depth for n in c.outputs.values() if n not in states})
    report.update(heights=list(cuts), saved_landing_stages=sum(depth - h for h in heights.values()))
    times = spread(c, earliest, uses, depth, deadlines=limits, proportional=True)
    if getattr(c, "partition", None):
        times = _balance(c, earliest, uses, limits, depth, times)
    movable = {}
    # In the compact mesh a local Q may launch beside its first load.
    # Reserve half the available slack for the downstream collector and
    # let the final pin pass choose an actual even (X) contact. Fixed
    # panels, isolated logic cuts and older eight-wide banks keep base Q.
    if compact:
        if launch_fraction is None:
            launch_fraction = .5
        if isinstance(launch_fraction, bool) or not 0 <= launch_fraction <= 1:
            raise ValueError("launch window fraction outside [0, 1]")
        times, movable = _lift(c, earliest, uses, limits, heights, depth, times, launch_fraction)
    ranks = defaultdict(set)
    for n in c.gates:
        ranks[earliest[n]].add(times[n])
    report.update(physical_planes=depth, split_ranks=sum(len(s) > 1 for s in ranks.values()),
                  max_rank_planes=max(map(len, ranks.values()), default=0))
    from .weave3 import _groups

    c.physical_groups = _groups(c)
    logical = Plan(c, [{} for _ in range(depth + 1)], times, uses, banked=True, compact=True,
                   returns=returns)
    logical.movable_states = movable
    return landings(logical)
