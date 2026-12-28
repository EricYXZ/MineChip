"""Prove streaming latency directly between the source RTL and extracted hardware.

Two unrolled machines share a fresh data word on each capture. Their initial
registers are unrelated symbolic inputs. A successful proof is valid at any
offset in an arbitrarily long stream once both pipelines have filled.
"""

from __future__ import annotations

from .. import formal, gold, redproof


def unroll(source, physical, before, after):
    target = formal._read_graph(physical)
    if (
        type(before) is not int
        or type(after) is not int
        or not 0 <= before <= 16
        or not 1 <= after <= 16
        or bool(source.clock) != bool(before)
        or not target.clock
        or (source.clock and source.clock != target.clock)
        or source.inputs.keys() != target.inputs.keys()
        or source.outputs.keys() != target.outputs.keys()
    ):
        raise ValueError("latency miter requires compatible data pins, clocks and capture counts")
    if (len(target.nodes) * (after + 1) + len(source.gates) * (before + 1)) > 2_000_000:
        raise ValueError("latency miter exceeds the two-million-node unrolling budget")

    external = {}

    def inputs(labels, prefix):
        group = {}
        for name in labels:
            key = f"{prefix}/{name}"
            external[key] = group[name] = len(external) + 1
        return group

    frames = [inputs(source.inputs, f"sample{i}") for i in range(max(before, after) + 1)]
    left = inputs(source.state, "source_init")
    right = inputs(target.state, "physical_init")
    # The reference side uses only the independently elaborated source gates.
    gates = []
    for step in range(before + 1):
        ref = {wire: frames[step][k] for k, wire in source.inputs.items()}
        ref.update({wire: left[k] for k, wire in source.state.items()})

        def bit(wire):
            return ref[wire] if isinstance(wire, int) else wire

        for ident, op, parents in source.gates:
            index = len(external) + len(gates) + 1
            gates.append((index, op, tuple(bit(pin) for pin in parents)))
            ref[ident] = index
        left = {k: bit(v) for k, v in source.next_state.items()}
    golden = gold.Reference(
        external,
        {k: bit(v) for k, v in source.outputs.items()},
        {},
        {},
        None,
        gates,
        source.source_digest,
        source.tool,
        {},
    )

    # Evaluate each extracted Q/D cut at a fresh time, including the final
    # post-capture inputs so a combinational bypass cannot pass unnoticed.
    nodes = {i: ("IN", []) for i in external.values()}
    positions = {}
    physical_sites = {int(k): q for k, q in physical.get("positions", {}).items()}
    for step in range(after + 1):
        red = {wire: frames[step][k] for k, wire in target.inputs.items()}
        red.update({wire: right[k] for k, wire in target.state.items()})

        def lit(v):
            return red[abs(v)] if v > 0 else -red[abs(v)]

        for node in target.order:
            if node in red:
                continue
            op, parents = target.nodes[node]
            index = len(nodes) + 1
            nodes[index] = (op, [lit(pin) for pin in parents])
            red[node] = index
            if node in physical_sites:
                positions[index] = physical_sites[node]
        right = {k: lit(v) for k, v in target.next_state.items()}
    result = dict(
        inputs=external,
        outputs={k: lit(v) for k, v in target.outputs.items()},
        clock=None,
        state={},
        next={},
        nodes=nodes,
        positions=positions,
    )
    return golden, result


def check(source, physical, before, after, folder, *, top, replay=False, timeout_ms=60000):
    reference, graph = unroll(source, physical, before, after)
    solve = redproof.replay if replay else redproof.prove
    result = solve(reference, graph, folder, top=top, timeout_ms=timeout_ms)
    if result["status"] != "PROVED":
        raise ValueError(f"latency proof {result['status']}: {result.get('reason', folder)}")
    return dict(
        status="PROVED",
        scope="fixed_latency_stream",
        source_cycles=before,
        physical_cycles=after,
        extra_cycles=after - before,
        warmup_edges=max(before, after),
        checked_bits=result["checked_bits"],
        symbolic_variables=result["symbolic_variables"],
        miter_sha256=result["miter_sha256"],
        evidence_sha256=result["evidence_sha256"],
        rtl_sha256=source.source_digest,
        initial_state="arbitrary independent registers",
        inputs="independent word per capture",
    )
