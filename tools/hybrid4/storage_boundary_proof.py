"""A simultaneous, open-instruction storage substitution checked by composition.

The untouched Oracle and each joined array have all state, instruction and
unknown bits free. Each local array has already been proved for arbitrary
inputs and arbitrary old Q. Here we actually instantiate both local graphs,
extract their external contexts at the physical donors and require exactly
the same context. The selected donor equation is checked before each cut.
"""

from __future__ import annotations

from dataclasses import dataclass

from rededa.verify import formal, gold, redproof
from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from .storage_boundary_cells import INTERNAL


def signed(value, table):
    return table[value] if value > 0 else -table[-value]


def ports(inputs):
    return {1: ("TRUE", ()), **{p: ("IN", ()) for p in inputs.values()}}


def circuit(inputs, outputs, nodes):
    return dict(inputs=inputs, outputs=outputs, nodes=nodes, state={}, next={},
                initial_state={}, clock=None)


class Builder:
    def __init__(self, limit, nodes=None):
        self.nodes = {} if nodes is None else nodes
        self.last = limit

    def add(self, op, *values):
        self.last += 1
        self.nodes[self.last] = (op, tuple(values))
        return self.last

    def reduce(self, op, values):
        pins = tuple(values)
        if not pins:
            return 1 if op == "AND" else -1
        if len(pins) == 1:
            return pins[0]
        return self.add(op, *pins)

    def match(self, address, code):
        return self.reduce("AND", (p if code >> i & 1 else -p for i, p in enumerate(address)))


def as_reference(inputs, outputs, nodes, *, raw=(), limit=1):
    """Keep the signed source gates as supplied. Only new adapters need explicit NOTs."""
    supply = max(limit, *nodes, *inputs.values(), 1)
    builder = Builder(supply)
    negated = {}

    def read(x):
        if isinstance(x, str):
            require(x in ("0", "1"), "unassigned undefined terminal")
            return x
        if abs(x) == 1:
            return "1" if x == 1 else "0"
        if x < 0:
            if x not in negated:
                negated[x] = builder.add("NOT", -x)
            return negated[x]
        return x

    gates = list(raw)
    order = []
    for k, (op, args) in nodes.items():
        before = builder.last
        keys = tuple(read(p) for p in args)
        if op in ("AND", "OR", "XOR"):
            require(keys, "empty reference reduction")
            if len(keys) == 1:
                op = "BUF"
            else:
                value = keys[0]
                for pin in keys[1:-1]:
                    value = builder.add(op, value, pin)
                keys = (value, keys[-1])
        order.extend(range(before+1, builder.last+1))
        require(k not in builder.nodes, "aliased signed gate")
        builder.nodes[k] = (op, keys)
        order.append(k)
    before = builder.last
    result = {k: read(p) for k, p in outputs.items()}
    order.extend(range(before+1, builder.last+1))
    gates.extend((k, *builder.nodes[k]) for k in order)
    return gold.Reference(
        inputs=inputs, outputs=result, state={}, next_state={}, gates=gates, clock=None,
        source_digest="", alias_matches={}, tool="independent open storage boundary",
    )


def check(folder, spec, candidate, *, replay, timeout_ms, expect="PROVED"):
    settings = dict(top="open_storage_boundary", timeout_ms=timeout_ms)
    require(spec.outputs.keys() == candidate["outputs"].keys() and spec.inputs == candidate["inputs"],
            "unmatched proof interfaces")
    if not replay:
        result = redproof.prove(spec, candidate, folder, lemmas=True, **settings)
        require(result["status"] in ("PROVED", "COUNTEREXAMPLE"),
                f"incomplete {folder.name} miter: {result['status']}")
    report = redproof.replay(spec, candidate, folder, **settings)
    require(report["status"] in ("PROVED", "COUNTEREXAMPLE")
            and report["checked_bits"] == len(spec.outputs)
            and report["symbolic_variables"] == len(spec.inputs)
            and not report["undef_sources"], "incomplete free storage proof")
    if expect:
        require(report["status"] == expect, f"unexpected {folder.name} outcome: {report['status']}")
    witness = report.get("counterexample", {})
    names = ["redproof.json", "redproof.trace"]
    if witness:
        names.append("counterexample.json")
    return dict(
        status=report["status"], checked=len(spec.outputs), free=len(spec.inputs),
        miter=report["miter_sha256"], reference=report["reference_sha256"],
        physical=report["physical_graph_sha256"], files={k: digest(folder / k) for k in names},
        mismatches=[item["name"] for item in witness.get("mismatches", [])],
    )


