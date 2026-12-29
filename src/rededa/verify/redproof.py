"""Proof-carrying binary miter between a reference and an extracted redstone DAG.

Each distinct mismatching output or D literal gets its own complete cone.
The only variable sharing at the interface is by named inputs and current Q.
No sample- or reachability-based assumptions are permitted. Learned clauses
are checked by resolution before a result is published and again on replay.
"""

from __future__ import annotations

from collections import Counter
import hashlib
import json
from math import isfinite
import os
from pathlib import Path
from random import Random
import tempfile
from time import monotonic

from .. import formal
from .gold import Reference, _PINS, decode
from .redproof_solver import CutProver, Prover, check_deadline, derive

FORMAT = "minechip/redproof-1"
METHOD = "minechip_redproof_v1"
SOLVER = "MineChip RedProof 1"
MASTER_VIEWS = frozenset(
    {
        "formal/redproof.json",
        "formal/redproof.trace",
        "formal/gold.json",
        "formal/gold.recipe.json",
        "formal/gold.assets.json",
        "formal/gold.sv",
        "formal/rtl/manifest.json",
        "formal/rtl/gold.sv",
    }
)


def _bytes(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(data):
    return hashlib.sha256(_bytes(data)).hexdigest()


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate key {key!r}")
        result[key] = value
    return result


def _read(source):
    if isinstance(source, (str, os.PathLike)):
        source = Path(source).read_bytes()
    if isinstance(source, (bytes, bytearray)):
        return json.loads(source, object_pairs_hook=_unique)
    return source


def _read_pair(gold, physical, top):
    data = _read(physical)
    if isinstance(data, formal.Extracted):
        data = dict(
            inputs=data.inputs,
            outputs=data.outputs,
            state=data.state,
            next=data.next_state,
            clock=data.clock,
            nodes=data.nodes,
            initial_state=data.initial_state,
        )
    p = formal._read_graph(data)
    positions = data.get("positions", {})
    if not isinstance(positions, dict):
        raise ValueError("expected physical positions keyed by node")
    ref = _read(gold)
    if isinstance(ref, Reference):
        g = ref
    else:
        if not isinstance(ref, dict):
            raise ValueError("invalid reference netlist")
        if "modules" in ref:
            modules = ref["modules"]
            if top is None and len(modules) == 1:
                top = next(iter(modules))
            if top not in modules:
                raise ValueError("reference top is missing or ambiguous")
            ref = modules[top]
        g = decode(ref, p.state.keys())
    formal._interfaces(g, p)
    return g, p, positions, top


class _Circuit:
    """Canonical signed literals; ±1 denote the two Boolean constants."""

    def __init__(self):
        self.nodes = [None, ("TRUE", ())]
        self.intern = {}
        self.sources = []
        self.free = []
        self.endpoints = []

    def source(self, kind):
        i = len(self.nodes)
        self.nodes.append((kind, ()))
        self.sources.append(i)
        return i

    def _gate(self, op, args):
        key = op, args
        if key not in self.intern:
            self.intern[key] = len(self.nodes)
            self.nodes.append(key)
        return self.intern[key]

    def _and(self, args):
        leaves = set(args)
        if -1 in leaves or any(-a in leaves for a in leaves):
            return -1
        leaves.discard(1)
        if not leaves:
            return 1
        if len(leaves) == 1:
            return next(iter(leaves))
        return self._gate("AND", tuple(sorted(leaves)))

    def _or(self, args):
        return -self._and(-a for a in args)

    def _xor(self, a, b):
        if a == b:
            return -1
        if a == -b:
            return 1
        if abs(a) == 1:
            return -b if a == 1 else b
        if abs(b) == 1:
            return -a if b == 1 else a
        z = self._gate("XOR", tuple(sorted((abs(a), abs(b)))))
        return -z if (a < 0) != (b < 0) else z

    def _mux(self, low, high, select):
        if low == high or select == -1:
            return low
        if select == 1:
            return high
        if low == -high:
            return self._xor(low, select)
        if select < 0:
            low, high, select = high, low, -select
        if low in (1, -1, select, -select) or high in (1, -1, select, -select):
            return self._or((self._and((low, -select)), self._and((high, select))))
        return self._gate("MUX", (low, high, select))

    def primitive(self, op, args):
        if op == "TRUE":
            return 1
        if op == "FALSE":
            return -1
        if op == "BUF":
            return args[0]
        if op == "NOT":
            return -args[0]
        if op in ("AND", "NAND", "ANDNOT"):
            v = self._and((args[0], -args[1]) if op == "ANDNOT" else args)
            return -v if op == "NAND" else v
        if op in ("OR", "NOR", "ORNOT"):
            v = self._or((args[0], -args[1]) if op == "ORNOT" else args)
            return -v if op == "NOR" else v
        if op in ("XOR", "XNOR"):
            v = args[0]
            for b in args[1:]:
                v = self._xor(v, b)
            return -v if op == "XNOR" else v
        if op in ("MUX", "NMUX"):
            v = self._mux(*args)
            return -v if op == "NMUX" else v
        if op in ("AOI3", "AOI4", "OAI3", "OAI4"):
            inner, outer = (self._and, self._or) if op.startswith("A") else (self._or, self._and)
            return -outer((inner(args[:2]), args[2] if len(args) == 3 else inner(args[2:])))
        raise ValueError(f"unsupported RedProof primitive {op!r}")

    def encode(self, g, p, positions, top, deadline):
        self.gold, self.physical, self.positions = g, p, positions
        ref = {"0": -1, "1": 1}
        red = {}
        for kind in ("inputs", "state"):
            for name, key in getattr(g, kind).items():
                if type(key) is not int or key <= 0 or key in ref:
                    raise ValueError("invalid reference source or multiple drivers")
                source = self.source(kind)
                ref[key] = red[getattr(p, kind)[name]] = source
        self.external = tuple(self.sources)

        def reference(key):
            if key in ("x", "z"):
                value = self.source("undef")
                self.free.append(value)
                return value
            if (type(key) is not int and key not in ("0", "1")) or key not in ref:
                raise ValueError(f"invalid reference input {key!r}")
            return ref[key]

        def physical(lit):
            return red[lit] if lit > 0 else -red[-lit]

        for index, (key, op, args) in enumerate(g.gates):
            if not index % 2048:
                check_deadline(deadline)
            if type(key) is not int or key <= 0 or key in ref:
                raise ValueError("invalid reference gate or multiple drivers")
            if op not in _PINS or len(args) != len(_PINS[op]):
                raise ValueError(f"invalid reference primitive {op!r}")
            ref[key] = self.primitive(op, [reference(k) for k in args])
        self.first_red = len(self.nodes)
        for i, key in enumerate(p.order):
            if not i % 2048:
                check_deadline(deadline)
            if key not in red:
                op, args = p.nodes[key]
                red[key] = self.primitive(op, [physical(k) for k in args])
        for kind in ("outputs", "next_state"):
            for name, key in getattr(g, kind).items():
                node = getattr(p, kind)[name]
                a, b = reference(key), physical(node)
                self.endpoints.append((kind, name, node, a, b, self._xor(a, b)))
        self.goals = tuple(dict.fromkeys(e[-1] for e in self.endpoints))
        return {
            "format": FORMAT,
            "method": METHOD,
            "solver": SOLVER,
            "top": top,
            "clock": p.clock,
            "scope": "single_clock_induction" if p.state else "combinational",
            "assumptions": ["settled binary levels", "extraction valid under the target PDK"]
            + (
                ["matching starting state", "one synchronous rising edge per step"]
                if p.state
                else []
            )
            + (["parked registers match explicit RTL initial values"] if p.initial_state else []),
            **({"initial_state": p.initial_state} if p.initial_state else {}),
            "physical_graph_sha256": _digest(
                [p.inputs, p.outputs, p.state, p.next_state, p.clock, p.nodes]
            ),
            "reference_sha256": _digest(
                [g.inputs, g.outputs, g.state, g.next_state, g.clock, g.gates]
            ),
            "miter_sha256": _digest([self.nodes, self.sources, self.endpoints]),
            "physical_nodes": len(p.nodes),
            "physical_ops": dict(Counter(op for op, _ in p.nodes.values())),
            "reference_gates": len(g.gates),
            "symbolic_variables": len(self.external),
            "data_bits": len(p.inputs),
            "state_bits": len(p.state),
            "output_bits": len(p.outputs),
            "checked_bits": len(self.endpoints),
            "undef_sources": len(self.free),
            "equations": len(self.intern),
            "distinct_goals": len(self.goals),
        }

    def candidates(self, local, deadline):
        """Use bit-parallel samples only to nominate pairs for exact proofs."""
        if not hasattr(self, "_samples"):
            # Only one branch of a wide decoder is enabled at a time. At
            # 256 addresses the original 512 samples exercise a typical
            # high data bit only once. Give such branches more chances to
            # differ, while bounding additional raw sample storage to 16 MiB.
            widest = max((len(row[1]) for row in self.nodes[1:]), default=0)
            width = 512
            if widest >= 128:
                capacity = (16 * 1024 * 1024 * 8) // len(self.nodes)
                width = max(width, min(32 * widest, 8192, capacity))
            mask = (1 << width) - 1
            rng = Random(123)
            values = [0]
            for i, (op, pins) in enumerate(self.nodes[1:], 1):
                if not i % 1024:
                    check_deadline(deadline)
                args = [values[abs(k)] ^ (mask if k < 0 else 0) for k in pins]
                if op == "TRUE":
                    value = mask
                elif op == "AND":
                    value = mask
                    for a in args:
                        value &= a
                elif op == "XOR":
                    value = args[0] ^ args[1]
                elif op == "MUX":
                    low, high, select = args
                    value = (low & ~select) | (high & select)
                else:
                    # Include both all-zero and all-one assignments.
                    value = (rng.getrandbits(width - 2) << 2) | 1
                values.append(value)
            self._samples = values
        mask = self._samples[1]  # signed-literal 1 is always TRUE
        reference = {}
        for i, var in local.items():
            value = self._samples[i]
            if value in (0, mask) or not self.nodes[i][1]:
                continue
            if i < self.first_red:
                reference.setdefault(value, var)
                reference.setdefault(value ^ mask, -var)
            elif value in reference:
                yield var, reference[value]

    def cone(self, goals, fixed=None, *, definitions=None):
        """Encode exactly the transitive fanin of an OR of goal literals."""
        pending = list(map(abs, goals))
        used = set()
        while pending:
            v = pending.pop()
            if v not in used:
                used.add(v)
                pending.extend(abs(x) for x in self.nodes[v][1])
        local = {v: i for i, v in enumerate(sorted(used), 1)}

        def lit(x):
            return local[x] if x > 0 else -local[-x]

        rows = []
        for index, z in local.items():
            op, pins = self.nodes[index]
            args = tuple(map(lit, pins))
            start = len(rows)
            if op == "TRUE":
                rows.append((z,))
            elif op == "AND":
                rows.extend((x, -z) for x in args)
                rows.append((z, *(-x for x in args)))
            elif op == "XOR":
                a, b = args
                rows.extend(((a, b, -z), (-a, -b, -z), (a, -b, z), (-a, b, z)))
            elif op == "MUX":
                a, b, s = args
                rows.extend(
                    ((s, -z, a), (s, z, -a), (-s, -z, b), (-s, z, -b), (a, b, -z), (-a, -b, z))
                )
            elif op not in ("inputs", "state", "undef"):
                raise ValueError(f"unencoded RedProof primitive {op}")
            if definitions is not None:
                definitions[z] = (args, range(start, len(rows)))
        if fixed is not None:
            for key, val in zip(self.external, fixed, strict=True):
                if key in local:
                    rows.append((local[key] if val == "1" else -local[key],))
        rows.append(tuple(dict.fromkeys(map(lit, goals))))
        return local, rows


class _Boolean:
    """Independent original-gate evaluator for replaying a counterexample."""

    And = staticmethod(lambda *a: all(a))
    Or = staticmethod(lambda *a: any(a))
    Not = staticmethod(lambda a: not a)
    Xor = staticmethod(lambda a, b: a != b)
    If = staticmethod(lambda s, a, b: a if s else b)
    BoolVal = staticmethod(bool)


def _witness(circuit, bits, goal):
    """Re-evaluate the raw RTL and physical gates, including all non-goal outputs."""
    if not isinstance(bits, str) or len(bits) != len(circuit.sources) or set(bits) - set("01"):
        raise ValueError("invalid RedProof witness")
    iterator = iter(b == "1" for b in bits)
    g, p = circuit.gold, circuit.physical
    ref, red = {"0": False, "1": True}, {}
    witness = {}
    for kind in ("inputs", "state"):
        witness[kind] = {}
        for name, key in getattr(g, kind).items():
            value = next(iterator)
            ref[key] = red[getattr(p, kind)[name]] = value
            witness[kind][name] = int(value)

    def reference(key):
        return next(iterator) if key in ("x", "z") else ref[key]

    def physical(lit):
        return red[lit] if lit > 0 else not red[-lit]

    for key, op, args in g.gates:
        ref[key] = formal._gold_gate(_Boolean, op, [reference(k) for k in args])
    for key in p.order:
        if key not in red:
            op, args = p.nodes[key]
            red[key] = formal._physical_gate(_Boolean, op, [physical(k) for k in args])
    rtl = {"outputs": {}, "next_state": {}}
    implementation = {"outputs": {}, "next_state": {}}
    mismatches = []
    varying = []
    matched = False
    for kind, name, node, a, _, diff in circuit.endpoints:
        expected = int(reference(getattr(g, kind)[name]))
        actual = int(physical(node))
        rtl[kind][name] = expected
        implementation[kind][name] = actual
        varying.append(-a if expected else a)
        if expected != actual:
            matched |= diff == goal
            mismatches.append(
                dict(endpoint=kind, name=name, rtl=expected, physical=actual, node=node)
            )
    if not matched:
        raise ValueError("RedProof witness did not falsify the requested endpoint")
    witness.update(
        rtl=rtl,
        physical=implementation,
        mismatches=mismatches,
        trace=formal._trace(p, mismatches, lambda i: int(physical(i)), circuit.positions),
    )
    return witness, varying


def _query(circuit, goals, fixed, deadline, emit, *, lemmas=False):
    definitions = {} if lemmas and fixed is None and len(goals) == 1 else None
    local, clauses = circuit.cone(goals, fixed, definitions=definitions)
    if definitions is not None and len(clauses) >= 800:
        cuts = CutProver(clauses, definitions, deadline, emit)
        if cuts.prove(local[abs(goals[0])], circuit.candidates(local, deadline)):
            return None
    result = Prover(len(local), clauses, deadline, emit).solve()
    if result is None:
        return None
    return "".join(
        "1" if key in local and result[local[key]] > 0 else "0" for key in circuit.sources
    )


def _guard_query(circuit, goal, deadline):
    """Check a guard's resolution chain in memory before reporting UNSAT."""
    local, rows = circuit.cone((goal,))
    checked = rows.copy()
    empty = False

    def emit(step):
        nonlocal empty
        if step[0] == "empty":
            empty = not checked[step[1]]
        else:
            checked.append(derive(checked, step, deadline=deadline))

    model = Prover(len(local), rows, deadline, emit).solve()
    check_deadline(deadline)
    if model is None:
        return "unsat" if empty else "unknown"
    if (
        empty
        or len(model) != 2 * len(local) + 1
        or any(
            type(model[i]) is not int or model[i] not in (-1, 1) or model[-i] != -model[i]
            for i in range(1, len(local) + 1)
        )
    ):
        return "unknown"
    return "sat" if all(any(model[lit] > 0 for lit in row) for row in rows) else "unknown"


def guards(nodes, tests, *, timeout_ms=10000):
    """Test reachability of signed frontend literals for unrestricted I and Q."""
    if type(timeout_ms) is not int or timeout_ms <= 0:
        raise ValueError("expected a positive integer RedProof time budget")
    if 1 not in nodes or nodes[1][0] != "TRUE" or nodes[1][1]:
        raise ValueError("guard graph needs literal 1 as the true constant")
    deadline = monotonic() + timeout_ms / 1000
    circuit = _Circuit()
    terms = {}
    tests = tuple(tests)
    results = []
    cache = {}

    def resolve(lit):
        if type(lit) is not int or not lit or abs(lit) not in terms:
            raise ValueError("invalid RedProof guard input")
        return terms[lit] if lit > 0 else -terms[-lit]

    try:
        for key, (op, args) in nodes.items():
            if type(key) is not int or key <= 0:
                raise ValueError("invalid RedProof guard node")
            if not key % 1024:
                check_deadline(deadline)
            if op == "IN":
                terms[key] = circuit.source("inputs")
            elif op == "TRUE" and key == 1 and not args:
                terms[key] = 1
            elif op in ("OR", "XOR", "AND") and args:
                terms[key] = circuit.primitive(op, list(map(resolve, args)))
            else:
                raise ValueError("unexpected RedProof guard primitive")
        for test in tests:
            check_deadline(deadline)
            goal = resolve(test)
            if goal not in cache:
                cache[goal] = _guard_query(circuit, goal, deadline)
            results.append(cache[goal])
    except TimeoutError:
        results.extend(["unknown"] * (len(tests) - len(results)))
    return results


def _run(circuit, metadata, trace, deadline, *, lemmas=False):
    def emit(row):
        trace.write(_bytes(row) + b"\n")

    emit([FORMAT, metadata["miter_sha256"]])
    for goal in circuit.goals:
        check_deadline(deadline)
        emit(["goal", goal])
        bits = _query(circuit, [goal], None, deadline, emit, lemmas=lemmas)
        if bits is not None:
            _, varying = _witness(circuit, bits, goal)
            emit(["witness", bits])
            if circuit.free:
                # Regenerate the reference with identical I/Q and independent
                # X/Z choices. A binary counterexample requires a unique result.
                fixed = bits[: len(circuit.external)]
                if _query(circuit, varying, fixed, deadline, emit) is not None:
                    raise ValueError("reference X/Z affects a compared bit")
            return


def _record(trace, deadline):
    check_deadline(deadline)
    line = trace.readline(8 * 1024 * 1024)
    if not line.endswith(b"\n"):
        raise ValueError("missing or oversized RedProof trace record")
    row = json.loads(line)
    if type(row) is not list or not row:
        raise ValueError("invalid RedProof trace record")
    return row


def _check_cone(circuit, goals, fixed, trace, deadline):
    _, rows = circuit.cone(goals, fixed)
    original = len(rows)
    while True:
        row = _record(trace, deadline)
        if row[0] == "empty":
            if (
                len(row) != 2
                or type(row[1]) is not int
                or not 0 <= row[1] < len(rows)
                or rows[row[1]]
            ):
                raise ValueError("RedProof did not derive an empty clause")
            return None, len(rows) - original
        if row[0] == "witness" and len(row) == 2 and fixed is None and isinstance(row[1], str):
            return row[1], len(rows) - original
        rows.append(derive(rows, row, deadline=deadline))


def _check(circuit, metadata, trace, deadline):
    """Verify only the proof claims. Does not instantiate the SAT searcher."""
    if _record(trace, deadline) != [FORMAT, metadata["miter_sha256"]]:
        raise ValueError("RedProof miter binding differs")
    result = {}
    steps = 0
    for goal in circuit.goals:
        marker = _record(trace, deadline)
        if marker != ["goal", goal] or type(marker[1]) is not int:
            raise ValueError("RedProof goal sequence differs")
        bits, count = _check_cone(circuit, [goal], None, trace, deadline)
        steps += count
        if bits is not None:
            witness, varying = _witness(circuit, bits, goal)
            if circuit.free:
                _, count = _check_cone(
                    circuit, varying, bits[: len(circuit.external)], trace, deadline
                )
                steps += count
            result.update(status="COUNTEREXAMPLE", counterexample=witness, partitions=[])
            break
    else:
        result.update(
            status="PROVED",
            partitions=[{"first": 0, "count": metadata["checked_bits"], "result": "unsat"}],
        )
    if trace.read(1):
        raise ValueError("trailing RedProof evidence")
    trace.seek(0)
    result.update(
        resolution_steps=steps, evidence_sha256=hashlib.file_digest(trace, "sha256").hexdigest()
    )
    check_deadline(deadline)
    return result


def _start(start, timeout_ms, gold, physical, top):
    if type(timeout_ms) is not int or timeout_ms <= 0:
        raise ValueError("expected a positive integer RedProof time budget")
    deadline = start + timeout_ms / 1000
    circuit = _Circuit()
    metadata = circuit.encode(*_read_pair(gold, physical, top), deadline)
    check_deadline(deadline)
    return circuit, metadata, deadline


def _dump(path, data):
    with tempfile.TemporaryDirectory(dir=path.parent) as temp:
        target = Path(temp) / path.name
        target.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8", newline="\n"
        )
        target.replace(path)


