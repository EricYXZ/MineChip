"""Anonymous gate rewriting for an isolated 3-D mesh experiment.

All sources are free Boolean variables, including read contacts, architectural
Q and any fixed-level contacts in an archived mesh. No reachability assumptions
are used. A candidate may use a real, earlier materialized divisor or an exact
common subproduct. Terminal identities and each fixed receiver remain distinct.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from functools import lru_cache
from heapq import heappop, heappush
from itertools import combinations

from rededa.synth.fabric import Gate


def require(test, why):
    if not test:
        raise ValueError("mesh cut: " + why)


@dataclass(frozen=True)
class Network:
    free: tuple[int, ...]
    gates: dict[int, Gate]
    ports: tuple[int, ...]
    rank: dict[int, int]
    # (launch X, launch Z, collector X, collector Z) in actual block units.
    positions: dict[int, tuple[int, int, int, int]] = field(default_factory=dict)
    heights: tuple[int, ...] = ()
    # One record per actual state bit, with its independent data and optional WE.
    capture: tuple[tuple[int, int, int | None], ...] = ()

    def check(self, fanin=8):
        seen = set(self.free)
        require(len(seen) == len(self.free) and not seen.intersection(self.gates),
                "aliased or driven free source")
        require(all(type(n) is int and n > 0 and type(h) is int and h >= 0
                    for n, h in self.rank.items()), "bad physical rank")
        for n, cell in self.gates.items():
            require(n not in seen and type(cell.inv) is bool and 1 <= len(cell.args) <= fanin
                    and len(cell.args) == len(set(cell.args)) and set(cell.args) <= seen,
                    "misordered, repeated or missing gate contact")
            require(all(self.rank[p] < self.rank[n] for p in cell.args),
                    "nonadvancing gate contact")
            seen.add(n)
        require(seen == self.rank.keys() and set(self.ports) <= seen and self.ports,
                "missing physical port or extra rank")
        if self.positions:
            require(self.positions.keys() == seen and self.heights
                    and len(self.heights) >= 2 * max(self.rank.values()) + 1,
                    "incomplete physical price basis")
            for n, g in self.gates.items():
                x, z, u, v = self.positions[n]
                require(all(not a % 2 for a in (x, z, u, v))
                        and abs(x - u) + abs(z - v) == 2 * int(g.inv)
                        and (x == u if self.rank[n] % 2 else z == v),
                        "wrong electrode polarity or launch orientation")
        pins = set(self.ports)
        require(len({r[0] for r in self.capture}) == len(self.capture),
                "missing independent Q launch")
        for q, d, enable in self.capture:
            require(q in self.free and d in pins and (enable is None or enable in pins),
                    "unbound capture interface")
        return self

    def uses(self):
        consumers = {k: [] for k in self.rank}
        for n, gate in self.gates.items():
            for v in gate.args:
                consumers[v].append(n)
        return consumers

    def payload(self):
        return dict(
            free=self.free, ports=self.ports, capture=self.capture,
            cells=[[n, int(g.inv), *g.args] for n, g in self.gates.items()],
            rank=sorted(self.rank.items()), positions=sorted(self.positions.items()),
            heights=self.heights,
        )

    @classmethod
    def read(cls, data):
        require(all(type(row[1]) is int and row[1] in (0, 1) for row in data["cells"]),
                "invalid stored gate phase")
        result = cls(
            tuple(data["free"]),
            {n: Gate(tuple(args), bool(inv)) for n, inv, *args in data["cells"]},
            tuple(data["ports"]), dict(data["rank"]),
            {n: tuple(v) for n, v in data["positions"]}, tuple(data["heights"]),
            tuple(map(tuple, data["capture"])),
        )
        require(len(result.gates) == len(data["cells"]) and len(result.rank) == len(data["rank"])
                and len(result.positions) == len(data["positions"]), "duplicated physical identity")
        return result.check()


def bound(net):
    """Count the actual mapped gates and a pre-route estimate, not a solved board.

    A source tree pays once for its tallest trunk. Private inputs to a
    multi-source receiver each pay their first rise separately, and may
    share only the remaining negative-phase collection height. The half
    perimeter of each physical ownership group prices horizontal length.
    """
    net.check()
    arrivals = dict.fromkeys(net.free, 0)
    by_rank = Counter()
    users = net.uses()
    arms = defaultdict(list)
    direct = height = 0
    for n, gate in net.gates.items():
        arrivals[n] = 1 + max(arrivals[v] for v in gate.args)
        by_rank[net.rank[n]] += 1
        for v in gate.args:
            private = len(users[v]) == 1 and len(gate.args) > 1
            arms[n if private else v, private].append((v, n))
            height += 2 * (net.rank[n] - net.rank[v]) - 1
    counts = Counter()
    output_depth = [arrivals[p] for p in net.ports]
    for _, d, we in net.capture:
        depth = max(arrivals[d], arrivals[we] if we is not None else 0)
        counts[max(4, (depth + 1) // 2 * 2)] += 1
    result = dict(
        independent_sources=len(net.free), checked_ports=len(net.ports), gates=len(net.gates),
        arcs=sum(len(g.args) for g in net.gates.values()), capture_bits=len(net.capture),
        inverse_gates=sum(g.inv for g in net.gates.values()), peak_rank=max(by_rank.values(), default=0),
        depth=max(output_depth, default=0), endpoint_depth_sum=sum(output_depth),
        earliest_even_captures=sorted(counts.items()),
        earliest_capture_rank_sum=sum(n * count for n, count in counts.items()),
        single_arc_rises=height,
    )
    if net.positions:
        grouped, projected, priced = 0, 0, 0
        levels = net.heights
        for (_, reverse), links in arms.items():
            pins = set()
            longest = first = 0
            for a, b in links:
                x, z = net.positions[a][:2]
                u, v = net.positions[b][2:]
                pins.update(((x, z), (u, v)))
                start, stop = net.rank[a] * 2, net.rank[b] * 2 - 1
                gap = (levels[stop] - levels[start]) // 2
                if reverse:
                    launch = (levels[start + 1] - levels[start]) // 2
                    first += launch
                    gap -= launch
                longest = max(longest, gap)
                direct += (abs(x - u) + abs(z - v)) // 2
                priced += (levels[stop] - levels[start]) // 2
            xs, zs = zip(*pins, strict=True)
            grouped += first + longest
            projected += (max(xs) - min(xs) + max(zs) - min(zs)) // 2
        result.update(
            unshared_vertical_rt=priced, projected_tree_rises=grouped,
            unshared_horizontal_rt=direct, projected_tree_xz=projected,
        )
        if net.capture:
            result.update(capture_pressure(net))
    return result


def capture_pressure(net):
    """Compute an optimistic data-dependency bound and the *unchanged* real feedback span.

    Elevated external launch ranks and shared capture rows are retained.
    The lower bound does not move a clock branch or claim a legal new skew.
    """
    earliest = {q: net.rank[q] for q in net.free}
    for n, g in net.gates.items():
        earliest[n] = 1 + max(earliest[v] for v in g.args)
    groups = defaultdict(list)
    for q, d, enable in net.capture:
        groups[(enable is not None, enable if enable is not None else d)].append((q, d))
    existing = possible = rank_sum = 0
    for (gated, owner), pins in groups.items():
        ready = max(max(earliest[d], net.rank[q] + 2) for q, d in pins)
        if gated:
            ready = max(ready, earliest[owner])
        ready = max(4, ready + ready % 2)
        for q, d in pins:
            actual = net.rank[d]
            require(ready <= actual and (not gated or net.rank[owner] == actual),
                    "captured dependency exceeds physical rank")
            origin = net.heights[2 * net.rank[q]]
            existing += net.heights[2 * actual] - origin
            possible += net.heights[2 * ready] - origin
            rank_sum += ready
    return dict(
        capture_groups=len(groups), shared_enables=sum(key[0] for key in groups),
        fixed_feedback_y=existing, optimistic_feedback_y=possible,
        constrained_capture_rank_sum=rank_sum,
    )


@lru_cache(maxsize=16)
def _literal_tables(count):
    full = (1 << (1 << count)) - 1
    columns = tuple(sum(1 << v for v in range(1 << count) if v >> i & 1)
                    for i in range(count))
    return full, columns


def _truth(gates, n, leaves):
    """Evaluate a complete cut. A frontier wire is unconstrained in both phases."""
    full, columns = _literal_tables(len(leaves))
    values = dict(zip(leaves, columns, strict=True))

    def value(v):
        if v not in values:
            gate = gates[v]
            out = full
            for source in gate.args:
                out &= value(source)
            values[v] = full ^ out if gate.inv else out
        return values[v]

    return value(n)


def _cuts(net, n, width, cap):
    """Bounded alternate frontiers, including cuts through shared rather than private arms."""
    heap = []
    seen = set()

    def offer(nodes, depth):
        if len(nodes) <= width:
            cut = tuple(sorted(nodes))
            if cut not in seen:
                seen.add(cut)
                heappush(heap, (len(cut) + depth, depth, cut))

    offer(set(net.gates[n].args), 0)
    while heap and cap:
        _, depth, cut = heappop(heap)
        yield cut, _truth(net.gates, n, cut)
        cap -= 1
        if depth >= 5:
            continue
        for v in cut:
            if v in net.gates:
                offer((set(cut) - {v}) | set(net.gates[v].args), depth + 1)


@lru_cache(maxsize=65536)
def _lift(table, indices, width):
    """Embed a divisor table into the receiver's independent leaf universe."""
    result = 0
    for assignment in range(1 << width):
        value = sum(((assignment >> j) & 1) << i for i, j in enumerate(indices))
        result |= ((table >> value) & 1) << assignment
    return result


