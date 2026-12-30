"""Partition large synchronous cones and allocate independent capture heights.

Group bits in a word, then cluster words by shared logic and clock-compatible
depth. Physical height is chosen at the depth of the deepest private D in
the cluster. The crossing masks are generated separately for each shelf.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations, pairwise
import re

from ..synth.fabric import Gate, Plan
from .schedule import spread


def clearances(plan):
    """Reserve one phase splitter and six H-tree planes between physical taps."""
    heights = sorted(set(plan.returns.values()) | {plan.depth})
    if heights[0] < 6 or any(h % 2 for h in heights):
        raise ValueError("incompatible clustered clock heights")
    return {a: max(4, 28 - 4 * (b - a)) for a, b in pairwise(heights)}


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


def schedule(c):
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
    # Reuse unused clock-clearance pairs for logic. A six-layer separation
    # consumes exactly the same Y range as four layers and a 12-block gap.
    physical = {}
    for d in cuts:
        physical[d] = max(d, max(physical.values(), default=d - 6) + 6)
    heights = {k: physical[v] for k, v in heights.items()}
    cuts = tuple(physical.values())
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
    rows = [dict.fromkeys(c.sources)] + [{} for _ in range(depth)]
    for n, start in times.items():
        stop = max([times[k] - 1 for k in uses[n]] + [limits.get(n, start)])
        if start:
            rows[start][n] = c.gates[n]
        for d in range(start + 1, stop + 1):
            rows[d][n] = Gate((n,))
    from .weave3 import _groups

    c.physical_groups = _groups(c)
    return Plan(c, rows, times, uses, banked=True, compact=True, returns=returns)
