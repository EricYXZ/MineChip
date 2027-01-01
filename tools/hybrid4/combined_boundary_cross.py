"""Trace a real registered memory-to-arithmetic path across two open frames."""

from __future__ import annotations

from collections import deque
from dataclasses import replace

from rededa.verify import formal
from tools.weave3_micro.meter import require
from . import arithmetic_boundary_topology as topology
from . import lab_io as io, storage_boundary_proof as storage


def transfers(combined):
    """One shortest original, signed receiving chain for each reachable operand Q."""
    a, m = combined.a, combined.m
    blocked = set(a.cut.replaced).union(*(c.retired for c in m.cuts))
    targets = {}
    for i, (name, level) in enumerate(list(a.aim.items())[:2*a.cut.width]):
        if abs(level) in a.g.state:
            targets.setdefault(abs(level), []).append((i % a.cut.width, name, level))
    paths = []
    for k, bank in enumerate(m.cuts):
        parents = {n: () for n in sorted(bank.roots)}
        pending = deque(parents)
        found = set()
        while pending:
            node = pending.popleft()
            for kind, dest, pin in a.g.fan(node):
                edge = (node, kind, dest, pin)
                if kind == "gate" and dest not in blocked and dest not in parents:
                    parents[dest] = edge
                    pending.append(dest)
                if kind != "D" or dest not in targets or dest in found:
                    continue
                found.add(dest)
                route = [edge]
                while parents[route[-1][0]]:
                    route.append(parents[route[-1][0]])
                route.reverse()
                for bit, port, signed in targets[dest]:
                    phases = [(*e, topology.external_pin(a.g, e)) for e in route]
                    paths.append(dict(array=k, bit=bit, operand=port, literal=signed, q=dest,
                                      read=route[0][0], edges=phases))
    return sorted(paths, key=lambda x: (x["bit"], len(x["edges"]), x["array"], x["operand"], x["read"]))


def _ancestors(nodes, required):
    active = set()
    stack = [abs(x) for x in required if type(x) is int]
    while stack:
        n = stack.pop()
        if n in nodes and n not in active:
            active.add(n)
            stack.extend(abs(v) for v in nodes[n][1] if type(v) is int)
    return active


def _advance(trial, names):
    """Q' is the previous physical update. Inputs and every X/Z occur anew."""
    spec, chip = trial.spec, trial.graph
    a = trial.a
    state = {q: f"mem_d{i}" for i, q in enumerate(a.g.state)}
    state.update({pin: "alu_next_m_" + name for name, pin in trial.extra.items() if name != "capture"})
    shared = {key: state[n] for key, n in spec.inputs.items() if n in state}
    require(len(shared) == len(state) and len(set(shared.values())) == len(state)
            and set(shared.values()) <= spec.outputs.keys(), "an old Q was not advanced by its actual D")
    above = max(max(chip["nodes"]), *(n for n, _, _ in spec.gates))
    fresh = {k: above+i+1 for i, k in enumerate(spec.inputs) if k not in shared}
    inputs = {**spec.inputs, **{"second_" + k: p for k, p in fresh.items()}}
    require(len(inputs) == len(set(inputs.values())) == len(spec.inputs) + len(fresh),
            "an independent second-frame input was shorted to frame zero")

    def remap(outputs):
        return {p: (outputs[shared[k]] if k in shared else fresh[k]) for k, p in spec.inputs.items()}

    # The oracle is extended from its raw signed RTL prefix. The installed
    # board uses its own D contacts and actual M1 equations, never oracle D.
    ref_ids = remap(spec.outputs)
    gates = {n: (op, argv) for n, op, argv in spec.gates}
    goals = {name: spec.outputs[key] for name, key in names.items()}
    cone = _ancestors(gates, goals.values())
    new = []
    last = max(inputs.values())
    for n, (op, args) in gates.items():
        if n in cone:
            last += 1
            ref_ids[n] = last
            new.append((last, op, tuple(ref_ids[v] if type(v) is int else v for v in args)))
    expected = {name: ref_ids[v] if type(v) is int else v for name, v in goals.items()}
    ancestors = _ancestors({**gates, **{n: (op, pins) for n, op, pins in new}}, expected.values())
    oracle = replace(spec, inputs=inputs, outputs=expected,
                     gates=[row for row in (*spec.gates, *new) if row[0] in ancestors])
    nominal = formal._read_graph(chip)
    nodes = chip["nodes"].copy()
    nodes.update({p: ("IN", ()) for p in fresh.values()})
    builder = storage.Builder(max(nodes), nodes)
    act_ids = {1: 1, **remap(chip["outputs"])}
    goals = {name: chip["outputs"][key] for name, key in names.items()}
    cone = _ancestors(chip["nodes"], goals.values())
    for n in nominal.order:
        if n in cone and n not in act_ids and n != 1:
            op, args = nominal.nodes[n]
            require(op not in ("IN", "STATE"), "unmapped second-frame source")
            require(all(abs(p) in act_ids for p in args), "floating second-frame receiver")
            act_ids[n] = builder.add(op, *(storage.signed(p, act_ids) for p in args))
    actual = {name: storage.signed(v, act_ids) for name, v in goals.items()}
    ancestors = _ancestors(nodes, actual.values()) | set(inputs.values()) | {1}
    graph = storage.circuit(inputs, actual, {n: eq for n, eq in nodes.items() if n in ancestors})
    formal._read_graph(graph)
    return oracle, graph, dict(reused_state=len(shared), new_free=len(fresh), next_inputs=io.sha(shared),
                               independent_inputs=io.sha(fresh), old_edge=trial.m.step,
                               observed=dict(names), oracle_gates=len(oracle.gates), nodes=len(graph["nodes"]))


def window(combined, path):
    """Inject on the read root's actual first receiving pin, in frame zero only."""
    require(path in transfers(combined), "not an original signed inter-region path")
    names = dict(following_result=f"alu_join{path['bit']}",
                 following_operand="alu_port_" + path["operand"])
    oracle, graph, detail = _advance(combined, names)
    nodes = graph["nodes"].copy()
    source, role, dest, slot, actual = path["edges"][0]
    if role == "D":
        idx = combined.a.g.state.index(dest)
        dest = combined.graph["outputs"][f"mem_d{idx}"]
        slot = 1
    require(dest in nodes and source in combined.m.cuts[path["array"]].roots,
            "the read receiver is absent in the second-frame cone")
    op, pins = nodes[dest]
    require(pins[slot] == actual and abs(actual) == source,
            "wrong original receiver, position, or polarity")
    flipped = list(pins)
    flipped[slot] *= -1
    nodes[dest] = (op, tuple(flipped))
    changed = dict(graph, nodes=nodes)
    require([n for n in graph["nodes"] if nodes[n] != graph["nodes"][n]] == [dest],
            "fault changed more than one receiver")
    detail.update(path=path, receiving_gate=dest, pin=slot, original=actual, injected=-actual,
                  nominal=io.sha(graph), changed=io.sha(changed))
    return oracle, graph, changed, detail
