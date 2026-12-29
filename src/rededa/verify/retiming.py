"""Prove a register correspondence and a possibly delayed output stream.

Only the extracted circuit advances in time. The source is independently
elaborated and takes one step, with Q decoded from arbitrary physical state.
This proves preservation by induction even when Q feeds its own data cone.
"""

from __future__ import annotations

from . import formal, gold, redproof


def _fold(operation, values, negate):
    if operation == "BUF" and len(values) == 1:
        result = values[0]
    elif operation == "AND" and len(values) >= 2:
        result = int(all(values))
    elif operation in ("XOR", "OR") and len(values) >= 2:
        result = int(any(values)) if operation == "OR" else sum(values) % 2
    else:
        raise ValueError("invalid retiming correspondence")
    return result ^ int(negate)


def miter(source, physical, plan):
    target = formal._read_graph(physical)
    mapping = plan["correspondence"]
    offset = plan["extra_cycles"]
    if (
        source.inputs.keys() != target.inputs.keys()
        or source.outputs.keys() != target.outputs.keys()
        or source.state.keys() != mapping.keys()
        or source.clock
        and source.clock != target.clock
        or type(offset) is not int
        or not 0 <= offset <= 16
        or not target.clock
        or (offset + 1) * len(target.nodes) > 2_000_000
    ):
        raise ValueError("incompatible retiming interface or unrolling budget")
    for name, rule in mapping.items():
        boot = _fold(
            rule["op"], [target.initial_state.get(key, 0) for key in rule["pins"]], rule["invert"]
        )
        if boot != source.initial_state.get(name, 0):
            raise ValueError(f"retiming initial state mismatch for {name}")
    external = {}

    def fresh(names, prefix):
        wires = {}
        for key in names:
            wires[key] = external[f"{prefix}/{key}"] = len(external) + 1
        return wires

    frames = [fresh(target.inputs, f"word{t}") for t in range(offset + 1)]
    state = fresh(target.state, "state")
    gates = []
    outputs = {}

    def gate(op, *pins):
        number = len(external) + len(gates) + 1
        gates.append((number, op, pins))
        return number

    # Decode the source Q relation using reference gates, never using the
    # transformed RTL's D equations as the golden model.
    ref = {v: frames[0][k] for k, v in source.inputs.items()}
    for name, q in source.state.items():
        rule = mapping[name]
        first, *others = [state[key] for key in rule["pins"]]
        for pin in others:
            first = gate(rule["op"], first, pin)
        ref[q] = gate("NOT", first) if rule["invert"] else first

    def bit(wire):
        return ref[wire] if isinstance(wire, int) else wire

    for ident, op, parents in source.gates:
        ref[ident] = gate(op, *(bit(x) for x in parents))
    for label, group in (("out", source.outputs), ("next", source.next_state)):
        for k, v in group.items():
            outputs[f"{label}/{k}"] = bit(v)
    golden = gold.Reference(
        external, outputs, {}, {}, None, gates, source.source_digest, source.tool, {}
    )

    nodes = {i: ("IN", []) for i in external.values()}
    pins = {}
    positions = {}
    sites = {int(k): p for k, p in physical.get("positions", {}).items()}

    def append(op, args):
        key = len(nodes) + 1
        nodes[key] = op, args
        return key

    for step, frame in enumerate(frames):
        values = {v: frame[k] for k, v in target.inputs.items()}
        values.update({v: state[k] for k, v in target.state.items()})

        def lit(pin):
            return values[abs(pin)] * (1 if pin > 0 else -1)

        for key in target.order:
            if key not in values:
                op, args = target.nodes[key]
                values[key] = append(op, [lit(v) for v in args])
                if key in sites:
                    positions[values[key]] = sites[key]
        state = {k: lit(v) for k, v in target.next_state.items()}
        if step == 0:
            for name, rule in mapping.items():
                args = [state[k] for k in rule["pins"]]
                value = args[0] if rule["op"] == "BUF" else append(rule["op"], args)
                pins[f"next/{name}"] = -value if rule["invert"] else value
    pins.update({f"out/{k}": lit(v) for k, v in target.outputs.items()})
    return golden, dict(
        inputs=external,
        outputs=pins,
        clock=None,
        state={},
        next={},
        nodes=nodes,
        positions=positions,
    )


def check(source, physical, plan, folder, *, top, replay=False, timeout_ms=60000):
    reference, graph = miter(source, physical, plan)
    solve = redproof.replay if replay else redproof.prove
    result = solve(reference, graph, folder, top=top, timeout_ms=timeout_ms)
    if result["status"] != "PROVED":
        raise ValueError(f"retiming proof {result['status']}: {result.get('reason', folder)}")
    return dict(
        status="PROVED",
        scope="inductive_register_correspondence",
        **(
            {k: plan[k] for k in ("sample_phase", "first_valid_edge")}
            if "sample_phase" in plan
            else {}
        ),
        source_cycles=plan["source_cycles"],
        physical_cycles=plan["physical_cycles"],
        extra_cycles=plan["extra_cycles"],
        warmup_edges=plan["extra_cycles"],
        state_bits=len(source.state),
        checked_bits=result["checked_bits"],
        symbolic_variables=result["symbolic_variables"],
        miter_sha256=result["miter_sha256"],
        evidence_sha256=result["evidence_sha256"],
        rtl_sha256=source.source_digest,
        initial_state="parked, explicit RTL presets and zero for unspecified bits",
        inputs="arbitrary decoded state and independent word per capture",
    )