def _covers(goal, full, literal, *, limit, states=96):
    """Bound the search, never the truth table. A product must cover every zero."""
    exact = literal.get(goal)
    if exact:
        yield (exact,)
    if limit < 2 or goal == full:
        return
    need = full ^ goal
    masks = [(full ^ f, v) for f, v in literal.items()
             if f not in (full, goal) and f & goal == goal]
    if len(masks) < 2:
        return
    memo = {0: ()}
    for zeros, v in sorted(masks, key=lambda item: (-item[0].bit_count(), item[1])):
        for known, pins in list(memo.items()):
            union = known | zeros
            if union == known or len(pins) >= limit:
                continue
            attempt = (*pins, v)
            if union == need:
                yield attempt
            elif len(attempt) < limit and (union not in memo or len(attempt) < len(memo[union])):
                memo[union] = attempt
        if len(memo) > states:
            priority = sorted(memo, key=lambda x: (len(memo[x]), -x.bit_count(), x))
            memo = {m: memo[m] for m in priority[:states]}


def _price(net, consumer, pin):
    """Physical input cost. The unplaced mapper falls back to logical distance."""
    span = net.rank[consumer] - net.rank[pin]
    if not net.positions:
        return span
    x, z = net.positions[pin][:2]
    u, v = net.positions[consumer][2:]
    vertical = (net.heights[2 * net.rank[consumer] - 1] - net.heights[2 * net.rank[pin]]) // 2
    return vertical + (abs(x - u) + abs(z - v)) // 2