def prove(gold, physical, out, *, top=None, timeout_ms=60000, lemmas=False):
    """Prove an already decoded reference or an archived gold.json.

    Physical input may be a graph dict, physical.json or formal.Extracted.
    The caller owns the evidence directory. UNKNOWN is never a pass.
    With lemmas=True, try certifying internal equivalences on large cones.
    The resolution format and verifier are identical for both searches.
    """
    start = monotonic()
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    for name in ("redproof.json", "redproof.trace", "counterexample.json"):
        (out / name).unlink(missing_ok=True)
    report = dict(status="UNKNOWN", format=FORMAT, top=top, method=METHOD, solver=SOLVER)
    try:
        circuit, metadata, deadline = _start(start, timeout_ms, gold, physical, top)
        report.update(metadata)
        with tempfile.TemporaryDirectory(dir=out) as temp:
            path = Path(temp) / "redproof.trace"
            with path.open("w+b") as trace:
                _run(circuit, metadata, trace, deadline, lemmas=lemmas)
                trace.seek(0)
                result = _check(circuit, metadata, trace, deadline)
            path.replace(out / path.name)
        if "counterexample" in result:
            _dump(out / "counterexample.json", result["counterexample"])
        report.update(result)
    except (
        OSError,
        ValueError,
        TypeError,
        IndexError,
        KeyError,
        OverflowError,
        AttributeError,
        StopIteration,
        RecursionError,
    ) as exc:
        report.update(status="UNKNOWN", reason=f"{type(exc).__name__}: {exc}")
    report["elapsed_ms"] = round((monotonic() - start) * 1000, 3)
    _dump(out / "redproof.json", report)
    return report


