"""Primitive mapping with reconvergent two/three-leaf cuts on the Weave fabric.

A selected cut owns a disjoint set of local collectors. Shared inversion and
fanout stay as independently routed contacts. Selected halves and full adders
have two real endpoints. Cut priority uses the arc count and collector depth.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from .compound import _library


@dataclass(frozen=True, slots=True)
class Primitive:
    op: str
    inputs: tuple[int, ...]
    outputs: tuple[int, ...]
    members: tuple[int, ...]
    depth: int
    arcs: int


def _function(c, n, cut):
    masks = (0xA, 0xC) if len(cut) == 2 else (0xAA, 0xCC, 0xF0)
    values = dict(zip(cut, masks, strict=True))
    full = (1 << (1 << len(cut))) - 1
    data = {}

    def walk(node):
        if node not in values:
            gate = c.gates[node]
            table = full
            for pin in gate.args:
                table &= walk(pin)
            values[node] = full ^ table if gate.inv else table
            data[node] = 1 + max(data.get(pin, 0) for pin in gate.args)
        return values[node]

    return walk(n), data


def truth_cuts(c, roots=None):
    """Yield bounded cuts in topological order, optionally pricing roots only."""
    options = {node: [(node,)] for node in c.sources}
    for n, gate in c.gates.items():
        cuts = {()}
        for node in gate.args:
            cuts = {
                tuple(sorted(q))
                for l in cuts
                for r in options[node]
                if len(q := set(l).union(r)) <= 3
            }
            if len(cuts) > 24:
                cuts = set(sorted(cuts, key=lambda x: (len(x), -sum(x), x))[:24])
        options[n] = [(n,), *sorted(cuts)]
        if roots is not None and n not in roots:
            continue
        for cut in sorted(cuts):
            if len(cut) not in (2, 3) or any(u in c.ties for u in cut):
                continue
            try:
                tt, tree = _function(c, n, cut)
            except RecursionError:
                continue
            if not (1 <= len(tree) <= 18):
                continue
            yield n, cut, tt, tree


def candidates(c):
    """Build exact truth tables using the signed phase of every physical gate."""
    paired = defaultdict(dict)
    for n, cut, tt, tree in truth_cuts(c):
        paired[cut].setdefault(tt, (n, tree))
        single = _library(len(cut))[0].get(tt)
        if single and single[0] in ("MUX2", "XOR2", "XNOR2", "GT1", "AOI21", "OAI21"):
            kind, order = single
            yield Primitive(
                kind,
                tuple(cut[i] for i in order),
                (n,),
                tuple(tree),
                tree[n],
                sum(len(c.gates[v].args) for v in tree),
            )
    for cut, funcs in paired.items():
        for (s, co), (kind, order) in _library(len(cut))[1].items():
            if s in funcs and co in funcs:
                a, b = funcs[s], funcs[co]
                members = {**a[1], **b[1]}
                yield Primitive(
                    kind,
                    tuple(cut[i] for i in order),
                    (a[0], b[0]),
                    tuple(members),
                    max(members.values()),
                    sum(len(c.gates[v].args) for v in members),
                )


def map_cells(c):
    """Select a non-overlapping native cover, keeping explicit fanout boundaries."""
    uses = defaultdict(set)
    for node, gate in c.gates.items():
        for pin in gate.args:
            uses[pin].add(node)
    candidates_here = []
    outputs = set(c.endpoints)
    for primitive in candidates(c):
        members = set(primitive.members)
        # A selector inversion often drives the entire word. Keep these
        # nodes as explicit boundary nets, pricing each private subtree
        # once instead of rejecting the entire mux/adder.
        owned = {
            v
            for v in members
            if v in primitive.outputs or (v not in outputs and not uses[v] - members)
        }
        boundary = {v for n in owned for v in c.gates[n].args if v not in owned}
        if len(owned) < 2 or len(boundary) > 6:
            continue
        private = tuple(v for v in primitive.members if v in owned)
        primitive = Primitive(
            primitive.op,
            primitive.inputs,
            primitive.outputs,
            private,
            primitive.depth,
            sum(len(c.gates[v].args) for v in private),
        )
        # The reserved tracks consist of all cut pins plus one private jog
        # per input inversion. A wide shared carry has priority over an XOR.
        utility = primitive.arcs + primitive.depth - len(primitive.inputs)
        if utility > 0:
            candidates_here.append(
                (
                    (
                        -len(primitive.outputs),
                        -utility,
                        primitive.outputs,
                        primitive.inputs,
                        primitive.op,
                    ),
                    primitive,
                )
            )
    covered = set()
    cells = []
    links = set()
    for _, primitive in sorted(candidates_here, key=lambda p: p[0]):
        if not covered.isdisjoint(primitive.members):
            continue
        covered.update(primitive.members)
        cells.append(primitive)
        for node in primitive.members:
            for p in c.gates[node].args:
                if p in primitive.members:
                    links.add((p, node))
    return cells, links


def stats(cells):
    return dict(
        model="mapped-native-cuts-1",
        kinds=dict(Counter(cell.op for cell in cells)),
        private_arcs=sum(cell.arcs for cell in cells),
        collectors=sum(len(cell.members) for cell in cells),
        depth=max((cell.depth for cell in cells), default=0),
    )


def bind(c, *, write_gating=True, ports=None):
    """Select the physical cut cover before placement, on every logic deck.

    The links are actual arcs of the mapped graph. A shared inversion outside
    the cut remains independently placeable. Rebinding after a logic rewrite
    deliberately discards all stale member IDs and turn preferences.
    """
    if write_gating and c.next:
        from .word_gate import apply

        apply(c, ports=ports)
    c.native_cells, c.native_links = map_cells(c)
    return c
