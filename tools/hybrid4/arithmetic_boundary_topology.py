"""Find modulo add/subtract cuts by signed incidence on an anonymous DAG."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from random import Random

from tools.weave3_micro.meter import require
from . import domain_search_graph as graph, lab_io as io


@dataclass(frozen=True)
class Cut:
    a: tuple
    b: tuple
    select: int
    roots: tuple
    addition: graph.Carry
    subtraction: graph.Carry
    external: tuple
    retained: tuple
    replaced: tuple

    @property
    def width(self):
        return len(self.roots)


def _branches(g):
    """Include factored selections, with their actual signed output polarity."""
    by_inputs = defaultdict(lambda: defaultdict(set))
    for node in g.nodes:
        for root in (node, -node):
            for select, yes, no in g.select(root):
                by_inputs[no, yes][select].add(root)
    return by_inputs


def _fanins(g, starts, allowed):
    reached = set()
    stack = list(map(abs, starts))
    while stack:
        node = stack.pop()
        if node in reached or node not in allowed:
            continue
        reached.add(node)
        stack.extend(abs(v) for v in g.nodes[node][1])
    return reached


def _cut(g, plus, minus, selector, roots):
    selected = set(map(abs, roots))
    if len(selected) != len(roots):
        return None, "shared_selected_bit"
    a, b = minus.a, tuple(-v for v in minus.b)
    data = (*a, *b, selector)
    if _fanins(g, data, g.nodes) & selected:
        return None, "selection_feeds_an_operand_or_control"
    owned = {abs(p) for op in (plus, minus) for seq in (op.propagated, op.carries, op.sum)
             for p in seq}
    for root in roots:
        owned.update(g.select_gates(root))
    require(owned <= g.nodes.keys(), "non-gate material inside arithmetic cut")
    # Keep every external incidence, even when two loads read opposite signs.
    external = tuple(sorted(
        (p, kind, target, slot) for p in owned - selected for kind, target, slot in g.fan(p)
        if kind != "gate" or target not in owned
    ))
    locked = _fanins(g, [*(r[0] for r in external), *data], owned)
    if selected & locked:
        return None, "retained_computation_reenters_selection"
    removed = owned - locked
    if any(any(role != "gate" or dest not in removed for role, dest, _ in g.fan(n))
           for n in removed - selected):
        return None, "unmapped_external_consumer"
    return Cut(a, b, selector, roots, plus, minus, external, tuple(sorted(locked)),
               tuple(sorted(removed))), None


def discover(g, width):
    """The width is the physical interface, never an RTL name or bus order."""
    require(type(width) is int and width >= 4 and not width % 4, "incomplete physical limb")
    runs = graph.carry_runs(g)
    cases = _branches(g)
    reasons = Counter()
    for role in ("add", "subtract"):
        if not any(r.mode == role for r in runs):
            reasons["no_" + role + "_chain"] += 1
    rejected_pairs = []
    cuts = {}
    for i, plus in enumerate(runs):
        if plus.mode != "add" or plus.cin != -1:
            continue
        if len(plus.sum) != width:
            reasons["other_add_width"] += 1
            continue
        for j, minus in enumerate(runs):
            if minus.mode != "subtract" or minus.cin != 1:
                continue
            if len(minus.sum) != width:
                reasons["other_subtract_width"] += 1
                continue
            conflicts = [index for index, (a, b, x, y) in enumerate(
                zip(plus.a, plus.b, minus.a, minus.b, strict=True)) if (a, b) not in ((x, -y), (-y, x))]
            if conflicts:
                reasons["different_operands"] += 1
                rejected_pairs.append(dict(runs=[i, j], operand_conflicts=conflicts))
                continue
            # Addition is commutative. Subtraction fixes the role of both
            # operands. No per-bit exchange is made on the subtraction side.
            incident = [cases[p, m] for p, m in zip(plus.sum, minus.sum, strict=True)]
            common = set.intersection(*(set(row) for row in incident))
            if not common:
                reasons["no_common_mutually_exclusive_selector"] += 1
                rejected_pairs.append(dict(runs=[i, j], selectors=[sorted(row) for row in incident]))
                continue
            for selector in sorted(common):
                if abs(selector) == 1 or any(len(row[selector]) != 1 for row in incident):
                    reasons["constant_or_ambiguous_selector"] += 1
                    continue
                roots = tuple(next(iter(row[selector])) for row in incident)
                candidate, error = _cut(g, plus, minus, selector, roots)
                if error:
                    reasons[error] += 1
                    continue
                cuts.setdefault((roots, selector), candidate)
    found = tuple(sorted(cuts.values(), key=lambda c: (-len(c.replaced), c.roots, c.select)))
    details = dict(runs=[dict(mode=r.mode, width=len(r.sum), cin=r.cin) for r in runs],
                   rejected=dict(sorted(reasons.items())), rejected_pairs=rejected_pairs, candidates=len(found),
                   choices=[asdict(c) for c in found])
    return found, details


def permute(source, width, *, seed=0xADDB04):
    """Renumber every source, Q and primitive before the identifier-blind pass."""
    count = len(source.inputs) + len(source.state) + len(source.gates)
    shuffled = list(range(2, count + 2))
    Random(seed).shuffle(shuffled)
    first = graph.renumber(source)
    second = graph.renumber(graph.renumber(source, shuffled))
    a, b = graph.anonymous(first), graph.anonymous(second)
    cuts, report = discover(a, width)
    other, repeated = discover(b, width)
    require(a.digest() == b.digest() and cuts == other and report == repeated and first == second,
            "arithmetic choice depends on initial graph numbering")
    return dict(seed=seed, identifiers=count, permutation_sha256=io.sha(shuffled),
                graph_sha256=a.digest(), discovery_sha256=io.sha(report)), second


def external_pin(g, edge):
    node, role, destination, index = edge
    if role == "gate":
        value = g.nodes[destination][1][index]
    elif role == "D":
        value = g.next[destination]
    else:
        require(role == "out", "unrecognized arithmetic boundary endpoint")
        value = g.outputs[destination]
    require(abs(value) == node, "external load does not read its recorded cutpoint")
    return value


def boundary(g, cut):
    """Literal goals for the cut, register equations and visible side cone."""
    endpoints = {f"out{i}": p for i, p in enumerate(g.outputs)}
    endpoints.update({f"next{i}": g.next[q] for i, q in enumerate(g.state)})
    endpoints.update({f"join{i}": v for i, v in enumerate(cut.roots)})
    endpoints.update({f"kept{i}": p for i, p in enumerate(cut.retained)})
    endpoints.update({f"load{i}": external_pin(g, edge) for i, edge in enumerate(cut.external)})
    return endpoints