def replay(gold, physical, out, *, top=None, timeout_ms=60000):
    """Rebuild the cone queries and verify all resolution steps or the witness.

    Missing, stale, inconclusive or altered evidence raises ValueError.
    """
    start = monotonic()
    out = Path(out)
    try:
        for name in ("redproof.json", "redproof.trace", "counterexample.json"):
            if (out / name).is_symlink():
                raise ValueError(f"redirected RedProof artifact {name}")
        circuit, metadata, deadline = _start(start, timeout_ms, gold, physical, top)
        report = _read(out / "redproof.json")
        if not isinstance(report, dict) or report.get("status") not in ("PROVED", "COUNTEREXAMPLE"):
            raise ValueError("RedProof evidence is incomplete")
        elapsed = report.get("elapsed_ms")
        if type(elapsed) not in (int, float) or not isfinite(elapsed) or elapsed < 0:
            raise ValueError("invalid RedProof elapsed time")
        with (out / "redproof.trace").open("rb") as trace:
            checked = _check(circuit, metadata, trace, deadline)
        if "counterexample" in checked:
            if _bytes(_read(out / "counterexample.json")) != _bytes(checked["counterexample"]):
                raise ValueError("RedProof counterexample differs")
        elif (out / "counterexample.json").exists():
            raise ValueError("unexpected counterexample alongside a proof")
        # The timestamp is informational. All other fields are rederived.
        if _bytes({k: v for k, v in report.items() if k != "elapsed_ms"}) != _bytes(
            {**metadata, **checked}
        ):
            raise ValueError("RedProof summary or graph binding differs")
        check_deadline(deadline)
        return report
    except (
        OSError,
        TypeError,
        IndexError,
        KeyError,
        AttributeError,
        OverflowError,
        StopIteration,
        RecursionError,
    ) as exc:
        raise ValueError(f"RedProof replay failed: {exc}") from exc
