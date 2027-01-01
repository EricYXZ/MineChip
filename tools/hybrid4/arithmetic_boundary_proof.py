"""Compositional RedProof for a free-state arithmetic replacement.

The original miter preserves the archived reference, including aliases,
NOT gates and each independent X/Z occurrence. The local miter proves the
actual cell and its bit-level substitution for arbitrary input words. The
outer miter treats every proved result bit as an independent symbolic value.
The outer circuit is obtained by cutting the *actual* instantiated drivers,
so an exchanged, inverted, missing or duplicated incidence is observable.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from rededa.verify import formal, gold, redproof
from tools.weave3_micro.meter import digest, require
from . import arithmetic_boundary_cell as cell, arithmetic_boundary_topology as topology
from . import lab_io as io, proof


def _signed(pin, values):
    return values[pin] if pin > 0 else -values[-pin]


def _order(outputs):
    # A masked counterexample should not require solving every subsequent bit.
    def position(name):
        for i, prefix in enumerate(("m_mask", "join", "load", "kept")):
            if name.startswith(prefix):
                return i
        return 4

    return dict(sorted(outputs.items(), key=lambda item: position(item[0])))


def _graph(inputs, outputs, nodes):
    return dict(inputs=inputs, outputs=outputs, nodes=nodes, clock=None, state={}, next={},
                initial_state={})


def _ports(values):
    return {1: ("TRUE", ()), **{v: ("IN", ()) for v in values}}


class _Reference:
    """Convert signed edges to explicit NOT primitives only on the oracle side."""

    def __init__(self, ports, above):
        self.ports = ports
        self.supply = above
        self.gates = []
        self.negated = {}
        self.outputs = {}

    def append(self, op, args):
        self.supply += 1
        self.gates.append((self.supply, op, tuple(args)))
        return self.supply

    def bit(self, v):
        if abs(v) == 1:
            return "1" if v > 0 else "0"
        if v > 0:
            return v
        if v not in self.negated:
            self.negated[v] = self.append("NOT", (-v,))
        return self.negated[v]

    def result(self):
        return gold.Reference(inputs=self.ports, outputs=_order(self.outputs), state={},
                              next_state={}, gates=self.gates, clock=None, source_digest="",
                              alias_matches={}, tool="independent open arithmetic boundary")


class Composition:
    def __init__(self, reference, graph, cut, extracted):
        self.ref, self.g, self.cut, self.e = reference, graph, cut, extracted
        require(extracted.width == cut.width, "arithmetic aperture width mismatch")
        free = (*graph.inputs, *graph.state, *sorted(graph.unknown))
        require(len(free) == len(set(free)) and min(free) > 1
                and tuple(reference.inputs.values()) == graph.inputs
                and tuple(reference.state.values()) == graph.state, "aliased or reordered free pins")
        self.cpu = {f"u{i}": v for i, v in enumerate(free)}
        self.outer = topology.boundary(graph, cut)
        self.aim = dict(zip(proof._pins(cut.width)[:-1], (*cut.a, *cut.b, cut.select, -1),
                            strict=True))
        self.outer.update({"port_" + k: v for k, v in self.aim.items()})
        highest = max(*free, *(p for p, _, _ in reference.gates))
        self.seam = {f"bit{i}": highest + 1 + i for i in range(cut.width)}
        self.extra = {k: highest + cut.width + 1 + i
                      for i, k in enumerate(("capture", *proof._state(cut.width)))}
        self.highest = max(self.extra.values())
        self.bonds = {**self.aim, **self.extra}
        terminals = tuple(dict.fromkeys(abs(x) for x in self.aim.values() if abs(x) != 1))
        self.local = {**{f"pin{i}": v for i, v in enumerate(terminals)}, **self.extra}
        self.cone = self._cone(set(terminals))
        self.model = cell.reference(extracted)
        self.part = self.mapped_cell()
        self.joined = self.assemble(self.part)

    def _cone(self, terminals):
        cone, pending = set(), list(map(abs, self.cut.roots))
        while pending:
            n = pending.pop()
            if n in terminals or n == 1 or n in cone:
                continue
            require(n in self.g.nodes, "undeclared arithmetic leaf")
            cone.add(n)
            pending.extend(abs(v) for v in self.g.nodes[n][1])
        require(cone <= set(self.cut.retained) | set(self.cut.replaced)
                and set(map(abs, self.cut.roots)) <= cone, "operand cone escapes the witnessed cut")
        return cone

    def _attach_oracle(self, ref):
        model = self.model
        ids = {"0": "0", "1": "1"}
        ids.update({v: ref.bit(self.bonds[k]) for k, v in {**model.inputs, **model.state}.items()})
        for p, op, args in model.gates:
            ids[p] = ref.append(op, (ids[x] for x in args))
        ref.outputs.update({"m_" + k: ids[v] for k, v in model.outputs.items()})
        ref.outputs.update({"next_m_" + k: ids[v] for k, v in model.next_state.items()})

    def local_oracle(self):
        ref = _Reference(self.local, self.highest)
        for n, (op, args) in self.g.nodes.items():
            if n in self.cone:
                ref.gates.append((n, op, tuple(ref.bit(v) for v in args)))
        ref.outputs = {f"join{i}": ref.bit(v) for i, v in enumerate(self.cut.roots)}
        self._attach_oracle(ref)
        return ref.result()

    def cpu_oracle(self, *, split=False, direct=False):
        """Keep original gate equations and every X source in decoder order."""
        require(not (split and direct), "contradictory composition mode")
        extra = self.seam if split else self.extra if direct else {}
        ref = _Reference({**self.cpu, **extra}, self.highest)
        unknown = iter(sorted(self.g.unknown))

        def leaf(v):
            return next(unknown) if v in ("x", "z") else v

        roots = {abs(v): (i, v) for i, v in enumerate(self.cut.roots)}
        for n, op, args in self.ref.gates:
            pins = tuple(leaf(v) for v in args)
            if split and n in roots:
                i, sign = roots[n]
                op = "BUF" if sign > 0 else "NOT"
                pins = (self.seam[f"bit{i}"],)
            ref.gates.append((n, op, pins))
        d = [leaf(self.ref.next_state[name]) for name in self.ref.state]
        out = [leaf(v) for v in self.ref.outputs.values()]
        require(next(unknown, None) is None, "an undefined source lost independence")
        ref.outputs = {f"out{i}": p for i, p in enumerate(out)}
        ref.outputs.update({f"next{i}": p for i, p in enumerate(d)})
        for name, v in self.outer.items():
            if name not in ref.outputs:
                ref.outputs[name] = ref.bit(v)
        if direct:
            self._attach_oracle(ref)
        return ref.result()

    def original(self):
        return _graph(self.cpu, self.outer, {**_ports(self.cpu.values()), **self.g.nodes})

    def _observe_loads(self, nodes, outputs):
        """Probe the actual receiving pin, including pin phase and position."""
        index = {q: i for i, q in enumerate(self.g.state)}
        for i, (_, role, target, pin) in enumerate(self.cut.external):
            if role == "gate":
                literal = nodes[target][1][pin]
            elif role == "D":
                literal = outputs[f"next{index[target]}"]
            else:
                require(role == "out", "unknown side-cone terminal")
                literal = outputs[f"out{target}"]
            outputs[f"load{i}"] = literal

    def mapped_cell(self, fault=None):
        physical = cell.physical(self.e, fault=fault)
        leaves = {**physical["inputs"], **physical["state"]}
        require(leaves.keys() == self.bonds.keys() and len(set(leaves.values())) == len(leaves),
                "missing or aliased M1 contact")
        ids = {1: 1, **{n: self.bonds[key] for key, n in leaves.items()}}
        nodes = _ports(self.local.values())
        supply = self.highest
        for n, (op, args) in physical["nodes"].items():
            if n in ids:
                require(not args and op in ("TRUE", "IN", "STATE"), "overridden M1 input")
                continue
            supply += 1
            ids[n] = supply
            nodes[supply] = (op, tuple(_signed(x, ids) for x in args))
        outputs = {"m_" + k: _signed(v, ids) for k, v in physical["outputs"].items()}
        outputs.update({"next_m_" + k: _signed(v, ids) for k, v in physical["next"].items()})
        outputs.update({f"join{i}": outputs[f"m_data{i}"] for i in range(self.cut.width)})
        return _graph(self.local, outputs, nodes)

    def assemble(self, part):
        """Replace only private gates. The original escape cone remains connected."""
        retired = set(self.cut.replaced)
        core = {n: eq for n, eq in self.g.nodes.items() if n not in retired}
        ports = {**self.cpu, **self.extra}
        nodes = {**_ports(ports.values()), **core}
        for n, eq in part["nodes"].items():
            if n > self.highest:
                nodes[n] = eq
        for i, root in enumerate(self.cut.roots):
            raw = part["outputs"][f"join{i}"]
            require(abs(root) not in nodes and raw == part["outputs"][f"m_data{i}"],
                    "bad signed splice or wrong ADC output")
            nodes[abs(root)] = ("BUF", (raw if root > 0 else -raw,))
        outputs = {**self.outer, **{k: v for k, v in part["outputs"].items()
                                  if not k.startswith("join")}}
        self._observe_loads(nodes, outputs)
        joined = _graph(ports, outputs, nodes)
        formal._read_graph(joined)  # reject cycles, floating pins and hidden state
        return joined

    def shell(self, *, fault=None):
        """Cut each concrete donor by its literal, independently of the receiver."""
        require(fault in (None, "join", "escape"), "unknown boundary perturbation")
        names = self.seam.values()
        supply = [self.part["outputs"][f"m_data{i}"] for i in range(self.cut.width)]
        require(len(set(map(abs, supply))) == self.cut.width and all(abs(x) > self.highest for x in supply),
                "unidentifiable or shared M1 result bits")
        substitute = {abs(n): v if n > 0 else -v for n, v in zip(supply, names, strict=True)}
        if fault == "join":
            substitute[abs(supply[0])] *= -1
        nodes = _ports(names)
        actual = self.joined["nodes"]
        require({n for n in actual if n > self.highest}
                == {n for n in self.part["nodes"] if n > self.highest}
                and all(self.joined["outputs"][k] == v for k, v in self.part["outputs"].items()
                        if not k.startswith("join")), "missing physical driver or detached tap")
        extra = set(self.extra.values())
        for n, (op, args) in actual.items():
            if n > self.highest:
                require(self.part["nodes"].get(n) == (op, args), "macro equation changed after proof")
                continue
            if n in extra:
                continue
            require(all(abs(v) <= self.highest or abs(v) in substitute for v in args),
                    "external load uses an unproved M1 contact")
            nodes[n] = op, tuple(_signed(v, substitute) if abs(v) in substitute else v for v in args)
        if fault == "escape":
            n = self.cut.external[0][0]
            require(n in self.cut.retained, "unprotected side branch")
            duplicate = max(nodes) + 1
            nodes[duplicate] = nodes[n]
            nodes[n] = "NOT", (duplicate,)
        outputs = {k: self.joined["outputs"][k] for k in self.outer}
        self._observe_loads(nodes, outputs)
        return _graph({**self.cpu, **self.seam}, outputs, nodes)

    def signature(self):
        return dict(local=io.sha(self.part), joined=io.sha(self.joined), shell=io.sha(self.shell()),
                    original=io.sha(self.original()), local_cone=sorted(self.cone),
                    leaves=self.bonds, arbitrary_cut=self.seam,
                    splices=[dict(ordinal=i, receiver=root,
                                  donor=self.part["outputs"][f"m_data{i}"],
                                  local_goal=f"join{i}", shell_input=self.seam[f"bit{i}"])
                             for i, root in enumerate(self.cut.roots)])


def _obligation(folder, spec, candidate, *, replay, timeout_ms, mismatch=None, only=False):
    expected = "COUNTEREXAMPLE" if mismatch else "PROVED"
    settings = dict(top="open_arithmetic_boundary", timeout_ms=timeout_ms)
    require(spec.outputs.keys() == candidate["outputs"].keys()
            and spec.inputs == candidate["inputs"], "unmatched proof interfaces")
    if not replay:
        result = redproof.prove(spec, candidate, folder, lemmas=True, **settings)
        require(result["status"] == expected, f"{folder.name}: {result['status']} {result.get('reason', '')}")
    result = redproof.replay(spec, candidate, folder, **settings)
    require(result["status"] == expected and result["checked_bits"] == len(spec.outputs)
            and result["symbolic_variables"] == len(spec.inputs) and not result["undef_sources"],
            f"incomplete {folder.name} proof or free-variable set")
    hashes = ["redproof.json", "redproof.trace"]
    failures = []
    if mismatch:
        hashes.append("counterexample.json")
        failures = [row["name"] for row in result["counterexample"]["mismatches"]]
        require(mismatch in failures and (not only or failures == [mismatch]),
                "counterexample missed the injected incidence")
    return dict(status=expected, checked=result["checked_bits"], free=result["symbolic_variables"],
                miter=result["miter_sha256"], reference=result["reference_sha256"],
                physical=result["physical_graph_sha256"], mismatches=failures,
                files={k: digest(folder / k) for k in hashes})


def prove(c, path, *, replay=False, direct=False, timeout_ms=120_000):
    path = Path(path)
    reports = {}

    def check(label, ref, physical, **kw):
        reports[label] = _obligation(path / label, ref, physical, replay=replay,
                                     timeout_ms=timeout_ms, **kw)

    check("original", c.cpu_oracle(), c.original())
    local = c.local_oracle()
    check("physical", local, c.part)
    outer = c.cpu_oracle(split=True)
    check("shell", outer, c.shell())
    if direct:
        check("direct", c.cpu_oracle(direct=True), c.joined)
    check("inverted-splice", outer, c.shell(fault="join"), mismatch="join0")
    if c.cut.external:
        check("retained-branch", outer, c.shell(fault="escape"), mismatch="load0")
    for arm in cell.ARMS:
        trial = c.mapped_cell(fault=arm)
        hidden = "m_" + cell.name(0, arm, "main", 0)
        check("masked-" + arm, local, trial, mismatch=hidden, only=True)
        if arm == "raw":
            # Same corrupted graph, all other endpoints. Keep this false pass
            # as a separate proof, never as evidence of a correct replacement.
            ignored = replace(local, outputs={k: p for k, p in local.outputs.items() if k != hidden})
            muted = dict(trial, outputs={k: p for k, p in trial["outputs"].items() if k != hidden})
            check("omitted-input", ignored, muted)
    return reports
