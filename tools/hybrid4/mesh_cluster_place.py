"""Slot exchanges with timing, physical tree and local demand constraints."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import median_low

from .mesh_cluster import Objective, Timing, adjusted, check_permutation, distance, forest
from .mesh_cut import require


@dataclass(frozen=True)
class Config:
    trials: int = 14000
    peers: int = 8
    rank_radius: int = 4
    tile: int = 12
    guard: bool = False

    def __post_init__(self):
        require(1 <= self.trials <= 100000 and 2 <= self.peers <= 32
                and 0 <= self.rank_radius <= 12 and self.rank_radius % 2 == 0
                and 4 <= self.tile <= 32 and type(self.guard) is bool, "unbounded placement budget")


class Density:
    """Project through traffic on fixed X/Z tiles and true signal planes.

    A traversal deposits a vertical sample at each plane. Horizontal travel
    is charged on the adjacent launch and collection planes. Splitting a
    long fanout tree into many endpoints should not multiply its whole trunk.
    The vote near the driver is therefore divided among its receivers.
    """

    def __init__(self, archive, tile, uses):
        self.tile = tile
        self.uses = uses
        self.grid = archive.grid
        self.hard = Counter()
        for row in archive.obstacles:
            x, h, z, k = map(int, row.split())
            self.hard[x // tile, h, z // tile] += (4, 2, 1)[k]
        self.load = self.histogram(archive.net)
        self.total = sum(self.penalty(key, n) for key, n in self.load.items())
        self.peak = max((self.usage(k, n) for k, n in self.load.items()), default=0)

    def usage(self, key, n):
        x, _, z = key
        width = min(self.tile, self.grid[0] - self.tile * x)
        depth = min(self.tile, self.grid[1] - self.tile * z)
        capacity = max(8, (4 * width * depth - self.hard[key]) // 4)
        return (n * 32 + capacity - 1) // capacity

    def penalty(self, key, n):
        return max(0, self.usage(key, n) - 64) ** 2

    def histogram(self, net, arcs=None):
        cells = Counter()
        tile = self.tile
        if arcs is None:
            arcs = ((a, b) for b, gate in net.gates.items() for a in gate.args)
        for a, b in arcs:
            x, z = net.positions[a][:2]
            u, v = net.positions[b][2:]
            first, last = 2 * net.rank[a], 2 * net.rank[b] - 1
            steps = last - first
            require(steps > 0, "backward density sample")
            split = len(self.uses[a])
            private = split == 1 and len(net.gates[b].args) > 1
            for h in range(first, last + 1):
                i = h - first
                j = steps - i
                col = (x * j + u * i) // (steps * tile)
                row = (z * j + v * i) // (steps * tile)
                if private:
                    fan = 1 + (len(net.gates[b].args) - 1) * i // steps
                else:
                    fan = 1 + (split - 1) * j // steps
                cells[col, h, row] += max(1, 8 // fan)
            # Terminal congestion matters most to short arcs. Sample long
            # horizontal runs along their real interpolation path as well.
            length = distance((x, z), (u, v))
            samples = max(1, (length + tile - 1) // tile)
            for i in range(samples):
                p, q = 2 * i + 1, 2 * samples
                col = (x * (q - p) + u * p) // (q * tile)
                row = (z * (q - p) + v * p) // (q * tile)
                plane = first if 2 * p <= q else last
                cells[col, plane, row] += (length * 2 + samples - 1) // samples
        return cells

    def change(self, old, new):
        delta = Counter(new)
        delta.subtract(old)
        change = 0
        for key, value in delta.items():
            if not value:
                continue
            n = self.load[key]
            require(n + value >= 0, "unbalanced congestion accounting")
            if self.usage(key, n + value) > self.peak:
                return None
            change += self.penalty(key, n + value) - self.penalty(key, n)
        return change, delta


def _lineage(net, uses):
    """Propagate capture membership through the middle fanout cones only."""
    lineage = defaultdict(set)
    anchors = {}
    for q, d, enable in net.capture:
        key = (enable is not None, d if enable is None else enable)
        lineage[d].add(key)
        if enable is not None:
            lineage[enable].add(key)
        anchors.setdefault(key, []).extend((net.positions[q][:2], net.positions[d][2:]))
    centers = {k: tuple(median_low(p[i] for p in pts) for i in (0, 1))
               for k, pts in anchors.items()}
    mixed = set()
    for n in reversed(net.gates):
        if n in mixed or len(lineage[n]) > 3 or len(uses[n]) > 15:
            mixed.update(net.gates[n].args)
            continue
        for p in net.gates[n].args:
            if p in net.gates:
                lineage[p].update(lineage[n])
    return {n: tuple(centers[k] for k in sorted(row))
            for n, row in lineage.items() if n not in mixed and 0 < len(row) <= 3}


def _pins(net, uses, n):
    return {(q, n) for q in net.gates[n].args} | {(n, q) for q in uses[n]}


def _lengths(net, arms):
    """Evaluate every affected directed arc before aggregating shared material."""
    costs = {}
    for p, q in arms:
        a, b = net.rank[p], net.rank[q]
        dx = distance(net.positions[p], net.positions[q][2:]) // 2
        vertical = (net.heights[2 * b - 1] - net.heights[2 * a]) // 2
        costs[p, q] = (b - a, dx, dx + vertical)
    return costs


def _shorter(before, after):
    """Protect a one-rank arm in both real X/Z pitches and physical shelf delay."""
    for arc, (span, dx, rt) in before.items():
        new, x, t = after[arc]
        if ((span == 1 and new != 1)
                or (min(span, new) == 1 and (x > dx or t > rt))):
            return False
    return True


def guard_evidence(base, trial):
    """Recount the original shallow arms from the frozen and final geometry."""
    arms = [(p, q) for q, gate in base.gates.items() for p in gate.args]
    old = _lengths(base, arms)
    new = _lengths(trial, arms)

    def counts(prices):
        return dict(short=sum(s == 1 for s, _, _ in prices.values()),
                    short_xz=sum(d for s, d, _ in prices.values() if s == 1),
                    direct_xz=sum(d for _, d, _ in prices.values()),
                    direct_rt=sum(t for _, _, t in prices.values()))

    a, b = counts(old), counts(new)
    # Newly short arms are guarded starting with their first accepted
    # one-rank placement. The frozen cohort must survive all earlier moves.
    require(_shorter({p: row for p, row in old.items() if row[0] == 1}, new)
            and all(b[k] <= a[k] for k in ("direct_xz", "direct_rt", "short_xz")),
            "a protected short arm or aggregate direct length regressed")
    return dict(before=a, after=b, protected=a["short"], regressed=0)


def _dist(net, n, p):
    return distance(net.positions[n], p)


def candidates(net, uses, mobile, costs, links, config):
    """Intersperse exchanges within one rank with same-phase sibling ranks."""
    groups = defaultdict(list)
    for n in sorted(mobile):
        groups[net.rank[n], net.gates[n].inv].append(n)
    lineage = _lineage(net, uses)

    def key(n):
        # Use a complete shared tree once when prioritizing its physical root.
        mid = sum(costs[k].medium for k in links[n])
        return -mid, -sum(costs[k].blocks for k in links[n]), n

    selected = set()
    for n in sorted(mobile, key=key):
        gate = net.gates[n]
        ns = [net.positions[q][:2] for q in gate.args]
        ns.extend(net.positions[q][2:] for q in uses[n])
        ns.extend(lineage.get(n, ()))
        # A common driver attracts nearby children that need separate
        # physical collector inputs, without merging their Boolean identities.
        for parent in gate.args:
            if 2 <= len(uses[parent]) <= 15:
                peers = [net.positions[q][2:] for q in uses[parent] if q != n]
                ns.append(tuple(median_low(p[i] for p in peers) for i in (0, 1)))
        focus = tuple(median_low(p[i] for p in ns) for i in (0, 1))
        rank = net.rank[n]
        available = []
        lower = max(net.rank[p] for p in gate.args)
        higher = min(net.rank[p] for p in uses[n])
        for layer in range(rank - config.rank_radius, rank + config.rank_radius + 1, 2):
            if not lower < layer < higher:
                continue
            for other in groups[layer, gate.inv]:
                if n == other:
                    continue
                if layer != rank and (
                        any(net.rank[q] >= rank for q in net.gates[other].args)
                        or any(net.rank[q] <= rank for q in uses[other])):
                    continue
                distance_to_target = _dist(net, other, focus)
                available.append((distance_to_target + abs(layer - rank), other, layer))
        # Preserve representatives from each legal capture phase before
        # filling the remaining budget with nearest projected slots.
        best = {}
        for score, other, layer in sorted(available):
            best.setdefault(layer, (score, other, layer))
        order = sorted(best.values()) + sorted(available)
        taken = 0
        for _, other, _ in order:
            pair = min(n, other), max(n, other)
            if pair in selected:
                continue
            selected.add(pair)
            yield pair
            taken += 1
            if taken >= config.peers or len(selected) >= config.trials:
                break
        if len(selected) >= config.trials:
            return


def swap(net, a, b):
    for table in (net.rank, net.positions):
        table[a], table[b] = table[b], table[a]


def companion(net, uses, mobile, a, b, radius):
    """Exchange corresponding children or private parents as one operation.

    Moving a pair of adjacent stages singly can leave the same long crossing
    one rank earlier. Pair only directly related cones, and never join disjoint
    variables or manufacture a new landing to obtain the second exchange.
    """
    pairs = []
    for before in (True, False):
        first = net.gates[a].args if before else uses[a]
        second = net.gates[b].args if before else uses[b]
        if max(len(first), len(second)) > 15:
            continue
        left = sorted((set(first) - set(second) - {a, b}) & mobile)
        right = sorted((set(second) - set(first) - {a, b}) & mobile)
        for p in left:
            for q in right:
                change = abs(net.rank[p] - net.rank[q])
                if (change % 2 or change > radius or net.gates[p].inv != net.gates[q].inv
                        or (before and max(len(uses[p]), len(uses[q])) > 15)):
                    continue
                # Preserve offsets of repeated local gate patterns first.
                delta = sum(abs((net.positions[p][k] - net.positions[a][k])
                                - (net.positions[q][k] - net.positions[b][k]))
                            for k in (0, 1))
                stagger = abs((net.rank[p] - net.rank[a]) - (net.rank[q] - net.rank[b]))
                pairs.append((delta + 4 * stagger, min(p, q), max(p, q)))
    return min(pairs)[1:] if pairs else None


class Placement:
    """Transactional changes to one fixed multiset of physical gate slots."""

    def __init__(self, archive, config=Config()):
        self.archive, self.config = archive, config
        self.net = adjusted(archive.net)
        self.uses = self.net.uses()
        self.mobile = set(self.net.gates) - set(self.net.ports)
        self.trees = forest(self.net, archive.prices)
        self.incident = defaultdict(set)
        for i, group in enumerate(self.trees):
            for n in (group.owner, *group.members):
                self.incident[n].add(i)
        self.costs = {i: group.estimate(self.net) for i, group in enumerate(self.trees)}
        self.total = sum(self.costs.values(), Objective())
        self.timing = Timing(self.net, self.uses)
        self.density = Density(archive, config.tile, self.uses)
        self.base = self.metrics()
        self.journal = []

    def metrics(self):
        peak = max((self.density.usage(k, v) for k, v in self.density.load.items() if v), default=0)
        return dict(**self.total.fields(), **self.timing.metrics(),
                    congestion=self.density.total, peak_occupancy=peak)

    def propose(self, a, b, rest=()):
        net = self.net
        pairs = ((a, b), *rest)
        affected = {v for pair in pairs for v in pair}
        require(len(affected) == 2 * len(pairs) and affected <= self.mobile
                and all(net.gates[p].inv == net.gates[q].inv for p, q in pairs),
                "incompatible or fixed exchange")
        shifts = [abs(net.rank[p] - net.rank[q]) for p, q in pairs]
        if any(v > self.config.rank_radius or v % 2 for v in shifts):
            return "PHASE", 0
        arms = set().union(*(_pins(net, self.uses, p) for p in affected))
        indices = set().union(*(self.incident[p] for p in affected))
        previous_arms = _lengths(net, arms) if self.config.guard else None

        def exchange():
            for p, q in pairs:
                swap(net, p, q)

        exchange()
        commit = False
        try:
            if any(net.rank[p] >= net.rank[q] for p, q in arms):
                return "BACKWARD", 0
            if previous_arms is not None:
                candidate_arms = _lengths(net, arms)
                if not _shorter(previous_arms, candidate_arms):
                    return "SHORT_ARM", 0
                if (sum(d for _, d, _ in candidate_arms.values())
                        > sum(d for _, d, _ in previous_arms.values())):
                    return "DIRECT_XZ", 0
            changes = {i: self.trees[i].estimate(net) for i in indices}
            delta = sum(changes.values(), Objective()) + -sum((self.costs[i] for i in indices),
                                                              Objective())
            if delta.blocks >= 0 or delta.score >= 0 or delta.activity > 0:
                return "TREE", delta.score
            if self.config.guard and (delta.direct_rt > 0 or delta.shallow_rt > 0):
                return "DIRECT_RT", delta.score
            status, timings = self.timing.propose(net, affected)
            if status != "PASS":
                return status, delta.score
            updated = self.density.histogram(net, arms)
            exchange()
            try:
                previous = self.density.histogram(net, arms)
            finally:
                exchange()
            impact = self.density.change(previous, updated)
            if impact is None:
                return "PEAK", delta.score
            congestion, change = impact
            if self.density.total + congestion > self.base["congestion"]:
                return "DENSITY", delta.score
            self.total += delta
            self.costs.update(changes)
            self.timing.current.update(timings)
            self.density.load.update(change)
            self.density.total += congestion
            commit = True
            return "RETIME" if any(shifts) else "EXCHANGE", delta.score
        finally:
            if not commit:
                exchange()

    def run(self):
        # Generate a fixed proposal queue from the original geometry. A
        # previous transaction cannot change an unseen proposal's identity.
        proposals = list(candidates(self.net, self.uses, self.mobile, self.costs,
                                    self.incident, self.config))
        accepted = {"RETIME", "EXCHANGE"}
        bundles = set()
        for a, b in proposals:
            if len(self.journal) >= self.config.trials:
                break
            status, change = self.propose(a, b)
            self.journal.append((((a, b),), status, change))
            if (len(self.journal) >= self.config.trials or status in accepted
                    or status in ("PHASE", "BACKWARD")):
                continue
            second = companion(self.net, self.uses, self.mobile, a, b, self.config.rank_radius)
            if second is not None:
                key = tuple(sorted(((a, b), second)))
                if key not in bundles:
                    bundles.add(key)
                    status, change = self.propose(a, b, (second,))
                    self.journal.append((((a, b), second), status, change))
        verified = check_permutation(self.archive.net, self.net)
        expected = sum((group.estimate(self.net) for group in self.trees), Objective())
        require(self.total == expected and verified == self.timing.metrics(),
                "incremental tree or delay price disagrees with full recomputation")
        exact = self.density.histogram(self.net)
        require(exact == self.density.load
                and self.density.total == sum(self.density.penalty(k, v) for k, v in exact.items()),
                "inconsistent incremental tile density")
        counts = Counter(row[1] for row in self.journal)
        return self.net, dict(before=self.base, after=self.metrics(), counts=dict(sorted(counts.items())),
                              attempts=len(self.journal), accepted=counts["RETIME"] + counts["EXCHANGE"],
                              bundles=sum(len(pairs) > 1 and status in accepted
                                          for pairs, status, _ in self.journal))