def inputs(cut, step, builder):
    """Drive byte qualification, never an external write-priority or address assumption."""
    pins = {("pulse",): step}
    for role, bus in (("wa", cut.wa), ("ra", cut.ra)):
        pins.update({(role, i): wire for i, wire in enumerate(bus)})
    for i, group in enumerate(cut.groups):
        terms = list(group.common)
        if group.mask is not None:
            terms.append(group.mask if group.override is None else
                         builder.add("OR", group.mask, group.override))
        pins["enable", i] = builder.reduce("AND", terms)
    for j, column in enumerate(cut.columns):
        alternate = column.alternative
        pin = column.data
        if alternate is not None:
            select = cut.groups[cut.index(j)].override
            require(select is not None, "lost write-through override")
            pin = builder.add("MUX", column.data, alternate, select)
        pins["data", j] = pin
        for slot, q in enumerate(column.state):
            pins["q", slot, j] = q
    return pins


def _tag(index, role):
    return f"p{index}_" + "_".join(map(str, role))


def _boundary(which, cut, pins, step, builder, *, donated=None, source=None):
    """Probe each terminal plus read-before, read-after and hole behavior.

    In the reference, write grants come from original hold selectors, not
    from the proposed WE/WA. Each read reduction is also observed where
    its original row selection is defined. Every original CPU output and
    D is checked unconditionally, including missing addresses and X defaults.
    """
    outputs = {_tag(which, key): value for key, value in pins.items()}
    ra = tuple(pins["ra", i] for i in range(len(cut.ra)))
    wa = tuple(pins["wa", i] for i in range(len(cut.wa)))
    selected = [builder.match(ra, code) for code in cut.shape.codes]
    written = [builder.match(wa, code) for code in cut.shape.codes]
    hit = builder.reduce("OR", selected)
    grants = {}
    for i, group in enumerate(cut.groups):
        for row, original in enumerate(group.qualifiers):
            if donated is None:
                conditions = [step, *original]
                if group.mask is not None:
                    conditions.append(group.mask if group.override is None else
                                      builder.add("OR", group.override, group.mask))
                valid = builder.reduce("AND", conditions)
            else:
                valid = builder.add("AND", pins["pulse",], pins["enable", i], written[row])
            outputs[_tag(which, ("write", row, i))] = valid
            grants[row, i] = valid
            outputs[_tag(which, ("alias", row, i))] = builder.add("AND", valid, selected[row])
    for j, col in enumerate(cut.columns):
        for r, q in enumerate(col.state):
            checks = ((-grants[r, cut.index(j)], -selected[r], pins["data", j],
                       builder.add("AND", q, selected[r])) if donated is None else
                      tuple(donated[tag, r, j] for tag in INTERNAL))
            for tag, value in zip(INTERNAL, checks, strict=True):
                outputs[_tag(which, (tag, r, j))] = value
        if donated is None:
            old = col.state
            new = [builder.add("MUX", q, source.next[q], step) for q in old]
            before, after = [
                builder.reduce("OR", (builder.add("AND", q, selected[r]) for r, q in enumerate(bank)))
                for bank in (old, new)
            ]
        else:
            before, after = donated["before", j], donated["after", j]
        outputs[_tag(which, ("before", j))] = before
        outputs[_tag(which, ("after", j))] = after
        outputs[_tag(which, ("hole", j))] = (
            -1 if donated is None else builder.add("AND", -hit, builder.add("OR", before, after))
        )
        for k, read in enumerate(col.reads):
            valid = builder.reduce("OR", read.controls)
            outputs[_tag(which, ("read", j, k))] = builder.add("AND", valid, read.root)
    return outputs


