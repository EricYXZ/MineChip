"""Joint placement and schedule costs for an anonymous two-phase MESH.

Only the occupants of existing complete gate slots move. Each slot includes
the launch, the receiving terminal, the inverter pocket, its direction and
the physical rank. Free inputs and storage interfaces never participate in
an exchange. Prices below are physical projections, not routed wire counts.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache
from heapq import heapify, heappop, heappush

from rededa.verify.cycle_activity import _CALLS

from .mesh_cut import require


def distance(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


@lru_cache(maxsize=8192)
def tree(points):
    """An exact deterministic Manhattan MST, including high-degree stars.

    This is the length of a spanning tree over real contacts. It is neither
    the shortest Steiner tree nor a legal path through the obstacles.
    """
    if len(points) < 2:
        return 0
    pending = {p: distance(points[0], p) for p in points[1:]}
    total = 0
    while pending:
        nearest = min(pending, key=lambda p: (pending[p], p))
        total += pending.pop(nearest)
        for q, w in pending.items():
            cost = distance(nearest, q)
            if cost < w:
                pending[q] = cost
    return total


@dataclass(frozen=True)
class Objective:
    # Length estimates in placed device units. Activity is a weighted
    # neighbour-call index over the archived, trace-independent charges.
    horizontal: int = 0
    vertical: int = 0
    activity: int = 0
    direct_rt: int = 0
    shallow_rt: int = 0
    medium: int = 0

    @property
    def blocks(self):
        return 3 * self.horizontal + 2 * self.vertical

    @property
    def score(self):
        return 64 * self.blocks + self.activity + 10 * self.direct_rt + 16 * self.shallow_rt

    def __add__(self, other):
        return Objective(self.horizontal + other.horizontal, self.vertical + other.vertical,
                         self.activity + other.activity, self.direct_rt + other.direct_rt,
                         self.shallow_rt + other.shallow_rt, self.medium + other.medium)

    def __neg__(self):
        return Objective(-self.horizontal, -self.vertical, -self.activity, -self.direct_rt,
                         -self.shallow_rt, -self.medium)

    def fields(self):
        return dict(vars(self), blocks=self.blocks, score=self.score)


@dataclass(frozen=True)
class Demand:
    owner: int
    collector: bool
    members: tuple[int, ...]
    charge: int

    def estimate(self, net):
        """Price one physical fanout tree or reverse, negative collector.

        A private source still needs its own first rise. Multiple leaves of
        a launch tree at the same rank terminate at distinct receivers, so
        they cannot share their last upward transition. A deeper trunk must
        also stay separate at that plane.
        """
        root, loads = self.owner, self.members
        rank, xy, h = net.rank, net.positions, net.heights
        direct = shallow = height = 0
        if self.collector:
            end = 2 * rank[root] - 1
            base = xy[root][2:]
            pts = [base]
            common = 0
            for q in loads:
                start = 2 * rank[q]
                height += (h[start + 1] - h[start]) // 2
                common = max(common, (h[end] - h[start + 1]) // 2)
                pts.append(xy[q][:2])
                dx = distance(pts[-1], base) // 2
                direct += dx + (h[end] - h[start]) // 2
                if end == start + 1:
                    shallow += dx
            height += common
        else:
            start = 2 * rank[root]
            base = xy[root][:2]
            pts = [base]
            ends = Counter()
            for q in loads:
                end = 2 * rank[q] - 1
                ends[end] += 1
                pts.append(xy[q][2:])
                dx = distance(pts[-1], base) // 2
                direct += dx + (h[end] - h[start]) // 2
                if end == start + 1:
                    shallow += dx
            highest = max(ends)
            height = (h[highest] - h[start]) // 2
            for end, number in ends.items():
                height += (number - int(end == highest)) * ((h[end] - h[end - 1]) // 2)
        horizontal = tree(tuple(sorted(set(pts)))) // 2
        price = self.charge * (_CALLS["repeater"] * horizontal + _CALLS["torch"] * height)
        medium = not self.collector and 2 <= len(loads) <= 15
        return Objective(horizontal, height, price, direct, shallow,
                         (horizontal + height) if medium else 0)


def forest(net, prices):
    uses = net.uses()
    groups = defaultdict(list)
    for n, gate in net.gates.items():
        for k in gate.args:
            if len(uses[k]) == 1 and len(gate.args) > 1:
                groups[n, True].append(k)
            else:
                groups[k, False].append(n)
    return tuple(Demand(owner, collector, tuple(members),
                        max(prices[k - 1] for k in (members if collector else (owner,)))
                        if prices else 2)
                 for (owner, collector), members in sorted(groups.items()))


def capture_groups(net):
    """One physical launch phase per capture word, including the WE tap."""
    groups = defaultdict(set)
    for q, d, enable in net.capture:
        if enable is not None:
            require(net.rank[d] == net.rank[enable], "misphased shared enable")
            groups[True, enable].update((d, enable))
        else:
            groups[False, d].add(d)
    return tuple(tuple(sorted(ports)) for _, ports in sorted(groups.items()))


def arrival(net, node, read):
    g = net.gates[node]
    stop = 2 * net.rank[node] - 1
    target = net.positions[node][2:]
    return 1 + int(g.inv) + max(
        read(p) + distance(net.positions[p], target) // 2
        + (net.heights[stop] - net.heights[2 * net.rank[p]]) // 2
        for p in g.args
    )


class Timing:
    """Incremental propagation from both moved launches and their direct users."""

    def __init__(self, net, uses):
        self.uses = uses
        self.order = {n: i for i, n in enumerate(net.gates)}
        self.current = dict.fromkeys(net.free, 0)
        for n in net.gates:
            self.current[n] = arrival(net, n, self.current.__getitem__)
        self.groups = capture_groups(net)
        self.by_pin = defaultdict(list)
        for j, group in enumerate(self.groups):
            for port in group:
                self.by_pin[port].append(j)
        self.original = {p: self.current[p] for p in net.ports}
        self.tolerance = [self.width(self.current.__getitem__, j) for j in range(len(self.groups))]

    def width(self, read, j):
        values = [read(n) for n in self.groups[j]]
        return max(values) - min(values)

    def metrics(self):
        skew = [self.width(self.current.__getitem__, j) for j in range(len(self.groups))]
        return dict(ports=len(self.original), capture_groups=len(skew),
                    worst_rt=max(self.current[p] for p in self.original),
                    endpoint_sum=sum(self.current[p] for p in self.original),
                    max_group_spread_rt=max(skew, default=0), group_spread_sum=sum(skew))

    def propose(self, net, affected):
        pending = set(affected)
        for n in affected:
            pending.update(self.uses[n])
        queue = [(self.order[n], n) for n in pending]
        heapify(queue)
        patch, groups = {}, set()

        def read(k):
            return patch.get(k, self.current[k])

        while queue:
            _, n = heappop(queue)
            new = arrival(net, n, read)
            if new == self.current[n]:
                continue
            if n in self.original and new > self.original[n]:
                return "LATE_PORT", {}
            patch[n] = new
            groups.update(self.by_pin.get(n, ()))
            for k in self.uses[n]:
                if k not in pending:
                    pending.add(k)
                    heappush(queue, (self.order[k], k))
        if any(self.width(read, j) > self.tolerance[j] for j in groups):
            return "CAPTURE_SPREAD", {}
        return "PASS", patch


def check_permutation(original, trial):
    """Require exact slot multiset equality, down to pocket orientation."""
    original.check()
    trial.check()
    require(original.gates == trial.gates and original.free == trial.free
            and original.ports == trial.ports and original.capture == trial.capture
            and original.heights == trial.heights, "changed logic or fixed boundary")
    for n in (*original.free, *original.ports):
        require((original.rank[n], original.positions[n]) == (trial.rank[n], trial.positions[n]),
                "moved a terminal")

    def slots(net):
        return Counter((net.rank[n], net.positions[n], g.inv) for n, g in net.gates.items())

    require(slots(original) == slots(trial), "unreserved cell or changed inversion pocket")
    require(all((original.rank[n] - trial.rank[n]) % 2 == 0 for n in trial.gates),
            "changed a gate's phase class")
    uses = original.uses()
    old, new = Timing(original, uses), Timing(trial, uses)
    require(all(new.original[n] <= old.original[n] for n in original.ports),
            "late projected terminal")
    require(all(a <= b for a, b in zip(new.tolerance, old.tolerance, strict=True)),
            "wider projected capture skew")
    return new.metrics()


def adjusted(net):
    """Copy only the editable schedule. The shared Boolean DAG stays immutable."""
    return replace(net, positions=net.positions.copy(), rank=net.rank.copy())
