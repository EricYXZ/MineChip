"""Anonymous, signed physical-domain candidates on an independent ReferenceRTL DAG.

Identifiers are used only at the proof-file boundary to match its public
state order. Candidate generation sees integer wires, incidence, primitive
truth functions and the sign of each connection. Unknowns are never tied low.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from pathlib import Path

from rededa import gold
from tools.weave3_micro.meter import digest, require

from . import lab_io as io


@dataclass(frozen=True)
class ReferenceGraph:
    nodes: dict
    inputs: tuple
    state: tuple
    next: dict
    outputs: tuple
    initial: dict
    unknown: frozenset
    users: dict

    def mux(self, v):
        op, args = self.nodes.get(abs(v), (None, ()))
        if op != "MUX":
            return ()
        no, yes, s = args
        if v < 0:
            no, yes = -no, -yes
        return ((s, yes, no), (-s, no, yes))

    def fan(self, v):
        return self.users.get(abs(v), ())

    def select(self, v):
        """Recover muxes and the dual factored covers with opposite literals."""
        direct = self.mux(v)
        if direct:
            return direct
        kind, args = self.nodes.get(abs(v), (None, ()))
        if kind not in ("AND", "OR"):
            return ()
        sign = (1 if v > 0 else -1) * (1 if kind == "OR" else -1)
        products = []
        for term in args:
            t = term if kind == "OR" else -term
            op, pins = self.nodes.get(abs(t), (None, ()))
            if not ((op == "AND" and t > 0) or (op == "OR" and t < 0)):
                return ()
            products.append(tuple(x if t > 0 else -x for x in pins))
        left, right = products
        cases = []
        for i, s in enumerate(left):
            if -s in right:
                a = sign * left[1 - i]
                b = sign * right[1 - right.index(-s)]
                cases.extend(((s, a, b), (-s, b, a)))
        return tuple(dict.fromkeys(cases))

    def select_gates(self, v):
        """The two product terms are real nodes and may have other consumers."""
        pos = abs(v)
        if self.mux(v):
            return {pos}
        if self.select(v):
            return {pos, *map(abs, self.nodes[pos][1])}
        return {pos}

    def digest(self):
        return io.sha(
            dict(
                nodes=sorted(self.nodes.items()),
                inputs=self.inputs,
                state=self.state,
                next=sorted(self.next.items()),
                outputs=self.outputs,
                initial=sorted(self.initial.items()),
                unknown=sorted(self.unknown),
            )
        )


def renumber(ref, permutation=None):
    """Discard external numeric IDs before packing any lane or selecting a cut."""
    keys = (*ref.inputs.values(), *ref.state.values(), *(p for p, _, _ in ref.gates))
    order = tuple(range(2, 2 + len(keys))) if permutation is None else tuple(permutation)
    require(
        len(set(keys)) == len(keys) == len(order) == len(set(order))
        and all(type(i) is int and i >= 2 for i in order),
        "invalid reference ID permutation",
    )
    ids = dict(zip(keys, order, strict=True))

    def remap(v):
        return ids[v] if type(v) is int else v

    def relation(rows):
        return {k: remap(v) for k, v in rows.items()}

    return replace(
        ref,
        inputs=relation(ref.inputs),
        outputs=relation(ref.outputs),
        state=relation(ref.state),
        next_state=relation(ref.next_state),
        gates=[(ids[p], op, tuple(map(remap, args))) for p, op, args in ref.gates],
    )


def anonymous(ref):
    """Fold only exact aliases and inversions. Preserve separate X occurrences."""
    inputs = tuple(ref.inputs.values())
    state = tuple(ref.state.values())
    assigned = {*inputs, *state}
    require(
        len(assigned) == len(inputs) + len(state)
        and all(type(i) is int and i >= 2 for i in assigned),
        "aliased or malformed independent inputs",
    )
    defined = assigned | {p for p, _, _ in ref.gates}
    fresh = max([1, *defined]) + 1
    unknown = set()
    aliases = {p: p for p in assigned}
    nodes = {}

    def resolve(raw):
        nonlocal fresh
        if raw in ("0", "1"):
            return 1 if raw == "1" else -1
        if raw in ("x", "z"):
            p = fresh
            unknown.add(p)
            fresh += 1
            return p
        require(raw in aliases, "non-topological reference DAG")
        return aliases[raw]

    for p, kind, raw in ref.gates:
        require(type(p) is int and p >= 2 and p not in aliases, "duplicate reference driver")
        args = tuple(resolve(v) for v in raw)
        if kind in ("BUF", "NOT"):
            require(len(args) == 1, "malformed signed gate")
            aliases[p] = args[0] if kind == "BUF" else -args[0]
            continue
        require(
            kind in ("AND", "OR", "XOR", "MUX") and len(args) == (3 if kind == "MUX" else 2),
            f"outside native ReferenceRTL primitive set: {kind}",
        )
        aliases[p] = p
        nodes[p] = (kind, args)
    nxt = {q: resolve(ref.next_state[name]) for name, q in ref.state.items()}
    outs = tuple(resolve(v) for v in ref.outputs.values())
    initial = {q: ref.initial_state.get(name, 0) for name, q in ref.state.items()}
    users = defaultdict(list)
    for dest, (_, args) in nodes.items():
        for pin, v in enumerate(args):
            users[abs(v)].append(("gate", dest, pin))
    for q, v in nxt.items():
        users[abs(v)].append(("D", q, 0))
    for i, v in enumerate(outs):
        users[abs(v)].append(("out", i, 0))
    return ReferenceGraph(
        nodes,
        inputs,
        state,
        nxt,
        outs,
        initial,
        frozenset(unknown),
        {p: tuple(rows) for p, rows in users.items()},
    )


def independent_order(ref, module):
    """The routed Q list establishes a bijection, never a lane ordering."""
    alias = {v: k for k, v in ref.state.items()}
    physical = [
        cell["connections"]["Q"][0]
        for cell in module["cells"].values()
        if cell["type"] == "$_DFF_P_"
    ]
    require(
        len(physical) == len(alias) == len(ref.state) and set(physical) == alias.keys(),
        "missing or duplicated independent storage contact",
    )
    names = [alias[q] for q in physical]
    return replace(
        ref,
        state={k: ref.state[k] for k in names},
        next_state={k: ref.next_state[k] for k in names},
    )


def load(project):
    """Bind the bare reference and its state order to a completed formal run."""
    project = Path(project)
    proof = io.read(project / "formal/equivalence.json")
    path = project / "formal/gold.json"
    require(
        proof["status"] == "PROVED"
        and proof["proof_engine"] == "redproof-native"
        and proof["reference_json_sha256"] == digest(path),
        "unbound independent RTL",
    )
    payload = io.read(path)
    report = io.read(project / "report.json")
    require(
        report["top"] == proof["top"] and report["formal"] == proof,
        "wrong implemented circuit or proof",
    )
    names = tuple(report["clock_paths"])
    module = payload["modules"][proof["top"]]
    ref = renumber(independent_order(gold.decode(module, names), module))
    require(
        len(ref.gates) == proof["reference_gates"]
        and len(ref.inputs) == proof["data_bits"]
        and len(ref.state) == proof["state_bits"]
        and len(ref.outputs) == proof["output_bits"]
        and len(ref.outputs) + len(ref.state) == proof["checked_bits"],
        "incomplete independent reference interface",
    )
    graph = anonymous(ref)
    return (
        graph,
        ref,
        dict(
            rtl_sha256=proof["rtl_sha256"],
            reference_sha256=digest(path),
            proof_sha256=digest(project / "formal/equivalence.json"),
            graph_sha256=graph.digest(),
            inputs=len(graph.inputs),
            state=len(graph.state),
            outputs=len(graph.outputs),
            unknown=len(graph.unknown),
            primitive_counts=dict(Counter(op for op, _ in graph.nodes.values())),
        ),
    )


@dataclass(frozen=True)
class Port:
    roots: tuple
    controls: tuple
    columns: tuple
    defaults: tuple


@dataclass(frozen=True)
class Storage:
    enables: tuple
    data: tuple
    rows: tuple
    holds: tuple
    ports: tuple
    qualifiers: tuple

    @property
    def width(self):
        return len(self.data)

    @property
    def depth(self):
        return len(self.rows)


def _read_ports(g, rows):
    """Follow complete same-column read reductions from their open default leaves."""
    q_position = {q: (r, b) for r, row in enumerate(rows) for b, q in enumerate(row)}
    chains = {}
    found = defaultdict(dict)
    for out, (op, _) in g.nodes.items():
        if op != "MUX":
            continue
        alternatives = []
        for sel, yes, no in g.mux(out):
            if yes not in q_position:
                continue
            r, b = q_position[yes]
            if abs(no) == 1 or abs(no) in g.unknown:
                table, inner, base = {}, (), no
            elif no in chains:
                prior, table, inner, base = chains[no]
                if b != prior or r in table:
                    continue
            else:
                continue
            alternatives.append((b, {**table, r: sel}, (*inner, out), base))
        if len(alternatives) != 1:
            continue
        b, table, inner, base = chains[out] = alternatives[0]
        if len(table) == len(rows):
            key = tuple(table[i] for i in range(len(rows)))
            found[key].setdefault(b, []).append((out, inner, base))
    result = []
    for controls, table in sorted(found.items()):
        if len(table) != len(rows[0]) or any(len(v) != 1 for v in table.values()):
            continue
        packed = tuple(table[i][0] for i in range(len(table)))
        roots, chains, bases = zip(*packed, strict=True)
        result.append(Port(roots, controls, chains, bases))
    return tuple(result)


def storage(g):
    """Detect row enable and hold by function, then align rows by driver identity."""
    group = defaultdict(list)
    for q, d in g.next.items():
        conditions = []
        gates = []
        while True:
            arms = [(s, a) for s, a, b in g.mux(d) if b == q and a != q]
            if len(arms) != 1:
                break
            conditions.append(arms[0][0])
            gates.append(abs(d))
            d = arms[0][1]
        if conditions:
            group[tuple(dict.fromkeys(conditions))].append((q, d, tuple(gates)))
    tables = defaultdict(list)
    singles = []
    for en, bits in group.items():
        if len(bits) < 4:
            continue
        data = tuple(a for _, a, _ in bits)
        if len(set(data)) != len(data):
            singles.append((en, bits))
            continue
        key = tuple(sorted(data))
        row = {a: (q, h) for q, a, h in bits}
        tables[key].append((en, [(row[a][0], a, row[a][1]) for a in key]))
    result = []

    def divided(candidates):
        if len(candidates) > 1:
            common = set.intersection(*(set(en) for en, _ in candidates))
            if not all(len(set(en) - common) == 1 for en, _ in candidates):
                yield from ([pair] for pair in candidates)
                return
        yield candidates

    families = [part for family in tables.values() for part in divided(family)]
    for candidates in (*families, *([(en, bits)] for en, bits in singles)):
        rows = tuple(tuple(q for q, _, _ in bits) for _, bits in candidates)
        gates = tuple(tuple(h for _, _, h in bits) for _, bits in candidates)
        data = tuple(a for _, a, _ in candidates[0][1])
        complete = tuple(en for en, _ in candidates)
        common = set.intersection(*(set(en) for en in complete)) if len(complete) > 1 else set()
        controls = tuple(next(v for v in en if v not in common) for en in complete)
        ports = _read_ports(g, rows) if len(rows) > 1 else ()
        result.append(Storage(controls, data, rows, gates, ports, complete))
    return tuple(result)


def cubes(g, controls):
    """Split signed conjuncts until their opposite literals meet across rows."""
    terms = [{s} for s in controls]
    for _ in range(max(1, len(g.nodes))):
        common = set.intersection(*terms)
        seen = set.union(*terms)
        updated = False
        for row in terms:
            candidates = []
            for pin in row - common:
                if -pin in seen:
                    continue
                op, args = g.nodes.get(abs(pin), (None, ()))
                if (pin > 0 and op == "AND") or (pin < 0 and op == "OR"):
                    candidates.append((pin, args))
            for pin, args in candidates:
                row.remove(pin)
                row.update(v if pin > 0 else -v for v in args)
                updated = True
        if not updated:
            break
    common = set.intersection(*terms)
    groups = [row - common for row in terms]
    variables = tuple(sorted({abs(pin) for row in groups for pin in row}))
    if not variables or any(
        len(row) != len(variables) or {abs(pin) for pin in row} != set(variables) for row in groups
    ):
        return None
    codes = tuple(sum((v in row) << i for i, v in enumerate(variables)) for row in groups)
    if len(set(codes)) != len(controls):
        return None
    return dict(
        address=variables,
        codes=codes,
        common=tuple(sorted(common)),
        uncovered=(1 << len(variables)) - len(controls),
    )


@dataclass(frozen=True)
class Carry:
    a: tuple
    b: tuple
    cin: int
    sum: tuple
    propagated: tuple
    carries: tuple
    mode: str


def carry_runs(g):
    """Match actual carry = (x XOR y) ? cin : x plus every observed sum bit."""
    xors = {tuple(sorted(args)): p for p, (kind, args) in g.nodes.items() if kind == "XOR"}
    stages = {}
    for p, (kind, args) in g.nodes.items():
        if kind != "MUX":
            continue
        x, c, sel = args
        op, ab = g.nodes.get(sel, (None, ()))
        if op != "XOR" or x not in ab:
            continue
        y = ab[1 - ab.index(x)]
        out = (-c) * sel if abs(c) == 1 else xors.get(tuple(sorted((c, sel))))
        if out is not None:
            stages[p] = (x, y, c, out, sel)
    runs = []
    used = {v[2] for v in stages.values()}
    for tail in sorted(stages.keys() - used):
        edges = []
        cursor = tail
        while cursor in stages:
            edges.append(cursor)
            cursor = stages[cursor][2]
        edges.reverse()
        if len(edges) < 3:
            continue
        a, b, _, sums, prop = map(list, zip(*(stages[p] for p in edges), strict=True))
        # An unused final carry is legitimately absent from a modulo sum.
        # Recover its XOR only if it is a unique, witnessed continuation.
        last = []
        for role, p, pin in g.fan(tail):
            if role != "gate" or g.nodes[p][0] != "XOR":
                continue
            operands = g.nodes[p][1]
            other = operands[1 - pin]
            op, xy = g.nodes.get(other, (None, ()))
            if op == "XOR" and operands[pin] == tail:
                last.append((p, other, xy))
        if len(last) == 1:
            out, more, xy = last[0]
            x, y = xy
            if len(set(v < 0 for v in a)) == 1 and (x < 0) != (a[0] < 0) and (y < 0) == (a[0] < 0):
                x, y = y, x
            a.append(x)
            b.append(y)
            sums.append(out)
            prop.append(more)
        if len(sums) < 4:
            continue
        if all(v < 0 for v in b) and cursor == 1:
            mode = "subtract"
        elif all(v > 0 for v in b) and cursor == -1:
            mode = "add"
        elif all(g.nodes.get(p, (None, ()))[0] == "XOR" and cursor in g.nodes[p][1] for p in b):
            mode = "shared-add-subtract"
        elif all(v > 0 for v in b):
            mode = "add-with-carry"
        elif all(v < 0 for v in b):
            mode = "subtract-with-inverted-borrow"
        else:
            mode = "signed-operands-with-carry"
        runs.append(Carry(tuple(a), tuple(b), cursor, tuple(sums), tuple(prop), tuple(edges), mode))
    return tuple(runs)


def _known(g, assigned):
    """Three-valued propagation. Two different undefined inputs are never equated."""
    result = {1: True, **assigned}

    def bit(v):
        value = result.get(abs(v))
        return None if value is None else value == (v > 0)

    for p, (op, args) in g.nodes.items():
        if p in assigned:
            continue
        values = tuple(bit(x) for x in args)
        if op == "MUX":
            x, y, s = values
            value = y if s is True else x if s is False else x if x == y else None
        elif op == "AND":
            value = False if False in values else None if None in values else True
        elif op == "OR":
            value = True if True in values else None if None in values else False
        else:
            value = None if None in values else values[0] != values[1]
        if value is not None:
            result[p] = value
    return result


def masked_missing(g, port, decode):
    """A missing row is safe only if all of its transitive outputs are masked.

    Propagate the missing code on the address atoms. At each use admit
    suppression only by an independently known controlling value. An X leaf
    in a gap is never a license to turn the addressed word into zero.
    """
    if not decode or decode["common"]:
        return None
    if not decode["uncovered"]:
        return True
    if decode["uncovered"] > 32 or len(decode["address"]) > 10:
        return None
    unused = set(range(1 << len(decode["address"]))) - set(decode["codes"])
    for code in sorted(unused):
        fixed = {p: bool(code >> i & 1) for i, p in enumerate(decode["address"])}
        known = _known(g, fixed)
        unknown = {
            abs(q) for q, d in zip(port.roots, port.defaults, strict=True) if abs(d) in g.unknown
        }
        for p, (op, args) in g.nodes.items():
            if p in unknown or p in known:
                continue
            if not any(abs(x) in unknown for x in args):
                continue
            if op == "MUX" and abs(args[2]) in known:
                s = known[abs(args[2])] == (args[2] > 0)
                if abs(args[int(s)]) not in unknown:
                    continue
            unknown.add(p)
        if any(abs(x) in unknown for x in (*g.outputs, *g.next.values())):
            return False
    return True
