"""Open-state RedProof check for a candidate edge-qualified storage cut.

The independent side keeps every original D equation. A separate path walk
derives each *unmasked* data arm, so an error in a currently disabled value
cannot hide behind a passing next-state equation.
"""

from __future__ import annotations

from pathlib import Path

from rededa.verify import gold, redproof
from tools.weave3_micro.meter import require


def _free(graph):
    pins = (*graph.inputs, *graph.state, *sorted(graph.unknown))
    require(len(pins) == len(set(pins)) and all(v > 1 for v in pins), "aliased free input")
    return {f"u{i}": p for i, p in enumerate(pins)}


def _oracle(g, choices):
    """Unmodified signed reference plus the data seen by the proposed write arms."""
    ports = _free(g)
    supply = max([1, *ports.values(), *g.nodes])
    gates = []
    inverse = {}

    def gate(op, *pins):
        nonlocal supply
        supply += 1
        gates.append((supply, op, tuple(pins)))
        return supply

    def complement(p):
        if isinstance(p, str):
            return "0" if p == "1" else "1"
        if p not in inverse:
            inverse[p] = gate("NOT", p)
        return inverse[p]

    def bit(v):
        if v in (-1, 1):
            return "1" if v > 0 else "0"
        return v if v > 0 else complement(-v)

    def bypass(root, path, q):
        """Edit one physical path, preserving all external fanout and polarity."""
        sign = 1 if root > 0 else -1
        op, args = g.nodes[abs(root)]
        i, *rest = path
        require(op in ("MUX", "AND", "OR") and i in (0, 1), "unsupported hold certificate")
        child = sign * args[i]
        if rest:
            replaced = bypass(child, rest, q)
            pins = [bit(a) for a in args]
            pins[i] = replaced if sign > 0 else complement(replaced)
            result = gate(op, *pins)
        else:
            require(child == q, "certificate terminates outside its own state")
            result = bit(args[1-i]) if op == "MUX" else "0" if op == "AND" else "1"
        return result if sign > 0 else complement(result)

    for n, (kind, pins) in g.nodes.items():
        gates.append((n, kind, tuple(bit(a) for a in pins)))
    outputs = {f"o{i}": bit(n) for i, n in enumerate(g.outputs)}
    outputs.update({f"d{i}": bit(g.next[q]) for i, q in enumerate(g.state)})
    for i, option in enumerate(choices):
        q, guard = option.site, option.condition
        active = bit(-guard[0])
        for v in guard[1:]:
            active = gate("OR", active, bit(-v))
        outputs[f"enable{i}"] = active
        outputs[f"raw{i}"] = bypass(g.next[q], option.path, q)
        outputs[f"write{i}"] = gate("AND", active, bit(g.next[q]))
        outputs[f"hold{i}"] = gate("AND", complement(active), bit(q))
    return gold.Reference(inputs=ports, outputs=outputs, state={}, next_state={}, clock=None,
                          gates=gates, source_digest="", tool="open storage cut", alias_matches={})


def _mapped(g, choices, *, fault=None):
    ports = _free(g)
    nodes = {1: ("TRUE", ()), **{p: ("IN", ()) for p in ports.values()}, **g.nodes}
    cache = {}
    fresh = max(nodes)

    def emit(op, pins):
        nonlocal fresh
        key = op, tuple(pins)
        if key not in cache:
            fresh += 1
            nodes[fresh] = key
            cache[key] = fresh
        return cache[key]

    def lower(value):
        if isinstance(value, int):
            return value
        op, pins = value
        return emit(op, tuple(lower(p) for p in pins))

    outputs = {f"o{i}": v for i, v in enumerate(g.outputs)}
    states = g.next.copy()
    for i, option in enumerate(choices):
        guard = emit("AND", option.condition)
        if i == 0 and fault == "guard":
            guard = -guard
        data = lower(option.residual)
        if i == 0 and fault == "masked":
            # Toggle only while writing is forbidden. D after the mux is identical.
            data = emit("XOR", (data, guard))
        write = emit("AND", (-guard, data))
        hold = emit("AND", (guard, option.site))
        states[option.site] = emit("OR", (hold, write))
        outputs.update({f"enable{i}": -guard, f"raw{i}": data, f"write{i}": write, f"hold{i}": hold})
    outputs.update({f"d{i}": states[q] for i, q in enumerate(g.state)})
    return dict(nodes=nodes, inputs=ports, outputs=outputs, state={}, next={}, clock=None,
                initial_state={})


def prove(g, selected, folder, *, replay=False, timeout_ms=120000):
    choices = tuple(c for group in selected for c in group)
    require(choices and len({c.site for c in choices}) == len(choices),
            "no shared aperture or duplicate storage site")
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    ref = _oracle(g, choices)
    primary = len(g.state) + len(g.outputs)
    require(len(ref.outputs) == primary + 4*len(choices), "missing unmasked endpoint")
    receipts = {}
    for defect in (None, "guard", "masked"):
        name = defect or "positive"
        trial = _mapped(g, choices, fault=defect)
        expected = "COUNTEREXAMPLE" if defect else "PROVED"
        options = dict(top="shared_aperture", timeout_ms=timeout_ms)
        if not replay:
            result = redproof.prove(ref, trial, folder / name, lemmas=True, **options)
            require(result["status"] == expected, f"unexpected native {name} result {result['status']}")
        report = redproof.replay(ref, trial, folder / name, **options)
        require(report["status"] == expected, f"unverified {name} receipt")
        receipts[name] = dict(status=expected, miter=report["miter_sha256"])
        if not defect:
            require(report["checked_bits"] == len(ref.outputs), "omitted storage goals")
        else:
            require(report.get("counterexample"), "no replayable negative witness")
    return dict(status="PROVED", changes=len(choices), free=len(ref.inputs), original=primary,
                exposed=len(ref.outputs)-primary, total=len(ref.outputs), proofs=receipts)
