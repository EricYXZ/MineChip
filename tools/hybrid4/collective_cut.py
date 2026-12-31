"""Exact simultaneous one-pitch displacements on a fixed electrical layer.

For an oriented projection x of a set of physical pins, let s_i be 0 or
1 for each gate. The span change of the set after translating selected
gates by one pitch is OR(s_i for pins at max x) minus AND(s_i for pins
at min x). This also holds at zero width and with repeated gate IDs.
The construction below reduces those two terms, motion prices and hard
precedences to one directed cut. All capacities and coordinates are integers.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from tools.weave3_micro.meter import require


@dataclass(frozen=True)
class Move:
    chosen: frozenset
    delta: int
    flow: int
    vertices: int
    arcs: int


def _solve(count, rows):
    """Return a cut and a checked integral flow of the same value.

    Each directed arc has its own residual pair. Use explicit stacks for
    chains of dependencies that are deeper than the interpreter recursion
    limit. Nodes 0,1 are always the source and sink, respectively.
    """
    graph = [[] for _ in range(count)]
    dest, res = [], []
    for a, b, cap in rows:
        seq = len(res)
        graph[a].append(seq)
        graph[b].append(seq + 1)
        dest.extend((b, a))
        res.extend((cap, 0))
    flow = 0
    while True:
        level = [-1] * count
        level[0] = 0
        queue = deque([0])
        while queue:
            a = queue.popleft()
            for e in graph[a]:
                b = dest[e]
                if res[e] and level[b] < 0:
                    level[b] = level[a] + 1
                    queue.append(b)
        if level[1] < 0:
            break
        cursor = [0] * count
        while True:
            at = 0
            path = []
            while at != 1:
                edges = graph[at]
                while cursor[at] < len(edges):
                    e = edges[cursor[at]]
                    if res[e] and level[dest[e]] == level[at] + 1:
                        path.append(e)
                        at = dest[e]
                        break
                    cursor[at] += 1
                else:
                    level[at] = -1
                    if not path:
                        break
                    at = dest[path.pop() ^ 1]
                    cursor[at] += 1
            if at != 1:
                break
            amount = min(res[e] for e in path)
            for e in path:
                res[e] -= amount
                res[e ^ 1] += amount
            flow += amount
    reached = {n for n, d in enumerate(level) if d >= 0}
    require(0 in reached and 1 not in reached, "missing separating cut")
    balance = [0] * count
    cut = 0
    for j, (a, b, cap) in enumerate(rows):
        sent = res[2*j + 1]
        require(0 <= sent <= cap and res[2*j] == cap - sent, "invalid displacement flow")
        balance[a] -= sent
        balance[b] += sent
        if a in reached and b not in reached:
            cut += cap
    require(balance == [-flow, flow] + [0] * (count-2) and cut == flow,
            "movement cut is not optimal")
    return flow, reached


def minimize(prices, groups, requires=(), blocked=(), *, events=()):
    """Choose the lowest cost legal subset, with the empty set as a witness.

    prices maps gate IDs to signed costs of moving that gate. Each group
    contains a nonnegative weight and (ID, current oriented coordinate) pairs.
    Optional (signed price, IDs) events charge a positive price for moving
    any member or credit a negative price only after moving every member.
    The caller may supply any iterable for the tie-contingent closures.
    """
    index = {v: j for j, v in enumerate(prices, 2)}
    count = len(index) + 2
    require(all(type(x) is int for x in prices.values()), "motion weights must be integers")
    arcs = {}
    hard = set()
    constant = 0

    def add(a, b, cost):
        if cost:
            arcs[a, b] = arcs.get((a, b), 0) + cost

    def unary(a, cost):
        nonlocal constant
        if cost > 0:
            add(a, 1, cost)
        elif cost < 0:
            constant += cost
            add(0, a, -cost)

    def event(amount, keys):
        nonlocal count
        ids = sorted({index[k] for k in keys})
        require(bool(ids) and type(amount) is int, "invalid movement event")
        if amount == 0:
            return
        if len(ids) == 1:
            unary(ids[0], amount)
        else:
            aux = count
            count += 1
            unary(aux, amount)
            hard.update((v, aux) if amount > 0 else (aux, v) for v in ids)

    for n, price in prices.items():
        unary(index[n], price)
    for a, b in requires:
        if a != b:
            hard.add((index[a], index[b]))
    for n in blocked:
        hard.add((index[n], 1))
    for cost, pins in groups:
        require(type(cost) is int and cost >= 0 and pins, "empty span or illegal wire weight")
        if len(pins) < 2 or not cost:
            continue
        low = min(p for _, p in pins)
        high = max(p for _, p in pins)
        for value, sign in ((high, 1), (low, -1)):
            event(sign * cost, (k for k, p in pins if p == value))
    for amount, keys in events:
        event(amount, keys)
    limit = 1 + sum(arcs.values())
    rows = [(a, b, w) for (a, b), w in arcs.items()]
    rows.extend((a, b, limit) for a, b in sorted(hard))
    flow, side = _solve(count, rows)
    require(flow + constant <= 0 and all(a not in side or b in side for a, b in hard),
            "violated motion or legal-site constraint")
    chosen = frozenset(v for v, node in index.items() if node in side)
    return Move(chosen, flow + constant, flow, count, len(rows))
