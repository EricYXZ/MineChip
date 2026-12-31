"""An arbitrary-Q phase miter over a real address hold and unmodified bank.

The fast and late clock samples, the five previous entrance levels, the
present input levels and all stored data bits are free. Clock ordering and
the settling envelope are separate obligations checked on the actual routes.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, replace
from functools import lru_cache
from hashlib import sha256

from rededa.verify import lvs, redproof

from . import short_bank_proof
from .bank_guard_study import _file
from .short_bank_proof import check


def _reference(g, contract):
    inputs = dict(g.inputs)
    first = max(n for n, _, _ in g.gates) + 1
    extra = ["early_clock", "late_clock", *(f"held_{i}" for i in range(len(contract.read_address)))]
    inputs.update({name: first + i for i, name in enumerate(extra)})
    check(len(inputs) == len(g.inputs) + len(extra), "aliased capture variables")
    gates = []

    def attach(op, *args):
        n = first + len(extra) + len(gates)
        gates.append((n, op, args))
        return n

    early, late = inputs["early_clock"], inputs["late_clock"]
    hold = attach("AND", early, attach("NOT", late))
    open_wire = attach("NOT", hold)
    tags = dict(fast_arm=attach("NOT", early), slow_arm=late)
    rewrite = {}
    for i, key in enumerate(contract.read_address):
        raw = inputs[key]
        previous = inputs[f"held_{i}"]
        capture = attach("OR", attach("AND", hold, previous), attach("AND", open_wire, raw))
        rewrite[raw] = capture
        tags[f"side_{i}"] = hold
        tags[f"entrance_{i}"] = capture
    gates.extend((n, op, tuple(rewrite.get(v, v) for v in args)) for n, op, args in g.gates)
    outputs = {k: rewrite.get(v, v) for k, v in g.outputs.items()}
    outputs.update(tags)
    return replace(g, inputs=inputs, gates=gates, outputs=outputs)


def miter(e, pair, contract, timing):
    """Time-unroll only the actual reconvergent clock cone at the lock drivers."""
    reference, graph, contacts = short_bank_proof.miter(contract, pair)
    gold = _reference(reference, contract)
    raw = deepcopy(graph)
    nodes = raw["nodes"]
    root, = (q for q, key in e.inputs.items() if key == e.clock)
    index = {k: p for p, k in e.inputs.items()}
    arms = {}

    def net(op, *args):
        n = len(nodes) + 1
        check(n not in nodes, "non-dense memory graph")
        nodes[n] = (op, args)
        return n

    for name in gold.inputs:
        if name not in raw["inputs"]:
            raw["inputs"][name] = net("IN")
    times = {
        timing["clock_rt"] + timing["close_rt"]: raw["inputs"]["early_clock"],
        timing["clock_rt"] + timing["release_rt"]: raw["inputs"]["late_clock"],
    }
    check(len(times) == 2, "missing clock separation")

    @lru_cache(None)
    def visit(q, age):
        if q == root:
            check(age in times, "physical clock leaf has an unexpected phase")
            return times[age], frozenset((age,))
        kind = e.kind(q)
        check(kind in lvs.TORCH | {"repeater"} and q not in e.locks,
              "unexpected state inside the physical clock path")
        dt = int(e.prop(q, "delay", "1"))
        values, epochs = zip(*(visit(r, age + dt) for r in e.pin(q)), strict=True)
        if len(values) > 1:
            check(q == tuple(timing["join"]) and len(values) == 2, "aliased hold junction")
            for value, phase in zip(values, epochs, strict=True):
                at, = phase
                arms["fast_arm" if at == min(times) else "slow_arm"] = value
        node = net("OR", *values) if len(values) > 1 else net("BUF", values[0])
        return (net("NOT", node) if kind in lvs.TORCH else node), frozenset().union(*epochs)

    for i, name in enumerate(contract.read_address):
        point = lvs.shift(index[name], lvs.SIDE["south"], 2)
        feed = raw["inputs"][name]
        node = pair[1].ids[point]
        check(e.pin(point) == (index[name],) and nodes[node][0] == "BUF"
              and tuple(nodes[node][1]) == (feed,), "changed address data contact")
        if point in e.locks:
            lock = e.locks[point]
            control, epochs = visit(lock, 0)
            check(set(epochs) == set(times), "incomplete phase fan-in")
            previous = raw["inputs"][f"held_{i}"]
            # A physical side lock keeps old data until the real driver's
            # low phase. The old electrode is deliberately unconstrained.
            nodes[node] = ("OR", (net("AND", previous, control), net("AND", feed, -control)))
            contacts[f"side_{i}"] = lock
        else:
            # Used by a physical deletion negative control.
            control = net("FALSE")
        raw["outputs"][f"side_{i}"] = control
        raw["outputs"][f"entrance_{i}"] = node
        contacts[f"entrance_{i}"] = point
    check(len(arms) == 2, "neither branch reached the hold junction")
    raw["outputs"].update(arms)
    return gold, raw, contacts


def prove(folder, e, pair, contract, timing, *, replay=False, expected="PROVED"):
    gold, physical, taps = miter(e, pair, contract, timing)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    hashes = {name: _file(folder / name, data, replay) for name, data in (
        ("gold.json", asdict(gold)), ("physical.json", physical), ("contacts.json", taps),
    )}
    if not replay:
        redproof.prove(gold, physical, folder, lemmas=True, timeout_ms=180000)
    result = redproof.replay(gold, physical, folder, timeout_ms=180000)
    check(result["status"] == expected, "phase proof did not reach its required outcome")
    if expected == "PROVED":
        check(result["checked_bits"] == len(gold.outputs) + len(gold.state)
              and result["state_bits"] == len(contract.names), "incomplete phase miter")
    for name in ("redproof.json", "redproof.trace", "counterexample.json"):
        if (path := folder / name).is_file():
            hashes[name] = sha256(path.read_bytes()).hexdigest()
    return dict(status=expected, checked_bits=result["checked_bits"], state_bits=result["state_bits"],
                free_entrances=len(contract.read_address), miter_sha256=result["miter_sha256"],
                hashes=hashes)
