"""Two-valued combinational and inductive next-state equivalence.

The only information used from the implementation is an extracted, directed
logic graph and its port correspondence. Gold is independently elaborated.
An inconclusive check, including a missing tool or malformed cone, never passes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
from array import array
from collections import Counter, deque
from dataclasses import dataclass, field as data_field
from graphlib import TopologicalSorter
from math import isfinite
from pathlib import Path

from .gold import SELF_ENGINE, elaborate

PROOF_ENGINES = ("yosys-z3", "redproof", "redproof-native")


def engine_for(proof, requested=None):
    """Resolve the saved proof format before touching an engine-specific runtime."""
    from .redproof import METHOD

    method = proof.get("method", "independent_yosys_z3_miter")
    if method not in ("independent_yosys_z3_miter", METHOD):
        raise ValueError(f"unsupported proof method {method!r}")
    if method == METHOD and proof.get("reference_engine") == SELF_ENGINE:
        actual = "redproof-native"
    elif "reference_engine" in proof:
        raise ValueError("unknown or inconsistent proof reference engine")
    else:
        actual = "redproof" if method == METHOD else "yosys-z3"
    if proof.get("proof_engine", actual) != actual:
        raise ValueError("proof engine disagrees with proof method")
    if requested is not None and requested != actual:
        raise ValueError(
            f"proof engine differs: requested {requested}, found {actual}. "
            "Choose a fresh --out for a different engine."
        )
    return actual


# Physical graph format: node IDs start at 1, negative fan-ins invert.
_ARITY = {"IN": 0, "STATE": 0, "FALSE": 0, "TRUE": 0, "BUF": 1, "NOT": 1, "MUX": 3}
_REDUCTIONS = {"AND", "OR", "XOR", "NAND", "NOR", "XNOR"}


@dataclass
class Extracted:
    inputs: dict[str, int]
    outputs: dict[str, int]
    state: dict[str, int]
    next_state: dict[str, int]
    clock: str | None
    nodes: dict[int, tuple[str, tuple[int, ...]]]
    order: tuple[int, ...]
    initial_state: dict[str, int] = data_field(default_factory=dict)


def _conductor_order(nodes):
    """Preserve layer order without one graph object per wiring repeater.

    The block extractor normally emits dense 1..n IDs, each after its
    inputs. Most wire nodes have exactly one successor. Only real fanouts
    need a list. The FIFO order and duplicate arcs match the legacy
    TopologicalSorter, including its order within a single ready batch.
    """
    count = array("I", [0]) * (len(nodes) + 1)
    next_node = [None] * len(count)
    ready = []
    for node, (_, args) in nodes.items():
        count[node] = len(args)
        if not args:
            ready.append(node)
        for pin in args:
            source = abs(pin)
            old = next_node[source]
            if old is None:
                next_node[source] = node
            elif type(old) is int:
                next_node[source] = [old, node]
            else:
                old.append(node)
    for node in ready:
        outgoing = next_node[node]
        if outgoing is None:
            continue
        for target in (outgoing,) if type(outgoing) is int else outgoing:
            count[target] -= 1
            if not count[target]:
                ready.append(target)
    if len(ready) != len(nodes):
        raise ValueError("incomplete physical DAG order")
    return tuple(ready)


def _read_graph(data):
    if not isinstance(data, dict):
        raise TypeError("physical graph must be a mapping")
    if not isinstance(data.get("nodes"), dict):
        raise TypeError("physical nodes must be a mapping")
    nodes = {}
    dense = True
    for key, (op, args) in data["nodes"].items():
        if isinstance(key, str) and key.isascii() and key.isdigit():
            key = int(key)
        if type(key) != int or key <= 0 or key in nodes:
            raise ValueError(f"invalid or duplicated physical node ID {key!r}")
        if not isinstance(args, (list, tuple)) or any(type(v) != int or not v for v in args):
            raise ValueError(f"invalid fan-ins at node {key}")
        if not isinstance(op, str):
            raise TypeError(f"invalid primitive type at node {key}")
        if op in _REDUCTIONS:
            if not args:
                raise ValueError(f"floating physical node {key}")
        elif op not in _ARITY or len(args) != _ARITY[op]:
            raise ValueError(f"unknown physical primitive or invalid arity at node {key}: {op!r}")
        if dense and (key != len(nodes) + 1 or any(abs(v) >= key for v in args)):
            dense = False
        nodes[key] = (op, tuple(args))
    if dense:
        order = _conductor_order(nodes)
    else:
        dag = TopologicalSorter()
        for key, (_, args) in nodes.items():
            dag.add(key, *map(abs, args))
        order = tuple(dag.static_order())
        dangling = set(order) - nodes.keys()
        if dangling:
            raise ValueError(f"missing physical drivers {sorted(dangling)[:10]}")

    def pins(section, role=None):
        mapping = data.get(section, {})
        if not isinstance(mapping, dict):
            raise TypeError(f"expected dictionary of {section}")
        for name, node in mapping.items():
            if not isinstance(name, str) or not name or type(node) != int or abs(node) not in nodes:
                raise ValueError(f"invalid physical {section} pin {name!r} = {node!r}")
            if role and (node < 0 or nodes[node][0] != role):
                raise ValueError(f"physical pin {name!r} must bind a positive {role} node")
        if role:
            leaves = {k for k, (op, _) in nodes.items() if op == role}
            if len(leaves) != len(mapping) or set(mapping.values()) != leaves:
                raise ValueError(f"aliased or unbound {role} nodes")
        return mapping

    p = Extracted(
        pins("inputs", "IN"),
        pins("outputs"),
        pins("state", "STATE"),
        pins("next"),
        data.get("clock"),
        nodes,
        order,
        data.get("initial_state", {}),
    )
    if (
        not isinstance(p.initial_state, dict)
        or p.initial_state.keys() - p.state.keys()
        or any(type(bit) is not int or bit not in (0, 1) for bit in p.initial_state.values())
    ):
        raise ValueError("invalid physical initial register state")
    if p.state.keys() != p.next_state.keys():
        raise ValueError("each physical state bit needs exactly one next-state endpoint")
    if not p.outputs:
        raise ValueError("no observable physical output")
    if p.clock is not None and (not isinstance(p.clock, str) or not p.clock):
        raise ValueError("invalid physical clock name")
    if p.inputs.keys() & (p.outputs.keys() | p.state.keys()):
        raise ValueError("physical data input name is also an output or state endpoint")
    if (
        bool(p.state) != bool(p.clock)
        or p.clock in p.inputs
        or p.clock in p.outputs
        or p.clock in p.state
    ):
        raise ValueError("expected one separate clock for a stateful implementation")
    return p


def _interfaces(gold, phy):
    if gold.initial_state != phy.initial_state:
        raise ValueError("RTL and physical initial register states differ")
    if gold.clock != phy.clock:
        raise ValueError(f"clock mismatch: RTL {gold.clock!r}, physical {phy.clock!r}")
    for section in ["inputs", "outputs", "state", "next_state"]:
        a, b = getattr(gold, section).keys(), getattr(phy, section).keys()
        if a != b:
            raise ValueError(
                f"{section} mismatch, missing {sorted(a - b)[:10]}, extra {sorted(b - a)[:10]}"
            )


def _gold_gate(z, op, args):
    if op == "AND":
        return z.And(*args)
    if op == "OR":
        return z.Or(*args)
    if op == "XOR":
        return args[0] != args[1]
    if op == "XNOR":
        return args[0] == args[1]
    if op == "NOT":
        return z.Not(args[0])
    if op == "BUF":
        return args[0]
    if op == "NAND":
        return z.Not(z.And(*args))
    if op == "NOR":
        return z.Not(z.Or(*args))
    if op == "ANDNOT":
        return z.And(args[0], z.Not(args[1]))
    if op == "ORNOT":
        return z.Or(args[0], z.Not(args[1]))
    if op in ("MUX", "NMUX"):
        result = z.If(args[2], args[1], args[0])
        return result if op == "MUX" else z.Not(result)
    if op in ("AOI3", "OAI3", "AOI4", "OAI4"):
        inner, outer = (z.And, z.Or) if op.startswith("A") else (z.Or, z.And)
        return z.Not(outer(inner(*args[:2]), args[2] if len(args) == 3 else inner(*args[2:])))
    raise ValueError(f"unmodeled reference operation {op!r}")


def _physical_gate(z, op, args):
    if op == "TRUE":
        return z.BoolVal(True)
    if op == "FALSE":
        return z.BoolVal(False)
    if op == "BUF":
        return args[0]
    if op == "NOT":
        return z.Not(args[0])
    if op == "MUX":
        a, b, s = args
        return z.Or(z.And(a, z.Not(s)), z.And(b, s))
    if op in ("AND", "NAND"):
        value = z.And(*args) if len(args) > 1 else args[0]
    elif op in ("OR", "NOR"):
        value = z.Or(*args) if len(args) > 1 else args[0]
    elif op in ("XOR", "XNOR"):
        value = args[0]
        for other in args[1:]:
            value = z.Xor(value, other)
    else:
        raise ValueError(f"unmodeled physical operation {op!r}")
    return z.Not(value) if op in ("NAND", "NOR", "XNOR") else value


def _dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


def _comment(s):
    return str(s).encode("ascii", "backslashreplace").decode().replace("\n", " ").replace("\r", " ")


def _trace(p, diff, value, positions, limit=192):
    """A bounded, value-sensitive physical fan-in trace, not a guessed repair."""
    leaves = {v: k for k, v in {**p.inputs, **p.state}.items()}
    todo = deque(d["node"] for d in diff)
    visited = set()
    path = []
    while todo and len(path) < limit:
        n = abs(todo.popleft())
        if n in visited:
            continue
        visited.add(n)
        op, fans = p.nodes[n]
        # For a short-circuited product or sum, only show the controlling
        # literals. Otherwise all fan-ins matter, including XOR and the MUX S.
        if op in ("OR", "NOR"):
            fans = [x for x in fans if value(x)] or fans
        elif op in ("AND", "NAND"):
            fans = [x for x in fans if not value(x)] or fans
        elif op == "MUX":
            fans = [fans[2], fans[value(fans[2])]]
        entry = {"node": n, "value": value(n), "op": op, "drivers": list(fans)}
        if n in leaves:
            entry["name"] = leaves[n]
        pos = positions.get(n, positions.get(str(n)))
        if pos is not None:
            entry["position"] = pos
        path.append(entry)
        todo.extend(fans)
    return {"nodes": path, "truncated": any(abs(x) not in visited for x in todo)}


def _miter(z, g, p, out, report, timeout_ms, partition_bits, positions):
    # Every non-primary name has a unique defining equality; there is no extra
    # constraint on data or Q. This is a total function, not a partial relation.
    expr = []
    comments = ["; Independent RTL vs extracted redstone. SAT means mismatch."]
    inputs = {k: z.Bool(f"in_{i}") for i, k in enumerate(g.inputs)}
    state = {k: z.Bool(f"q_{i}") for i, k in enumerate(g.state)}
    for key, val in [*inputs.items(), *state.items()]:
        comments.append(f"; {val} = {_comment(key)}")

    def bind(key, term):
        if z.is_const(term) or (z.is_not(term) and z.is_const(term.arg(0))):
            return term
        if z.is_not(term) and z.is_not(term.arg(0)):
            return term.arg(0).arg(0)
        v = z.Bool(key)
        expr.append(v == term)
        return v

    gold = {g.inputs[k]: v for k, v in inputs.items()}
    gold.update({g.state[k]: v for k, v in state.items()})
    gold["0"], gold["1"] = z.BoolVal(False), z.BoolVal(True)
    free = []

    def ref(bit):
        if bit in ("x", "z"):
            # Each unknown is independent. UNSAT remains sound if a synthesized
            # don't-care occurs only on an unreachable branch of a memory mux.
            free.append(z.Bool(f"undef_{len(free)}"))
            return free[-1]
        return gold[bit]

    for net, kind, pins in g.gates:
        term = _gold_gate(z, kind, [ref(k) for k in pins])
        gold[net] = bind(f"rtl_{net}", term)

    phys = {p.inputs[k]: v for k, v in inputs.items()}
    phys.update({p.state[k]: v for k, v in state.items()})

    def pin(lit):
        return phys[lit] if lit > 0 else z.Not(phys[-lit])

    for key in p.order:
        if key in phys:
            continue
        op, nets = p.nodes[key]
        term = _physical_gate(z, op, [pin(n) for n in nets])
        phys[key] = bind(f"red_{key}", term)

    endpoints = []
    bad = []
    for kind in ("outputs", "next_state"):
        for name, bit in getattr(g, kind).items():
            node = getattr(p, kind)[name]
            a, b = ref(bit), pin(node)
            mismatch = z.Bool(f"diff_{len(bad)}")
            expr.append(mismatch == (a != b))
            comments.append(
                f"; {mismatch} = {_comment(kind)} {_comment(name)} (RTL {bit}, redstone {node})"
            )
            endpoints.append((kind, name, node, a, b))
            bad.append(mismatch)
    report.update(
        symbolic_variables=len(inputs) + len(state),
        undef_sources=len(free),
        checked_bits=len(bad),
        equations=len(expr),
        partitions=[],
    )
    s = z.SolverFor("QF_FD")
    s.add(*expr)
    # Export the complete, assumption-free query before incremental proving.
    # The file contains no previously proved lemmas or external dependencies.
    whole = z.Or(*bad)
    replay = z.Solver()
    replay.add(*expr, whole)
    body = "\n".join(comments) + "\n" + replay.to_smt2()
    (out / "proof.smt2").write_text(body, encoding="utf8", newline="\n")
    report["miter_sha256"] = hashlib.sha256(body.encode()).hexdigest()
    start = time.perf_counter()
    deadline = start + timeout_ms / 1000

    def query(assumption):
        budget = int((deadline - time.perf_counter()) * 1000)
        if budget <= 0:
            raise TimeoutError("SAT time budget exhausted")
        s.set(timeout=budget)
        result = s.check(assumption)
        if result == z.unknown:
            raise TimeoutError(f"SAT inconclusive: {s.reason_unknown()}")
        return result

    try:
        width = partition_bits or len(bad)
        for i in range(0, len(bad), width):
            group = bad[i : i + width]
            check = z.Or(*group)
            then = time.perf_counter()
            ans = query(check)
            report["partitions"].append(
                {
                    "first": i,
                    "count": len(group),
                    "result": str(ans),
                    "time_ms": round((time.perf_counter() - then) * 1000, 3),
                }
            )
            if ans == z.unsat:
                # Each negated group was derived from the unconstrained graph;
                # sharing it across later groups cannot hide a counterexample.
                if i + width < len(bad):
                    s.add(z.Not(check))
                continue
            model = s.model()

            def val(e, model=model):
                return int(z.is_true(model.eval(e, model_completion=True)))

            values = {k: val(v) for k, v in inputs.items()}
            current = {k: val(v) for k, v in state.items()}
            fixed = [v == bool(val(v)) for v in (*inputs.values(), *state.values())]
            if free:
                varying = z.Or(*[a != bool(val(a)) for _, _, _, a, _ in endpoints])
                if query(z.And(*fixed, varying)) != z.unsat:
                    raise ValueError(
                        "reference X/Z affects a compared bit; no binary counterexample claimed"
                    )
            observed = {"outputs": {}, "next_state": {}}
            expected = {"outputs": {}, "next_state": {}}
            diff = []
            for kind, name, node, a, b in endpoints:
                left, right = val(a), val(b)
                expected[kind][name] = left
                observed[kind][name] = right
                if left != right:
                    diff.append(
                        {
                            "endpoint": kind,
                            "name": name,
                            "rtl": left,
                            "physical": right,
                            "node": node,
                        }
                    )
            if not diff:
                raise ValueError("inconsistent SAT model")
            cex = {
                "inputs": values,
                "state": current,
                "rtl": expected,
                "physical": observed,
                "mismatches": diff,
                "trace": _trace(p, diff, lambda lit: val(pin(lit)), positions),
            }
            report.update(status="COUNTEREXAMPLE", counterexample=cex)
            _dump(out / "counterexample.json", cex)
            replay.add(*fixed)
            (out / "counterexample.smt2").write_text(
                "\n".join(comments) + "\n" + replay.to_smt2(), encoding="utf8"
            )
            return
        report["status"] = "PROVED"
    finally:
        report["solver_ms"] = round((time.perf_counter() - start) * 1000, 3)


def compact_cuts(core, state_bits):
    """Keep proof search stable when a small route change renumbers a large ALU.

    CutProver only proposes internal equalities. Both directions still
    require resolution from the original clauses, with normal replay.
    """
    return state_bits >= 128 and isinstance(core, dict) and (
        core.get("mapper") == "compact" or core.get("schedule") == "compact"
    )


def prove(
    path,
    top: str,
    physical: dict,
    out: Path,
    *,
    timeout_ms=60000,
    partition_bits=8,
    parameters=None,
    include_dirs=(),
    defines=(),
    yosys_timeout_s=120,
    proof_engine="redproof-native",
    cut_lemmas=False,
):
    """Prove all output and D bits for arbitrary data and matching state.

    The solver time budget covers all partitions together. Elaboration is
    independently bounded. The caller owns the output directory and is
    responsible for checking for status == "PROVED" before publishing.
    """
    start = time.perf_counter()
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    report = {
        "status": "UNKNOWN",
        "top": top,
        "method": "independent_yosys_z3_miter",
        "timeout_ms": timeout_ms,
        "partition_bits": partition_bits,
    }
    # Do not leave a stale witness or success record on a failing rerun.
    for filename in (
        "proof.smt2",
        "counterexample.json",
        "counterexample.smt2",
        "equivalence.json",
        "redproof.json",
        "redproof.trace",
        "gold.recipe.json",
        "gold.ys",
        "gold.log",
    ):
        (out / filename).unlink(missing_ok=True)
    try:
        if proof_engine in ("redproof", "redproof-native"):
            from .. import redproof

            report.update(method=redproof.METHOD, proof_engine=proof_engine)
            if proof_engine == "redproof-native":
                report["reference_engine"] = SELF_ENGINE
            solver_name = redproof.SOLVER
        elif proof_engine == "yosys-z3":
            import z3 as z

            solver_name = "Z3 " + z.get_version_string()
        else:
            raise ValueError(f"unknown proof engine {proof_engine!r}")

        if (
            type(timeout_ms) != int
            or timeout_ms <= 0
            or type(partition_bits) != int
            or partition_bits < 0
        ):
            raise ValueError("expected positive solver budget and nonnegative partition size")
        p = _read_graph(physical)
        positions = physical.get("positions", {})
        if not isinstance(positions, dict):
            raise TypeError("expected a dictionary of physical positions")
        graph_digest = hashlib.sha256(
            json.dumps(
                [p.inputs, p.outputs, p.state, p.next_state, p.clock, p.nodes],
                sort_keys=True,
                separators=(",", ":"),
            ).encode()
        ).hexdigest()
        report.update(
            physical_graph_sha256=graph_digest,
            physical_nodes=len(p.nodes),
            physical_ops=dict(Counter(op for op, _ in p.nodes.values())),
            data_bits=len(p.inputs),
            output_bits=len(p.outputs),
            state_bits=len(p.state),
            clock=p.clock,
            solver=solver_name,
            scope="single_clock_induction" if p.state else "combinational",
            assumptions=[
                "settled binary levels",
                "extraction valid under the target PDK",
            ]
            + (
                ["matching starting state", "one synchronous rising edge per step"]
                if p.state
                else []
            ),
        )
        g = elaborate(
            path,
            top,
            p.state.keys(),
            out,
            parameters=parameters,
            include_dirs=include_dirs,
            defines=defines,
            timeout_s=yosys_timeout_s,
            proof_engine=proof_engine,
        )
        report.update(
            reference=g.tool,
            state_aliases=g.alias_matches,
            rtl_sha256=g.source_digest,
            source_manifest_sha256=hashlib.sha256(
                (out / "rtl" / "manifest.json").read_bytes()
            ).hexdigest(),
            reference_gates=len(g.gates),
            reference_json_sha256=hashlib.sha256((out / "gold.json").read_bytes()).hexdigest(),
        )
        _interfaces(g, p)
        if proof_engine in ("redproof", "redproof-native"):
            del p
            # A ROM decoder has many common cones between the composed
            # RTL and the extracted mask. Each proposed lemma still needs
            # a resolution certificate replayable without the searcher.
            use_cuts = cut_lemmas or (out.parent / "phase" / "core.sv").is_file() or (
                out.parent / "firmware" / "factory.sv"
            ).is_file()
            result = redproof.prove(g, physical, out, top=top, timeout_ms=timeout_ms, lemmas=use_cuts)
            report.update(result)
            report.update(
                solver_ms=result["elapsed_ms"],
                reference_recipe_sha256=hashlib.sha256(
                    (out / "gold.recipe.json").read_bytes()
                ).hexdigest(),
            )
        else:
            _miter(z, g, p, out, report, timeout_ms, partition_bits, positions)
    except (
        ImportError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OverflowError,
        subprocess.SubprocessError,
    ) as err:
        report.update(status="UNKNOWN", reason=f"{type(err).__name__}: {err}")
    except Exception as err:
        # C++ solver exceptions are backend-specific. Never misreport a pass.
        if not type(err).__module__.startswith("z3"):
            raise
        report.update(status="UNKNOWN", reason=f"{type(err).__name__}: {err}")
    report["elapsed_ms"] = round((time.perf_counter() - start) * 1000, 3)
    _dump(out / "equivalence.json", report)
    return report


def replay_redproof(
    folder, physical, proof, sources, *, parameters=None, defines=(), timeout_ms=60000
):
    """Rebuild a staged reference and check its resolution proof, without Z3.

    The caller verifies the ordered raw-source archive and supplies trusted,
    already staged sources, or its own validated single-file memory model.
    No compilation path is taken from an archived recipe.
    """
    from .. import gold, redproof

    folder = Path(folder)
    top = proof["top"]
    elapsed = proof.get("elapsed_ms")
    if (
        type(proof.get("timeout_ms")) is not int
        or proof["timeout_ms"] <= 0
        or type(proof.get("partition_bits")) is not int
        or proof["partition_bits"] < 0
        or type(elapsed) not in (int, float)
        or not isfinite(elapsed)
        or elapsed < 0
    ):
        raise ValueError("invalid RedProof time or partition settings")
    for name in ("proof.smt2", "counterexample.smt2", "gold.ys"):
        if (folder / name).exists() or (folder / name).is_symlink():
            raise ValueError(f"mixed RedProof and legacy evidence: {name}")
    for path, field in (
        ("rtl/manifest.json", "source_manifest_sha256"),
        ("gold.recipe.json", "reference_recipe_sha256"),
        ("gold.json", "reference_json_sha256"),
        ("redproof.trace", "evidence_sha256"),
    ):
        name = folder / path
        if not name.resolve().is_relative_to(folder.resolve()) or name.is_symlink():
            raise ValueError(f"unsafe RedProof artifact {path}")
        with name.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != proof.get(field):
                raise ValueError(f"RedProof {path} digest differs")
    manifest = redproof._read(folder / "rtl" / "manifest.json")
    assets = folder / "gold.assets.json"
    if (
        assets.is_symlink()
        or manifest.get("format") != "rededa/rtl-1"
        or not isinstance(manifest.get("images"), list)
        or redproof._bytes(manifest["images"]) != redproof._bytes(redproof._read(assets))
    ):
        raise ValueError("RedProof reference asset list differs from the archived RTL")
    engine = engine_for(proof)
    config = gold.native_recipe(top, parameters, defines, manifest["roots"], proof_engine=engine)
    expected_reference = (
        gold.SELF_REFERENCE if engine == "redproof-native" else gold.NATIVE_REFERENCE
    )
    if (
        proof.get("proof_engine") != engine
        or proof.get("reference") != expected_reference
        or manifest["rtl_sha256"] != proof.get("rtl_sha256")
        or config != redproof._read(folder / "gold.recipe.json")
    ):
        raise ValueError("RedProof reference settings differ")
    net = gold.native_payload(sources, config)
    if redproof._bytes(net) != redproof._bytes(redproof._read(folder / "gold.json")):
        raise ValueError("RedProof reference differs from archived RTL")
    state = physical.state if isinstance(physical, Extracted) else physical.get("state", {})
    reference = gold.decode(net["modules"][top], state.keys())
    if proof.get("state_aliases") != reference.alias_matches:
        raise ValueError("RedProof state aliases differ")
    checked = redproof.replay(reference, physical, folder, top=top, timeout_ms=timeout_ms)
    for key, expected in checked.items():
        report_key = "solver_ms" if key == "elapsed_ms" else key
        if report_key not in proof or redproof._bytes(proof[report_key]) != redproof._bytes(
            expected
        ):
            raise ValueError(f"RedProof equivalence report differs at {report_key}")
    return checked


def main():
    a = argparse.ArgumentParser(
        description="Compare independent RTL with a physically extracted Boolean graph."
    )
    a.add_argument("rtl", type=Path)
    a.add_argument("physical", type=Path)
    a.add_argument("--top")
    a.add_argument("--out", type=Path, default=Path("build/equivalence"))
    a.add_argument("--timeout-ms", type=int, default=60000)
    a.add_argument("--partition-bits", type=int, default=8)
    a.add_argument("--proof-engine", choices=PROOF_ENGINES, default="redproof-native")
    args = a.parse_args()
    result = prove(
        args.rtl,
        args.top or args.rtl.stem,
        json.loads(args.physical.read_text(encoding="utf8")),
        args.out,
        timeout_ms=args.timeout_ms,
        partition_bits=args.partition_bits,
        proof_engine=args.proof_engine,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit({"PROVED": 0, "COUNTEREXAMPLE": 1, "UNKNOWN": 2}[result["status"]])


if __name__ == "__main__":
    main()
