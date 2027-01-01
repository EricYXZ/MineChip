"""One shared CPU prefix, a real arithmetic macro and disjoint physical arrays.

The free update edge remains free at every storage observation. For the
additional, unconditional CPU D observations use the same installed equations
cofactored at edge=1. These extra nodes are proof views, never extra hardware.
"""

from __future__ import annotations

from dataclasses import replace

from rededa.verify import formal
from tools.weave3_micro.meter import require
from . import arithmetic_boundary_topology as arithmetic
from . import lab_io as io, storage_boundary_proof as storage


def _wire(value, ids):
    """Change only allocated IDs, retaining signs and raw RTL constants."""
    if isinstance(value, str):
        require(value in ("0", "1"), "unexpanded raw X/Z")
        return value
    p = ids.get(abs(value), abs(value))
    return p if value > 0 else -p


def survey(g, cut, arrays):
    """Name collisions and genuine exterior uses before modifying any equation."""
    regions = [set(cut.replaced), *(set(a.retired) for a in arrays)]
    roots = [set(map(abs, cut.roots)), *(set(a.roots) for a in arrays)]
    conflicts = []
    for i, region in enumerate(regions):
        if not roots[i] <= region <= g.nodes.keys():
            conflicts.append(dict(reason="non-gate or foreign terminal", region=i))
        for j in range(i):
            common = region & regions[j]
            if common:
                conflicts.append(dict(reason="common primitive", owners=[j, i], nodes=sorted(common)))
        if i and (keep := set(cut.retained) & region):
            conflicts.append(dict(reason="retained arithmetic branch", region=i, nodes=sorted(keep)))
    state = [q for c in arrays for q in c.state]
    if len(set(state)) != len(state) or not set(state) <= set(g.state):
        conflicts.append(dict(reason="aliased or foreign Q"))
    retired = set.union(*regions)
    uses = []
    for index, group in enumerate(roots):
        for root in sorted(group):
            for kind, dest, pin in g.fan(root):
                if kind == "gate" and dest in regions[index]:
                    continue
                edge = (root, kind, dest, pin)
                literal = arithmetic.external_pin(g, edge)
                uses.append((index, *edge, literal))
                if kind == "gate" and dest in retired or kind == "D" and dest in state:
                    conflicts.append(dict(reason="retired root receiver", edge=edge))
    escapes = []
    for edge in cut.external:
        literal = arithmetic.external_pin(g, edge)
        escapes.append((*edge, literal))
        _, kind, dest, _ = edge
        if kind == "gate" and dest in retired or kind == "D" and dest in state:
            conflicts.append(dict(reason="retired side receiver", edge=edge))
    private = retired - set.union(*roots)
    for v in (*cut.a, *cut.b, cut.select):
        if abs(v) in private:
            conflicts.append(dict(reason="retired arithmetic input", literal=v))
    return dict(retired=[sorted(r) for r in regions], roots=[sorted(r) for r in roots],
                states=state, root_receivers=uses, escape_receivers=escapes, conflicts=conflicts)


def _combine_oracles(a, m, left, right, extra):
    """Keep both complete goal sets, even where they observe the same port."""
    count = len(a.ref.gates)
    require(a.cpu == m.cpu and a.ref is m.raw and a.g is m.g
            and left.gates[:count] == right.gates[:count]
            and left.inputs == m.ports and right.inputs == {**a.cpu, **a.extra},
            "different CPU prefix, symbolic terminal or free Q assignment")
    inputs = {**left.inputs, **{"arith_" + k: v for k, v in extra.items()}}
    require(len(set(inputs.values())) == len(inputs) == len(a.cpu)+1+len(a.extra),
            "memory edge shares a free arithmetic source")
    ids = {a.extra[k]: v for k, v in extra.items()}
    gates = list(left.gates)
    last = max(*inputs.values(), *(n for n, _, _ in gates))
    original = {*a.cpu.values(), *(n for n, _, _ in right.gates[:count])}

    def mapped(p):
        require(isinstance(p, str) or p in original or p in ids,
                "unmapped oracle node could alias a storage equation")
        return _wire(p, ids)

    for n, op, args in right.gates[count:]:
        require(n > a.highest and n not in ids, "arithmetic oracle reused a CPU ID")
        pins = tuple(mapped(p) for p in args)
        last += 1
        ids[n] = last
        gates.append((last, op, pins))
    outputs = {"mem_" + k: v for k, v in left.outputs.items()}
    outputs.update({"alu_" + k: mapped(v) for k, v in right.outputs.items()})
    require(len(outputs) == len(left.outputs) + len(right.outputs), "lost oracle observation")
    return replace(left, inputs=inputs, outputs=outputs, gates=gates,
                   tool="open simultaneous physical storage and arithmetic cuts")


