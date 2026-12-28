"""Independent replay of an inductive phase cover on the original RTL DAG.

One lane per phase, with a pair (must be high, may be high) at each node.
Evaluate the unmodified DAG twice. No replacement or producer intermediate is
used to prove another replacement, and reset never fixes any other input.
"""

from __future__ import annotations

import re


_SCHEMA = {"format", "reset", "phases", "loop", "state", "constants", "aliases"}
_HEX = re.compile(r"0|[1-9a-f][0-9a-f]*")
_ID = re.compile(r"[1-9][0-9]*")


def _require(ok, reason):
    if not ok:
        raise ValueError("phase cover: " + reason)


def _cube(pair, mask, max_digits):
    _require(type(pair) is list and len(pair) == 2, "expected two state masks")
    for text in pair:
        _require(
            type(text) is str and len(text) <= max_digits and _HEX.fullmatch(text),
            "expected a canonical lowercase hexadecimal mask",
        )
    may_zero, may_one = (int(t, 16) for t in pair)
    # Equality checks both nonempty lanes and the absence of out-of-range bits.
    _require((may_zero | may_one) == mask, "empty or out-of-range state lane")
    _require(may_zero & 1, "phase 0 excludes the zero initial state")
    return mask ^ may_zero, may_one


def _claims(graph, cert, external, max_digits):
    def key(text):
        _require(
            type(text) is str and len(text) <= max_digits and _ID.fullmatch(text),
            "expected a canonical positive decimal node ID",
        )
        node = int(text)
        _require(node > 1 and node in graph.nodes, "unknown or reserved replacement node")
        _require(node not in external, "cannot replace an external input")
        return node

    constants = {}
    for text, value in cert["constants"].items():
        _require(type(value) is int and value in (0, 1), "constant must be integer 0 or 1")
        constants[key(text)] = value
    aliases = {key(text): value for text, value in cert["aliases"].items()}
    for node, target in aliases.items():
        _require(node not in constants, "overlapping constant and alias")
        _require(
            type(target) is int and 1 < abs(target) < node and abs(target) in graph.nodes,
            "alias needs an earlier, non-reserved signed target",
        )
        _require(
            abs(target) not in aliases and abs(target) not in constants,
            "alias target is itself a replacement",
        )
    return constants, aliases


def _schedule(nodes, order, aliases):
    # Keep only the live frontier of the original netlist. Alias targets may
    # have to survive long past their last regular logic consumer.
    last = {}
    for node in order:
        op, args = nodes[node]
        if op in ("OR", "XOR"):
            _require(args and (op != "XOR" or len(args) == 2), "invalid gate arity")
            for arg in args:
                _require(
                    type(arg) is int and 0 < abs(arg) < node and abs(arg) in nodes,
                    "non-topological gate input",
                )
                last[abs(arg)] = node
        else:
            _require(op == "IN" or (op == "TRUE" and node == 1 and not args), "unknown gate")
        if node in aliases:
            last[abs(aliases[node])] = node
    return last


def check(graph, certificate):
    """Return True for a safe inductive cover or raise ValueError.

    The synchronous machine starts at all-zero Q in phase 0. A reset edge
    always targets phase 1. An ordinary edge advances one phase, with the
    last phase looping to the first of the final L phases.
    """
    _require(not any(getattr(graph, "initial_state", {}).values()),
             "phase specialization requires all-zero power-on state")
    c = certificate
    _require(type(c) is dict and c.keys() == _SCHEMA, "wrong certificate schema")
    _require(type(c["format"]) is str and c["format"] == "minechip/phase-cover-1", "wrong format")
    n, loop, reset = c["phases"], c["loop"], c["reset"]
    _require(type(n) is int and 2 <= n <= 4096, "invalid phase count")
    _require(type(loop) is int and 1 <= loop < n, "invalid loop length")
    _require(type(reset) is str and reset in graph.inputs, "reset must be an external input")
    for name in ("state", "constants", "aliases"):
        _require(type(c[name]) is dict, f"{name} must be a dictionary")
    _require(
        c["state"].keys() == graph.state_bits.keys() == graph.next_bits.keys(),
        "state and transition keys must match the original Q names",
    )
    nodes = graph.nodes
    _require(1 in nodes and all(type(k) is int and k > 0 for k in nodes), "invalid RTL node IDs")
    order = sorted(nodes)
    mask = (1 << n) - 1
    external = set(graph.inputs.values())
    _require(len(external) == len(graph.inputs), "overlapping external input nodes")
    q = {}
    transitions = {}
    for name, node in graph.state_bits.items():
        _require(node not in external and node not in q, "overlapping state nodes")
        q[node] = _cube(c["state"][name], mask, (n + 3) // 4)
        d = graph.next_bits[name]
        _require(type(d) is int and abs(d) in nodes, "missing D node")
        transitions.setdefault(abs(d), []).append((name, node, d < 0))
    for group in (external, q):
        for node in group:
            _require(
                type(node) is int and node > 1 and node in nodes and nodes[node][0] == "IN",
                "invalid input or Q binding",
            )
    constants, aliases = _claims(graph, c, external, len(str(order[-1])))
    last = _schedule(nodes, order, aliases)

    def targets(bits, asserted):
        # Pull the allowed Q lane at each destination back to its predecessor.
        if asserted:
            return mask if bits & 2 else 0
        wrap = (bits >> (n - loop)) & 1
        return (bits >> 1) | (wrap << (n - 1))

    def evaluate(asserted):
        live = {}

        def read(literal):
            low, high = live[abs(literal)]
            return (mask ^ high, mask ^ low) if literal < 0 else (low, high)

        for node in order:
            op, args = nodes[node]
            if op == "TRUE":
                lo = hi = mask
            elif op == "IN":
                if node == graph.inputs[reset]:
                    lo = hi = mask if asserted else 0
                elif node in external:
                    lo, hi = 0, mask
                else:
                    _require(node in q, "unbound RTL input")
                    lo, hi = q[node]
            elif op == "OR":
                lo = hi = 0
                for arg in args:
                    lower, upper = read(arg)
                    lo |= lower
                    hi |= upper
            else:  # XOR. An uncertain operand makes its result uncertain.
                a, b = read(args[0])
                x, y = read(args[1])
                unknown = (a ^ b) | (x ^ y)
                parity = a ^ x
                lo, hi = parity & ~unknown, parity | unknown

            if node in constants:
                expected = mask if constants[node] else 0
                if not lo == hi == expected:
                    raise ValueError(f"phase cover: node {node} is not the claimed constant")
            if node in aliases:
                target = aliases[node]
                a, b = read(target)
                if not lo == hi == a == b:
                    raise ValueError(f"phase cover: alias {node} to {target} is not proved")
                if last[abs(target)] == node:
                    live.pop(abs(target))
            for name, state, inverted in transitions.get(node, ()):
                d_lo, d_hi = (mask ^ hi, mask ^ lo) if inverted else (lo, hi)
                q_lo, q_hi = q[state]
                bad = (targets(q_lo, asserted) & ~d_lo) | (d_hi & ~targets(q_hi, asserted))
                if bad:
                    phase = (bad & -bad).bit_length() - 1
                    raise ValueError(
                        f"phase cover: D of {name!r} leaves the target cube "
                        f"from phase {phase} with {reset}={int(asserted)}"
                    )
            if node in last:
                live[node] = (lo, hi)
            if op in ("OR", "XOR"):
                for arg in args:
                    source = abs(arg)
                    if last[source] == node:
                        live.pop(source, None)

    evaluate(False)
    evaluate(True)
    return True