def _available(net, n, cut, catalog):
    _, columns = _literal_tables(len(cut))
    values = dict(zip(columns, cut, strict=True))
    for count in range(1, len(cut) + 1):
        for indices in combinations(range(len(cut)), count):
            scope = tuple(cut[i] for i in indices)
            records = catalog.get(scope)
            if not records:
                continue
            for value, q in records:
                if net.rank[q] >= net.rank[n]:
                    continue
                table = value if count == len(cut) else _lift(value, indices, len(cut))
                other = values.get(table)
                if other is None or (_price(net, n, q), q) < (_price(net, n, other), other):
                    values[table] = q
    return values


def _trim(net, gates, positions=None, ranks=None):
    live = set(net.ports)
    for n, g in reversed(gates.items()):
        if n in live:
            live.update(g.args)
    retained = {n: g for n, g in gates.items() if n in live}
    live.update(net.free)
    ranks = net.rank if ranks is None else ranks
    positions = net.positions if positions is None else positions
    return replace(
        net, gates=retained, rank={n: ranks[n] for n in live},
        positions={n: positions[n] for n in live} if positions else {},
    ).check()


def rewrite(net, *, width=6, cap=14, fanin=8, polarity=True, strict_depth=True):
    """Resubstitute complete truth cuts; retain one physical identity per hard landing."""
    require(2 <= width <= 8 and 1 <= cap <= 64 and 2 <= fanin <= 8, "invalid cut budget")
    net.check(fanin)
    gate_map, catalog, alias = {}, defaultdict(list), {}
    positions = net.positions.copy()
    protected = set(net.ports)
    old_depth = dict.fromkeys(net.free, 0)
    new_depth = old_depth.copy()
    stats, changes = Counter(), []
    uses = net.uses()
    for n, g in net.gates.items():
        old_depth[n] = 1 + max(old_depth[p] for p in g.args)
        cuts = list(_cuts(net, n, width, cap))
        stats["cuts"] += len(cuts)
        options = {}
        default = tuple(dict.fromkeys(alias.get(v, v) for v in g.args))

        def consider(args, inv, witness):
            if not polarity and inv != g.inv:
                return
            if net.positions and n in protected and inv != g.inv:
                return
            if net.positions and inv and not g.inv:
                # The extra side-torch pocket would need a new legalizer pass.
                return
            pins = tuple(dict.fromkeys(alias.get(v, v) for v in args))
            if len(pins) == len(default) and set(pins) == set(default):
                pins = default
            if any(v in protected and v in net.gates and v not in g.args for v in pins):
                return
            if not pins or len(pins) > fanin:
                return
            arrival = 1 + max(new_depth[p] for p in pins)
            bypass = len(pins) == 1 and not inv and n not in protected
            arrival -= int(bypass)
            if strict_depth and arrival > old_depth[n]:
                return
            extra = sum(_price(net, n, p) for p in pins)
            if bypass:
                v, = pins
                extra = sum(max(0, _price(net, k, v) - _price(net, k, n)) for k in uses[n])
            # Removing a private predecessor also removes its own input plane.
            private = [
                p for p in g.args
                if p not in pins and p in net.gates and p not in protected and len(uses[p]) == 1
            ]
            saved = sum(len(net.gates[p].args) for p in private)
            if len(pins) > len(g.args) + saved and not bypass:
                return
            extra -= sum(_price(net, p, q) for p in private for q in net.gates[p].args)
            arcs = (0 if bypass else len(pins)) - saved
            nodes = (0 if bypass else 1 + int(inv)) - sum(1 + net.gates[p].inv for p in private)
            score = (12 * arcs + 6 * nodes + extra + 3 * arrival,
                     arcs, arrival, extra, nodes, pins, inv)
            options.setdefault(score, (Gate(pins, inv), bypass, arrival, witness))

        consider(g.args, g.inv, None)
        # Flatten private positive arms even when a local replacement has
        # *more* pins. The discarded collector paid a separate set of arcs.
        expanded = list(g.args)
        for v in g.args:
            if v not in net.gates or v in protected or len(uses[v]) != 1:
                continue
            child = net.gates[v]
            if len(g.args) == 1:
                consider(child.args, g.inv ^ child.inv, ("serial", v))
            if not child.inv and v in expanded:
                expanded = list(dict.fromkeys(
                    q for a in expanded for q in (child.args if a == v else (a,))
                ))
                consider(expanded, g.inv, ("positive", v))
        for cut, table in cuts:
            full, _ = _literal_tables(len(cut))
            values = _available(net, n, cut, catalog)
            for inv in (False, True) if polarity else (g.inv,):
                goal = full ^ table if inv else table
                for pins in _covers(goal, full, values, limit=min(len(g.args), 4)):
                    stats["covers"] += 1
                    consider(pins, inv, (cut, table))
        require(options, "no schedulable form of the original node")
        gate, bypass, arrival, witness = options[min(options)]
        if bypass:
            alias[n] = gate.args[0]
            stats["bypasses"] += 1
        else:
            gate_map[n] = gate
            if net.positions and g.inv and not gate.inv:
                x, z = positions[n][:2]
                positions[n] = x, z, x, z
            new_depth[n] = arrival
        if bypass or gate != g:
            changes.append(dict(node=n, before=[int(g.inv), *g.args], after=[int(gate.inv), *gate.args],
                                bypass=bypass, witness=witness))
        for cut, table in cuts:
            catalog[cut].append((table, n))
    result = _trim(net, gate_map, positions)
    stats["edited"] = len(changes)
    stats["pruned"] = len(net.gates) - len(result.gates) - len(alias)
    return result, dict(counts=dict(stats), steps=changes)