def _cpu_outputs(g, builder=None, step=None, updates=None):
    result = {f"out{i}": p for i, p in enumerate(g.outputs)}
    for i, q in enumerate(g.state):
        value = g.next[q]
        if updates is not None and q in updates:
            value = updates[q]
        elif step is not None:
            value = builder.add("MUX", q, value, step)
        result[f"d{i}"] = value
    return result


@dataclass
class Insertion:
    frame: dict
    local: tuple
    graph: dict
    observers: tuple


class Assembly:
    def __init__(self, raw, graph, cuts, arrays):
        self.raw, self.g, self.cuts, self.arrays = raw, graph, cuts, arrays
        require(len(cuts) == len(arrays) and cuts and
                all(cut.shape == a.shape for cut, a in zip(cuts, arrays, strict=True)),
                "shape or array assignment differs")
        free = (*graph.inputs, *graph.state, *sorted(graph.unknown))
        require(len(set(free)) == len(free) and min(free) > 1
                and tuple(raw.inputs.values()) == graph.inputs
                and tuple(raw.state.values()) == graph.state, "unbound symbolic CPU sources")
        self.cpu = {f"u{i}": v for i, v in enumerate(free)}
        self.step = max(*free, *(p for p, _, _ in raw.gates)) + 1
        self.ports = {**self.cpu, "edge": self.step}
        self.frame, self.pins, self.donors = self._context()

    def original(self):
        return circuit(self.cpu, _cpu_outputs(self.g), {**ports(self.cpu), **self.g.nodes})

    def reference(self, *, extended):
        g = self.g
        unknown = iter(sorted(g.unknown))

        def leaf(p):
            return next(unknown) if p in ("x", "z") else p

        raw = [(n, op, tuple(leaf(x) for x in args)) for n, op, args in self.raw.gates]
        inputs_d = [leaf(self.raw.next_state[name]) for name in self.raw.state]
        visible = [leaf(v) for v in self.raw.outputs.values()]
        require(next(unknown, None) is None, "an independent X/Z occurrence was dropped")
        expected = {f"out{i}": v for i, v in enumerate(visible)}
        extra = Builder(self.step)
        for i, (q, d) in enumerate(zip(g.state, inputs_d, strict=True)):
            expected[f"d{i}"] = extra.add("MUX", q, d, self.step) if extended else d
        if extended:
            for i, cut in enumerate(self.cuts):
                pins = inputs(cut, self.step, extra)
                expected.update(_boundary(i, cut, pins, self.step, extra, source=g))
        return as_reference(self.ports if extended else self.cpu, expected, extra.nodes,
                            raw=raw, limit=self.step)

    def _context(self):
        retired = set().union(*(cut.retired for cut in self.cuts))
        body = {k: v for k, v in self.g.nodes.items() if k not in retired}
        builder = Builder(self.step, {**ports(self.ports), **body})
        frame_inputs = dict(self.ports)
        leads, donors, updates, observed = [], [], {}, {}
        for index, cut in enumerate(self.cuts):
            pins = {key: builder.add("BUF", value)
                    for key, value in inputs(cut, self.step, builder).items()}
            leads.append(pins)
            keys = [("before", j) for j in range(cut.shape.width)]
            keys.extend(("after", j) for j in range(cut.shape.width))
            keys.extend((tag, r, j) for tag in ("next", *INTERNAL)
                        for r in range(cut.shape.depth) for j in range(cut.shape.width))
            exits = {k: builder.add("IN") for k in keys}
            frame_inputs.update({"cut_" + _tag(index, k): n for k, n in exits.items()})
            donors.append(exits)
            for bit, column in enumerate(cut.columns):
                for r, q in enumerate(column.state):
                    require(q not in updates, "state covered by more than one physical memory")
                    updates[q] = exits["next", r, bit]
                for read in column.reads:
                    require(read.root not in builder.nodes and read.root > 1,
                            "read terminal collides with retained logic")
                    raw = exits["before", bit]
                    if read.guard:
                        raw = builder.add("AND", builder.reduce("AND", read.guard), raw)
                    # The physical missing row always returns zero. Restore a
                    # defined high fallback explicitly. Never tie a gold X low.
                    if read.default == 1:
                        valid = builder.reduce("OR", read.controls)
                        raw = builder.add("OR", raw, -valid)
                    else:
                        require(read.default == -1 or abs(read.default) in self.g.unknown,
                                "nonconstant read fallback")
                    builder.nodes[read.root] = ("BUF", (raw,))
            observed.update(_boundary(index, cut, pins, self.step, builder, donated=exits))
        outputs = _cpu_outputs(self.g, builder, self.step, updates)
        outputs.update(observed)
        frame = circuit(frame_inputs, outputs, builder.nodes)
        formal._read_graph(frame)
        return frame, leads, donors

    def assemble(self, side, *, physical):
        nodes = self.frame["nodes"].copy()
        builder = Builder(max(nodes), nodes)
        attachments = []
        observers = []
        for index, array in enumerate(self.arrays):
            driven = set()
            for unit in array.members[side]:
                instance = unit.physical if physical else unit.oracle
                ids = {1: 1, **{n: self.pins[index][k] for k, n in instance.sources.items()}}
                own = {}
                for n, (op, args) in instance.nodes.items():
                    line = tuple(signed(p, ids) for p in args)
                    ids[n] = builder.add(op, *line)
                    own[n] = ids[n]
                outputs = {}
                for key, wire in instance.outputs.items():
                    dest = self.donors[index][key]
                    require(dest not in driven and nodes[dest] == ("IN", ()),
                            "duplicate donated signal")
                    nodes[dest] = ("BUF", (signed(wire, ids),))
                    outputs[key] = dest
                    driven.add(dest)
                observations = tuple(signed(tap, ids) for tap in instance.observed)
                observers.append(dict(
                    array=index, slice=unit.index, all_arms=io.sha(observations),
                    count=len(observations), state=len([k for k in instance.sources if k[0] == "q"]),
                    exported=io.sha([(k, dest, nodes[dest]) for k, dest in outputs.items()]),
                ))
                attachments.append((index, instance, own, outputs))
            require(driven == set(self.donors[index].values()), "unconnected state or read bit")
        graph = circuit(self.ports, self.frame["outputs"].copy(), nodes)
        formal._read_graph(graph)
        return Insertion(self.frame, tuple(attachments), graph, tuple(observers))

    def strip(self, joined):
        """Remove an instance only after checking every primitive and each sign at both interfaces."""
        nodes = joined.graph["nodes"].copy()
        for index, instance, own, outputs in joined.local:
            ids = {1: 1, **{n: self.pins[index][k] for k, n in instance.sources.items()}, **own}
            require(own.keys() == instance.nodes.keys() and outputs.keys() == instance.outputs.keys(),
                    "instance lost an internal driver or declared terminal")
            for raw, placed in own.items():
                op, args = instance.nodes[raw]
                require(nodes.pop(placed) == (op, tuple(signed(p, ids) for p in args)),
                        "changed physical primitive or internal branch")
            for tag, placed in outputs.items():
                require(self.donors[index][tag] == placed
                        and nodes[placed] == ("BUF", (signed(instance.outputs[tag], ids),)),
                        "changed donor, mismatched bit position or polarity")
                nodes[placed] = ("IN", ())
        shell = circuit(self.frame["inputs"], joined.graph["outputs"], nodes)
        require(joined.graph["inputs"] == self.ports and shell == self.frame,
                "an input was crossed or an external load reads an unproved contact")
        formal._read_graph(shell)
        return shell

    def signature(self, joined):
        reduced = self.strip(joined)
        return dict(controls=io.sha([list(row.items()) for row in self.pins]),
                    shell=io.sha(reduced), graph=io.sha(joined.graph),
                    sites=len(joined.graph["nodes"]), branches=joined.observers)