def _cofactor(graph, keys, edge):
    """Clone just the edge-dependent fan-in of actual, observed memory updates."""
    targets = {key: graph["outputs"][key] for key in keys}
    read = formal._read_graph(graph)
    require(read.nodes[edge] == ("IN", ()), "the symbolic update edge was tied off")
    cone = set()
    stack = [abs(v) for v in targets.values()]
    while stack:
        node = stack.pop()
        if node not in cone:
            cone.add(node)
            stack.extend(abs(v) for v in read.nodes[node][1])
    clones = storage.Builder(max(read.nodes))
    mapped = {edge: 1}
    for n in read.order:
        if n not in cone or n == edge:
            continue
        op, args = read.nodes[n]
        pins = tuple(_wire(v, mapped) for v in args)
        if pins != args:
            mapped[n] = clones.add(op, *pins)
    return ({k: _wire(v, mapped) for k, v in targets.items()}, clones.nodes,
            dict(assumed_edge=1, uses=len(targets), changed_equations=len(clones.nodes),
                 mapping_sha256=io.sha(sorted(mapped.items())), equations_sha256=io.sha(clones.nodes)))


def _raw(v):
    return {"0": -1, "1": 1}[v] if isinstance(v, str) else v


def _local_taps(m, installed, spec, graph):
    """Bind all local certificates, then group only identical signed endpoint pairs.

    Repeated electrodes are common in full-strength bit blasts. We do not group
    by value, role, simulation, or by just one side of the comparison.
    """
    builder = storage.Builder(max(*spec.inputs.values(), *(n for n, _, _ in spec.gates)))
    units = [(i, u) for i, array in enumerate(m.arrays) for u in array.members["B"]]
    pairs, rows = {}, []
    for attachment, (i, unit) in zip(installed.local, units, strict=True):
        owner, model, internal, plugs = attachment
        ref = unit.oracle
        require(i == owner and model is unit.physical and model.sources.keys() == ref.sources.keys()
                and ref.outputs.keys() == plugs.keys() == model.outputs.keys(),
                "crossed array, arithmetic lane or electrode order")
        actual = {1: 1, **{n: m.pins[i][k] for k, n in model.sources.items()}, **internal}
        ideal = {1: 1, **{p: _raw(spec.outputs["mem_" + storage._tag(i, k)])
                           for k, p in ref.sources.items()}}
        for n, (op, args) in ref.nodes.items():
            ideal[n] = builder.add(op, *(storage.signed(p, ideal) for p in args))
        observations = []

        def bind(r, p):
            pair = (storage.signed(r, ideal), storage.signed(p, actual))
            ordinal = pairs.setdefault(pair, len(pairs))
            observations.append(ordinal)

        for expected, real in zip(ref.observed, model.observed, strict=True):
            bind(expected, real)
        state = [k for k in ref.outputs if k[0] == "next"]
        for key in state:
            bind(ref.outputs[key], model.outputs[key])
        require(len(observations) == unit.proof["goals"] and len(state) ==
                sum(1 for k in model.sources if k[0] == "q"), "unreported local storage endpoint")
        rows.append(dict(array=i, unit=unit.index, observations=len(model.observed),
                         state=len(state), cover_sha256=io.sha(observations),
                         ideal_sha256=io.sha(sorted(ideal.items())), physical_sha256=io.sha(sorted(actual.items()))))
    left, right = spec.outputs.copy(), graph["outputs"].copy()
    for j, (expected, real) in enumerate(pairs):
        key = f"electrode_{j}"
        left[key], right[key] = expected, real
    expanded = storage.as_reference(spec.inputs, left, builder.nodes, raw=spec.gates)
    return expanded, dict(graph, outputs=right), dict(
        units=rows, distinct_signed_pairs=len(pairs),
        goals=sum(r["observations"] + r["state"] for r in rows),
        ordered_pairs_sha256=io.sha(list(pairs)),
    )


