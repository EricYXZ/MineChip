"""Compare Ember Well implementations using exhaustive local Boolean windows.

This check works on two already-elaborated graphs. It never invokes an SMT
or SAT solver for their equivalence. The usual RTL frontend, physical proof
and real-world qualification remain separate checks.
"""

from __future__ import annotations

import argparse
from collections import Counter, deque
from itertools import chain
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from examples.falling import generate as cpu
from examples.frontend.qualify import metric
from rededa import fabric
from rededa.rtl import Graph, read_design

require = cpu.board.require
MAX_LEAVES = 16
MAX_WINDOWS = 4096


def _literal(ids, signed):
    return ids[signed] if signed > 0 else -ids[-signed]


def _intern(net, graph, ids):
    """Merge structurally identical operators. Preserve each edge polarity."""
    ids[1] = 1
    for index, (op, pins) in graph.nodes.items():
        if index in ids:
            require(op == ("TRUE" if index == 1 else "IN"), "unexpected source")
            continue
        require(op in ("XOR", "OR"), f"unsupported Boolean operator {op}")
        ids[index] = net.make(op, *(_literal(ids, v) for v in pins))
    endpoints = {
        (kind, key): _literal(ids, literal)
        for kind, pins in (("output", graph.outputs), ("next", graph.next_bits))
        for key, literal in pins.items()
    }
    return endpoints, set(map(abs, ids.values()))


def _cut(nodes, common, left, right):
    """Stop each cone at its first shared node, including primary inputs."""
    stack = [abs(left), abs(right)]
    visited = set()
    boundary = set()
    while stack:
        k = stack.pop()
        if k == 1 or k in visited:
            continue
        visited.add(k)
        if k in common:
            boundary.add(k)
            continue
        op, args = nodes[k]
        require(op in ("OR", "XOR"), "unbound window input")
        stack.extend(map(abs, args))
    return frozenset(boundary)


def _equal_table(nodes, leaves, left, right):
    """One integer bit for each possible assignment to the cut boundary."""
    mask = (1 << (1 << len(leaves))) - 1
    values = {1: mask}
    for position, key in enumerate(sorted(leaves)):
        # Alternating zeros and ones in strides of 1, 2, 4, ... lanes.
        stride = 1 << position
        values[key] = (mask // ((1 << stride) + 1)) << stride

    def evaluate(k):
        if k < 0:
            return mask ^ evaluate(-k)
        if k not in values:
            op, args = nodes[k]
            require(op in ("OR", "XOR"), "truth table has unbound support")
            v = 0
            for pin in args:
                v = v ^ evaluate(pin) if op == "XOR" else v | evaluate(pin)
            values[k] = v
        return values[k]

    return evaluate(left) == evaluate(right)


def _check_window(nodes, common, left, right, name):
    # The cut signals are treated as independent variables. A successful
    # universal test therefore covers their true correlated values too. A
    # failing test might be spurious. Replace a cut signal with its actual
    # fan-in, e.g. to recover that reset inhibits an MMIO write.
    first = _cut(nodes, common, left, right)
    queue = deque([first])
    seen = {first}
    while queue:
        leaves = queue.popleft()
        if len(leaves) <= MAX_LEAVES and _equal_table(nodes, leaves, left, right):
            return len(leaves)
        if len(seen) >= MAX_WINDOWS:
            continue
        for node in sorted(leaves, reverse=True):
            pins = nodes[node][1]
            if not pins:
                continue
            child = (leaves - {node}) | {abs(v) for v in pins if abs(v) != 1}
            if len(child) <= MAX_LEAVES and child not in seen:
                seen.add(child)
                queue.append(child)
    raise ValueError(f"unproved {name}: no matching exhaustive table within window budget")


def prove(base, compact, width):
    """Inductive relation at the board boundary, for arbitrary binary inputs."""
    require(width in (1, 4), "unsupported SERV width")
    require(base.clock == compact.clock == "clk", "wrong clock")
    require(base.inputs.keys() == compact.inputs.keys(), "input mismatch")
    require(base.outputs.keys() == compact.outputs.keys(), "output mismatch")
    high = {"remaining[4]", "remaining[5]"} if width == 4 else set()
    require(
        high <= base.state_bits.keys()
        and base.state_bits.keys() - high == compact.state_bits.keys(),
        "state mapping mismatch",
    )
    net = Graph()
    left, right = {}, {}
    for a, b in ((base.inputs, compact.inputs), (base.state_bits, compact.state_bits)):
        for name, index in a.items():
            require(index not in left and index > 1, "aliased base pin")
            if name not in b:
                require(name in high, "unknown dropped state")
                left[index] = -1
                continue
            require(b[name] not in right and b[name] > 1, "aliased compact pin")
            k = len(net.nodes) + 1
            net.nodes[k] = ("IN", ())
            left[index] = right[b[name]] = k
    for graph in (base, compact):
        require(graph.state_bits.keys() == graph.next_bits.keys(), "missing D pin")
    a, a_nodes = _intern(net, base, left)
    b, b_nodes = _intern(net, compact, right)
    common = a_nodes & b_nodes
    # The omitted bits start at zero, and their D must also stay zero.
    for name in high:
        b["next", name] = -1
    require(a.keys() == b.keys(), "endpoint mapping mismatch")
    windows = {}
    for (kind, name), x in a.items():
        y = b[kind, name]
        if x != y:
            label = f"{kind}.{name}"
            windows[label] = _check_window(net.nodes, common, x, y, label)
    return dict(
        status="PROVED",
        scope="Settled binary frontend graphs with equal named state and zero omitted high bits",
        invariant_zero=sorted(high),
        shared_state=len(compact.state_bits),
        outputs=len(base.outputs),
        checked_endpoints=len(a),
        structural_matches=len(a) - len(windows),
        truth_table_matches=len(windows),
        max_boundary_bits=max(windows.values(), default=0),
        accepted_table_rows=sum(1 << k for k in windows.values()),
        window_bits=windows,
    )


def profile(graph):
    c = fabric.cover(graph, "cut4d", fanin=6)
    p = fabric.plan(c, "balanced")
    loads = (Counter(chain.from_iterable(g.args for g in row.values() if g)) for row in p.rows)
    return dict(
        **metric(graph),
        gates=len(c.gates),
        stage_count=p.depth,
        stage_peak=max(map(len, p.rows)),
        stage_slots=sum(map(len, p.rows)),
        peak_projected_fanout=max(max(r.values(), default=0) for r in loads),
    )


def compare(width=4, style="parallel"):
    base, compact = (
        read_design(cpu.sources(compact=option), top, parameters={"W": width}, case_style=style, frontend="slang")
        for option, top in ((False, cpu.TOP), (True, cpu.COMPACT))
    )
    return dict(
        width=width,
        case_style=style,
        mapper="cut4d",
        schedule="balanced",
        base=profile(base),
        compact=profile(compact),
        relation=prove(base, compact, width),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, choices=[1, 4], default=4)
    parser.add_argument("--case-style", choices=["parallel", "priority"], default="parallel")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = compare(args.width, args.case_style)
    if args.out:
        with args.out.open("x", encoding="utf8") as f:
            json.dump(result, f, indent=2)
            f.write("\n")
    del result["relation"]["window_bits"]
    print(json.dumps(result, indent=2))
