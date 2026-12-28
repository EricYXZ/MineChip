"""Two-valued combinational and inductive next-state equivalence.

The only information used from the implementation is an extracted, directed
logic graph and its port correspondence. Gold comes independently from Yosys.
An inconclusive check, including a missing tool or malformed cone, never passes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import time
from collections import Counter, deque
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path

from .gold import elaborate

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


def _read_graph(data):
    if not isinstance(data, dict):
        raise TypeError("physical graph must be a mapping")
    if not isinstance(data.get("nodes"), dict):
        raise TypeError("physical nodes must be a mapping")
    nodes = {}
    dag = TopologicalSorter()
    for key, (op, args) in data["nodes"].items():
        if isinstance(key, str) and key.isascii() and key.isdigit():
            key = int(key)
        if type(key) != int or key <= 0 or key in nodes:
            raise ValueError(f"invalid or duplicated physical node ID {key!r}")
        if not isinstance(args, (list, tuple)) or any(
            type(v) != int or not v for v in args
        ):
            raise ValueError(f"invalid fan-ins at node {key}")
        if not isinstance(op, str):
            raise TypeError(f"invalid primitive type at node {key}")
        if op in _REDUCTIONS:
            if not args:
                raise ValueError(f"floating physical node {key}")
        elif op not in _ARITY or len(args) != _ARITY[op]:
            raise ValueError(
                f"unknown physical primitive or invalid arity at node {key}: {op!r}"
            )
        nodes[key] = (op, tuple(args))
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
            if (
                not isinstance(name, str)
                or not name
                or type(node) != int
                or abs(node) not in nodes
            ):
                raise ValueError(f"invalid physical {section} pin {name!r} = {node!r}")
            if role and (node < 0 or nodes[node][0] != role):
                raise ValueError(
                    f"physical pin {name!r} must bind a positive {role} node"
                )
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
    )
    if p.state.keys() != p.next_state.keys():
        raise ValueError(
            "each physical state bit needs exactly one next-state endpoint"
        )
    if not p.outputs:
        raise ValueError("no observable physical output")
    if p.clock is not None and (not isinstance(p.clock, str) or not p.clock):
        raise ValueError("invalid physical clock name")
    if bool(p.state) != bool(p.clock) or p.clock in p.inputs:
        raise ValueError("expected one separate clock for a stateful implementation")
    return p


def _interfaces(gold, phy):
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
        return z.Not(
            outer(inner(*args[:2]), args[2] if len(args) == 3 else inner(*args[2:]))
        )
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
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )


def _comment(s):
    return (
        str(s)
        .encode("ascii", "backslashreplace")
        .decode()
        .replace("\n", " ")
        .replace("\r", " ")
    )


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
    ):
        (out / filename).unlink(missing_ok=True)
    try:
        import z3 as z

        if (
            type(timeout_ms) != int
            or timeout_ms <= 0
            or type(partition_bits) != int
            or partition_bits < 0
        ):
            raise ValueError(
                "expected positive solver budget and nonnegative partition size"
            )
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
            solver="Z3 " + z.get_version_string(),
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
        )
        report.update(
            reference=g.tool,
            state_aliases=g.alias_matches,
            rtl_sha256=g.source_digest,
            source_manifest_sha256=hashlib.sha256(
                (out / "rtl" / "manifest.json").read_bytes()
            ).hexdigest(),
            reference_gates=len(g.gates),
            reference_json_sha256=hashlib.sha256(
                (out / "gold.json").read_bytes()
            ).hexdigest(),
        )
        _interfaces(g, p)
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
    args = a.parse_args()
    result = prove(
        args.rtl,
        args.top or args.rtl.stem,
        json.loads(args.physical.read_text(encoding="utf8")),
        args.out,
        timeout_ms=args.timeout_ms,
        partition_bits=args.partition_bits,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit({"PROVED": 0, "COUNTEREXAMPLE": 1, "UNKNOWN": 2}[result["status"]])


if __name__ == "__main__":
    main()