class Combined:
    """Install the array macros first, then splice the re-extracted M1 drivers."""

    def __init__(self, a, m):
        self.a, self.m = a, m
        require(a.g is m.g and a.ref is m.raw and a.cpu == m.cpu, "different open CPU prefix")
        self.survey = survey(a.g, a.cut, m.cuts)
        require(not self.survey["conflicts"], "interacting or retired boundary incidences")
        self.installed = m.assemble("B", physical=True)
        self.original = m.signature(self.installed)
        left, right = m.reference(extended=True), a.cpu_oracle(direct=True)
        above = max(max(self.installed.graph["nodes"]), *(n for n, _, _ in left.gates))
        self.extra = {k: above+1+i for i, k in enumerate(a.extra)}
        spec = _combine_oracles(a, m, left, right, self.extra)
        first = self._splice(spec.inputs)
        self.audit(first)
        base = [f"mem_d{i}" for i in range(len(m.g.state))]
        high, clones, self.observation = _cofactor(first, base, m.step)
        first["nodes"].update(clones)
        names = {k: _wire(v, self.ids) for k, v in a.joined["outputs"].items()}
        for i in range(len(m.g.outputs)):
            key = f"out{i}"
            names[key] = first["outputs"]["mem_" + key]
        for i, key in enumerate(base):
            names[f"next{i}"] = high[key]
        a._observe_loads(first["nodes"], names)
        first["outputs"].update({"alu_" + k: v for k, v in names.items()})
        require(first["outputs"].keys() == spec.outputs.keys(), "incomplete joint observation set")
        self.primary = dict(arithmetic=len(right.outputs), storage=len(left.outputs),
                            original=len(m.g.outputs)+len(m.g.state),
                            unconditional_d=len(base), edge_controlled_d=len(base),
                            prefix_sha256=io.sha(left.gates[:len(m.raw.gates)]))
        self.spec, self.graph, self.local = _local_taps(m, self.installed, spec, first)
        require(self.spec.outputs.keys() == self.graph["outputs"].keys()
                and len(self.spec.outputs) == len(spec.outputs) + self.local["distinct_signed_pairs"],
                "lost a direct goal or a physical electrode")
        formal._read_graph(self.graph)

    def _splice(self, ports):
        a = self.a
        installed = self.installed.graph
        nodes = installed["nodes"].copy()
        for n in a.cut.replaced:
            require(nodes.pop(n) == a.g.nodes[n], "a storage adapter already rewrote this primitive")
        nodes.update({n: ("IN", ()) for n in self.extra.values()})
        builder = storage.Builder(max(nodes), nodes)
        ids = {a.extra[k]: p for k, p in self.extra.items()}
        for n, (op, args) in a.part["nodes"].items():
            if n > a.highest:
                require(all(abs(v) <= a.highest or abs(v) in ids for v in args), "unmapped physical input")
                ids[n] = builder.add(op, *(_wire(v, ids) for v in args))
        for i, root in enumerate(a.cut.roots):
            pin = _wire(a.part["outputs"][f"m_data{i}"], ids)
            require(abs(root) not in nodes and pin, "colliding or absent M1 output")
            nodes[abs(root)] = ("BUF", (pin if root > 0 else -pin,))
        self.ids = ids
        return storage.circuit(ports, {"mem_"+k: v for k, v in installed["outputs"].items()}, nodes)

    def audit(self, joined):
        """Strip exact M1 drivers and then both physical arrays, never approximate a cone."""
        a, m = self.a, self.m
        nodes = joined["nodes"].copy()
        require(joined["inputs"] == {**m.ports, **{"arith_"+k: n for k, n in self.extra.items()}}
                and joined["outputs"] == {"mem_"+k: v for k, v in self.installed.graph["outputs"].items()},
                "a physical source, load, or D receiver changed")
        for i, root in enumerate(a.cut.roots):
            expected = _wire(a.part["outputs"][f"m_data{i}"], self.ids)
            require(nodes.pop(abs(root)) == ("BUF", (expected if root > 0 else -expected,)),
                    "changed splice order or polarity")
        for n, (op, args) in a.part["nodes"].items():
            if n > a.highest:
                require(nodes.pop(self.ids[n]) == (op, tuple(_wire(v, self.ids) for v in args)),
                        "arithmetic equation, activation or internal sign changed")
        for n in self.extra.values():
            require(nodes.pop(n) == ("IN", ()), "aliased arithmetic lock or capture")
        nodes.update({n: a.g.nodes[n] for n in a.cut.replaced})
        require(nodes == self.installed.graph["nodes"], "a non-arithmetic gate or successor changed")
        restored = replace(self.installed, graph=dict(self.installed.graph, nodes=nodes))
        require(m.strip(restored) == m.frame, "a retained array input or electrode differs")
        self._receivers(joined)

    def _receivers(self, joined):
        g, out, nodes = self.a.g, joined["outputs"], joined["nodes"]
        index = {q: i for i, q in enumerate(g.state)}
        checks = [row[1:] for row in self.survey["root_receivers"]] + self.survey["escape_receivers"]
        for source, kind, dest, slot, phase in checks:
            if kind == "gate":
                pin = nodes[dest][1][slot]
            elif kind == "D":
                receiver = out[f"mem_d{index[dest]}"]
                op, (old, pin, active) = nodes[receiver]
                require((op, old, active) == ("MUX", dest, self.m.step), "unbound state update")
            else:
                require(kind == "out", "unrecognized successor")
                pin = out[f"mem_out{dest}"]
            require(abs(pin) == source and pin == phase, "changed successor position or polarity")

    def receipt(self):
        return dict(cuts=self.survey, primary=self.primary, edge_view=self.observation,
                    local=self.local, storage=self.original,
                    arithmetic=self.a.signature(), renumbered=io.sha(sorted(self.ids.items())),
                    arithmetic_inputs=self.extra, free=len(self.spec.inputs),
                    checked=len(self.spec.outputs), nodes=len(self.graph["nodes"]),
                    physical_sha256=io.sha(self.graph), source_sha256=io.sha(vars(self.spec)))
