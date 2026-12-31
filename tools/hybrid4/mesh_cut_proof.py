"""Independent all-terminal proof for anonymous gate substitutions.

Every launch is a distinct input on both sides. The old NAND network is
lowered through a binary reference chain, the trial uses direct multi-input
collectors. No constant, reset, memory contents or observed vectors constrain
these launches. This is a cut proof, not a whole-chip or physical route claim.
"""

from __future__ import annotations

from pathlib import Path

from rededa.verify import gold, redproof

from .mesh_cut import require


def _reference(net):
    wires = {v: i for i, v in enumerate(net.free, 1)}
    variables = {f"i{i}": wires[v] for i, v in enumerate(net.free)}
    gates = []
    fresh = len(wires)
    for n, g in net.gates.items():
        value = wires[g.args[0]]
        for v in g.args[1:]:
            fresh += 1
            gates.append((fresh, "AND", (value, wires[v])))
            value = fresh
        if g.inv:
            fresh += 1
            gates.append((fresh, "NOT", (value,)))
            value = fresh
        wires[n] = value
    outputs = {f"o{i}": wires[v] for i, v in enumerate(net.ports)}
    for i, (q, d, enable) in enumerate(net.capture):
        name = f"next{i}"
        if enable is None:
            outputs[name] = wires[d]
        else:
            fresh += 1
            gates.append((fresh, "MUX", (wires[q], wires[d], wires[enable])))
            outputs[name] = fresh
    return gold.Reference(
        inputs=variables, outputs=outputs,
        state={}, next_state={}, clock=None, gates=gates, source_digest="",
        tool="anonymous frozen mesh / binary lowering", alias_matches={},
    )


def _physical(net):
    wires = {v: i for i, v in enumerate(net.free, 1)}
    real = {i: ("IN", []) for i in wires.values()}
    for n, g in net.gates.items():
        wires[n] = len(real) + 1
        real[wires[n]] = ("NAND" if g.inv else "AND", [wires[q] for q in g.args])
    outputs = {f"o{i}": wires[v] for i, v in enumerate(net.ports)}
    for i, (q, d, enable) in enumerate(net.capture):
        name = f"next{i}"
        if enable is None:
            outputs[name] = wires[d]
        else:
            off, hold, take, merged = range(len(real) + 1, len(real) + 5)
            real[off] = ("NOT", [wires[enable]])
            real[hold] = ("AND", [wires[q], off])
            real[take] = ("AND", [wires[d], wires[enable]])
            real[merged] = ("OR", [hold, take])
            outputs[name] = merged
    return dict(
        inputs={f"i{i}": wires[n] for i, n in enumerate(net.free)},
        outputs=outputs,
        nodes=real, state={}, next={}, clock=None, initial_state={},
    )


def _simulate(net, vector):
    values = dict(zip(net.free, vector, strict=True))
    for n, gate in net.gates.items():
        values[n] = int(all(values[v] for v in gate.args)) ^ int(gate.inv)
    return tuple(values[n] for n in net.ports)


def prove(original, trial, folder, *, replay=False, negative=True, timeout_ms=100_000):
    original.check()
    trial.check()
    require(original.free == trial.free and original.ports == trial.ports
            and original.capture == trial.capture, "open ports or captures changed")
    ref = _reference(original)
    real = _physical(trial)
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)

    def check(data, path, status):
        if not replay:
            actual = redproof.prove(ref, data, path, top="mesh_cut", timeout_ms=timeout_ms,
                                    lemmas=True)
            require(actual["status"] == status, f"cut proof: {actual}")
        result = redproof.replay(ref, data, path, top="mesh_cut", timeout_ms=timeout_ms)
        require(result["status"] == status, "different all-terminal miter on replay")
        return result

    result = check(real, folder / "positive", "PROVED")
    require(result["checked_bits"] == len(trial.ports) + len(trial.capture), "unobserved termination")
    report = dict(status="PROVED", independent_launches=len(trial.free),
                  checked_bits=result["checked_bits"], miter=result.get("miter_sha256"))
    if negative:
        # This mutation changes the actual logic feeding one observed sink.
        # It cannot disappear through a downstream mask or a restricted input.
        i = next(i for i, v in enumerate(trial.ports) if v in trial.gates)
        node = real["outputs"][f"o{i}"]
        op, args = real["nodes"][node]
        real["nodes"][node] = ("NAND" if op == "AND" else "AND", args)
        bad = check(real, folder / "wrong-polarity", "COUNTEREXAMPLE")
        report["negative"] = dict(status=bad["status"], terminal=i,
                                  observed=bool(bad.get("counterexample")))
    return report
