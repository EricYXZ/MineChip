"""Bounded truth-cut covering of an arbitrary combinational logic DAG.

Cuts are taken at internal wires as well as primary inputs. Signed edges have
their exact Boolean meaning and a shared producer is materialized only once.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from itertools import permutations


@dataclass(frozen=True)
class Match:
    kind: str
    pins: tuple[int, ...]
    outputs: tuple[int, ...]


@cache
def _library(width):
    """Unique pins and masks for the actual dust-free native geometries."""
    lib = {}
    aug = {}
    mask = (1 << (1 << width)) - 1
    bits = [sum(((i >> j) & 1) << i for i in range(1 << width)) for j in range(width)]
    for order in permutations(range(width)):
        a, b, *rest = (bits[i] for i in order)
        if not rest:
            rows = dict(
                GT1=a & ~b,
                XOR2=a ^ b,
                XNOR2=mask ^ a ^ b,
                OR2=a | b,
                NOR2=mask ^ (a | b),
                AND2=a & b,
                NAND2=mask ^ (a & b),
                IMP2=(mask ^ a) | b,
            )
            aug[(a ^ b, a & b)] = ("HA", order)
        else:
            (c,) = rest
            rows = dict(
                MUX2=(a & ~c) | (b & c), AOI21=mask ^ ((a & b) | c), OAI21=mask ^ ((a | b) & c)
            )
            aug[(a ^ b ^ c, (a & b) | ((a ^ b) & c))] = ("FA", order)
        for kind, table in rows.items():
            lib.setdefault(table, (kind, order))
    return lib, aug


def _cuts(g):
    cuts = {}
    for node, (op, args) in g.nodes.items():
        if op in ("TRUE", "IN"):
            cuts[node] = [(node,)]
            continue
        group = {()}
        for pin in args:
            group = {
                tuple(sorted(combined))
                for left in group
                for right in cuts[abs(pin)]
                if len(combined := set(left).union(right)) <= 3
            }
            if len(group) > 24:
                group = set(sorted(group, key=lambda x: (len(x), -sum(x), x))[:24])
        cuts[node] = [(node,), *sorted(group, key=lambda x: (-len(x), -sum(x), x))]
    return cuts


def _table(graph, pin, cut):
    mask = (1 << (1 << len(cut))) - 1
    memo = {
        wire: sum(((i >> j) & 1) << i for i in range(1 << len(cut))) for j, wire in enumerate(cut)
    }

    def bit(index):
        k = abs(index)
        if k not in memo:
            op, args = graph.nodes[k]
            v = 0
            for arg in args:
                value = bit(arg)
                v = v ^ value if op == "XOR" else v | value
            memo[k] = v
        return memo[k] if index > 0 else mask ^ memo[k]

    return bit(pin)


def cover(graph):
    """Find native implementations, including joint sum/carry outputs."""
    if graph.clock or graph.state_bits or not graph.outputs:
        return []
    primary = set(graph.inputs.values())
    roots = set(graph.outputs.values())
    if 1 in map(abs, roots):
        return []
    cuts = _cuts(graph)
    shared = defaultdict(dict)
    direct = defaultdict(list)
    for n, (_, args) in graph.nodes.items():
        if n in primary or n == 1:
            if -n in roots and n in primary:
                direct[-n].append(Match("INV", (n,), (-n,)))
            continue
        for cut in cuts[n][1:]:
            if len(cut) not in (2, 3) or 1 in cut:
                continue
            table = _table(graph, n, cut)
            for key, value in ((n, table), (-n, ((1 << (1 << len(cut))) - 1) ^ table)):
                shared[cut][value] = key
                hit = _library(len(cut))[0].get(value)
                if hit:
                    kind, order = hit
                    direct[key].append(Match(kind, tuple(cut[i] for i in order), (key,)))
    paired = defaultdict(list)
    for cut, functions in shared.items():
        for (s, c), (kind, order) in _library(len(cut))[1].items():
            if s in functions and c in functions:
                both = (functions[s], functions[c])
                if both[0] in roots and (both[1] in roots or both[1] > 0):
                    match = Match(kind, tuple(cut[i] for i in order), both)
                    for key in both:
                        paired[key].append(match)
    live = set(primary)
    result = []
    visiting = set()

    def use(pin):
        if pin in live:
            return
        if pin in visiting:
            raise ValueError("cyclic compound cover")
        visiting.add(pin)
        available = [c for c in paired[pin] if live.isdisjoint(c.outputs)] + direct[pin]
        if not available and pin < 0:
            available = [Match("INV", (-pin,), (pin,))]
        if not available:
            raise ValueError("uncovered compound cut")
        # Reusing an already restored signal beats rebuilding that cone
        # inside a nominally larger cut at a reconvergent fanout.
        chosen = min(available, key=lambda c: (-len(c.outputs), sum(k not in live for k in c.pins)))
        for child in chosen.pins:
            use(child)
        visiting.remove(pin)
        if pin in live:
            return
        result.append(chosen)
        for output in chosen.outputs:
            live.add(output)

    for pin in graph.outputs.values():
        use(pin)
    return result
