"""Independent finite oracles and corruption injection for RedProof."""

from __future__ import annotations

from copy import deepcopy
from graphlib import TopologicalSorter
import hashlib
import itertools
import json
import random
from time import monotonic

import pytest

from rededa import formal, redproof
from rededa.gold import Reference
from rededa.redproof_solver import Prover, derive


def test_compact_wire_order_preserves_legacy_clause_and_gate_numbering():
    rng = random.Random(2602)
    for size in (2, 6, 11, 47, 128, 512, 4096):
        nodes, legacy = {}, TopologicalSorter()
        for i in range(1, size + 1):
            args = (
                []
                if i == 1
                else [rng.choice((-1, 1)) * rng.randrange(1, i) for _ in range(rng.randrange(5))]
            )
            nodes[str(i)] = ("OR" if args else "TRUE", args)
            legacy.add(i, *map(abs, args))
        parsed = formal._read_graph({"nodes": nodes, "outputs": {"y": size}})
        assert parsed.order == tuple(legacy.static_order())


def test_sparse_and_forward_node_references_still_checked():
    nodes = {11: ("BUF", [98]), 98: ("TRUE", [])}
    assert formal._read_graph({"nodes": nodes, "outputs": {"y": 11}}).order == (98, 11)
    with pytest.raises(ValueError, match="missing physical drivers"):
        formal._read_graph({"nodes": {1: ("BUF", [2])}, "outputs": {"y": 1}})
    with pytest.raises(ValueError):
        formal._read_graph({"nodes": {1: ("BUF", [-1])}, "outputs": {"y": 1}})


@pytest.mark.parametrize("name", ["clock", "input", "state"])
def test_clock_and_data_roles_cannot_be_aliased_by_name(name):
    graph = {
        "inputs": {"d": 1},
        "outputs": {"q": 2},
        "clock": "clk",
        "state": {"q": 2},
        "next": {"q": 1},
        "nodes": {1: ("IN", []), 2: ("STATE", [])},
    }
    # A state bit may be visible at an output under its own name.
    formal._read_graph(graph)
    if name == "clock":
        graph["clock"] = "q"
    elif name == "input":
        graph["outputs"] = {"d": 2}
    else:
        graph["outputs"] = {"visible": 2}
        graph["inputs"] = {"q": 1}
    with pytest.raises(ValueError):
        formal._read_graph(graph)


@pytest.mark.parametrize(
    "fault",
    [
        "unused-reset-pin",
        "unmodeled-control-parameter",
        "wrong-pin-direction",
        "blackbox",
        "hidden-init",
        "star-init",
        "wide-init",
        "port-init",
        "dff-init",
        "zero-clock",
        "boolean-clock",
        "empty-output",
        "scope-logic",
        "residual-process",
        "clock-driven-by-q",
        "constant-pin-string",
        "extra-combinational-pin",
        "float-offset",
    ],
)
def test_reject_discarded_logic_and_ambiguous_reference_metadata(tmp_path, fault):
    """A plain DFF must not stand in for any richer or malformed model."""
    module = {
        "ports": {
            "clk": {"direction": "input", "bits": [2]},
            "d": {"direction": "input", "bits": [3]},
            "q": {"direction": "output", "bits": [4]},
        },
        "netnames": {"q": {"bits": [4]}},
        "cells": {"f": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [3], "Q": [4]}}},
    }
    physical = dict(
        inputs={"d": 1},
        state={"q": 2},
        next={"q": 1},
        outputs={"q": 2},
        clock="clk",
        nodes={1: ("IN", []), 2: ("STATE", [])},
    )
    f = module["cells"]["f"]
    if fault == "unused-reset-pin":
        f["connections"]["R"] = ["0"]
    elif fault == "unmodeled-control-parameter":
        f["parameters"] = {"CLK_POLARITY": 0}
    elif fault == "wrong-pin-direction":
        f["port_directions"] = {"C": "input", "D": "output", "Q": "input"}
    elif fault == "blackbox":
        module["attributes"] = {"blackbox": "0001"}
    elif fault == "star-init":
        module["netnames"]["q"]["attributes"] = {"init": "*"}
    elif fault == "wide-init":
        module["netnames"]["q"]["attributes"] = {"init": "1x"}
    elif fault == "port-init":
        module["ports"]["q"]["attributes"] = {"init": "0"}
    elif fault == "dff-init":
        f["attributes"] = {"init": "1"}
    elif fault == "hidden-init":
        module["netnames"]["$q"] = {"bits": [4], "hide_name": 1, "attributes": {"init": "1"}}
    elif fault in ("zero-clock", "boolean-clock"):
        bit = 0 if fault == "zero-clock" else True
        module["ports"]["clk"]["bits"] = f["connections"]["C"] = [bit]
    elif fault == "empty-output":
        module["ports"]["other"] = {"direction": "output", "bits": []}
    elif fault == "scope-logic":
        module["cells"]["scope"] = {"type": "$scopeinfo", "connections": {"unused": [4]}}
    elif fault == "residual-process":
        module["processes"] = {"extra": {"writes": [4]}}
    elif fault == "clock-driven-by-q":
        module["ports"]["clk"]["bits"] = f["connections"]["C"] = [4]
        module["ports"]["q"]["bits"] = [3]
        physical["outputs"]["q"] = 1
    elif fault == "constant-pin-string":
        f["connections"]["D"] = "0"
        physical["nodes"][3] = ("FALSE", [])
        physical["next"]["q"] = 3
    elif fault == "extra-combinational-pin":
        f["connections"]["D"] = [5]
        module["cells"]["gate"] = {"type": "$_BUF_", "connections": {"A": [3], "B": [4], "Y": [5]}}
    elif fault == "float-offset":
        module["ports"]["q"]["offset"] = 0.5
    report = redproof.prove(module, physical, tmp_path)
    assert report["status"] == "UNKNOWN", report
    assert not (tmp_path / "redproof.trace").exists()
    assert not (tmp_path / "counterexample.json").exists()


@pytest.mark.parametrize(
    "rows",
    [
        [(1, -1), (1,)],  # (x OR !x) AND x is satisfiable
        [(1,), (1, -1)],
        [(1, 0), (-1,)],
        [(True,), (-1,)],
        [(1.0,), (-1,)],
        [(1, 2), (-1, -2)],
        [(1,), (1,)],
    ],
)
def test_resolution_cannot_erase_a_tautology_or_unrelated_literal(rows):
    with pytest.raises(ValueError):
        derive(rows, [0, 1])


def test_long_proof_record_obeys_verification_deadline():
    with pytest.raises(TimeoutError):
        derive([(1,), (-1,)], [0, 1], deadline=0)


def _ref(inputs, output, gates=()):
    return Reference(inputs, {"y": output}, {}, {}, None, list(gates), "", "fixture", {})


def _primitive(op, size, fn):
    inputs = {f"i{i}": i + 1 for i in range(size)}
    pins = tuple(inputs.values())
    gold = _ref(inputs, 17, [(17, op, pins)])
    nodes = {i: ("IN", []) for i in pins}
    terms = []
    for values in itertools.product([False, True], repeat=size):
        if fn(*values):
            i = len(nodes) + 1
            nodes[i] = ("AND", [v if b else -v for v, b in zip(pins, values, strict=True)])
            terms.append(i)
    output = len(nodes) + 1
    nodes[output] = ("OR", terms)
    return gold, dict(inputs=inputs, outputs={"y": output}, nodes=nodes)


@pytest.mark.parametrize(
    "op,width,function",
    [
        ("BUF", 1, lambda a: a),
        ("NOT", 1, lambda a: not a),
        ("AND", 2, lambda a, b: a and b),
        ("NAND", 2, lambda a, b: not (a and b)),
        ("OR", 2, lambda a, b: a or b),
        ("NOR", 2, lambda a, b: not (a or b)),
        ("XOR", 2, lambda a, b: a != b),
        ("XNOR", 2, lambda a, b: a == b),
        ("ANDNOT", 2, lambda a, b: a and not b),
        ("ORNOT", 2, lambda a, b: a or not b),
        ("MUX", 3, lambda a, b, s: b if s else a),
        ("NMUX", 3, lambda a, b, s: not (b if s else a)),
        ("AOI3", 3, lambda a, b, c: not ((a and b) or c)),
        ("OAI3", 3, lambda a, b, c: not ((a or b) and c)),
        ("AOI4", 4, lambda a, b, c, d: not ((a and b) or (c and d))),
        ("OAI4", 4, lambda a, b, c, d: not ((a or b) and (c or d))),
    ],
)
def test_every_gold_primitive_against_independent_minterm_circuit(tmp_path, op, width, function):
    g, p = _primitive(op, width, function)
    success = redproof.prove(g, p, tmp_path)
    assert success["status"] == "PROVED", success
    assert redproof.replay(g, p, tmp_path) == success
    p["outputs"]["y"] *= -1
    failure = redproof.prove(g, p, tmp_path)
    assert failure["status"] == "COUNTEREXAMPLE", failure
    assert redproof.replay(g, p, tmp_path) == failure


def test_proof_replay_does_not_need_search(tmp_path, monkeypatch):
    g, p = _primitive("MUX", 3, lambda a, b, s: b if s else a)
    result = redproof.prove(g, p, tmp_path)
    assert result["status"] == "PROVED" and result["resolution_steps"] > 0

    def forbid_search(*args, **kwargs):
        raise AssertionError("the verifier tried to solve the formula again")

    monkeypatch.setattr(redproof, "Prover", forbid_search)
    assert redproof.replay(g, formal._read_graph(p), tmp_path) == result


@pytest.mark.parametrize("fault", ["empty", "future", "truncated", "appended", "goal", "digest"])
def test_rehashed_forgery_fails_resolution_replay(tmp_path, fault):
    g, p = _primitive("XOR", 2, lambda a, b: a != b)
    result = redproof.prove(g, p, tmp_path)
    assert result["status"] == "PROVED" and result["resolution_steps"] > 0
    trace = tmp_path / "redproof.trace"
    lines = trace.read_bytes().splitlines()
    if fault == "empty":
        lines[2:] = [b'["empty",0]']
    if fault == "future":
        lines[2] = b"[0,90000000]"
    if fault == "truncated":
        lines.pop()
    if fault == "appended":
        lines.append(lines[-1])
    if fault == "goal":
        lines[1] = b'["goal",0]'
    if fault == "digest":
        lines[0] = json.dumps([redproof.FORMAT, "0" * 64]).encode()
    trace.write_bytes(b"\n".join(lines) + b"\n")
    result["evidence_sha256"] = hashlib.sha256(trace.read_bytes()).hexdigest()
    (tmp_path / "redproof.json").write_text(json.dumps(result))
    with pytest.raises(ValueError):
        redproof.replay(g, p, tmp_path)


def test_all_current_states_and_signed_next_state_endpoint(tmp_path):
    g = Reference(
        {"en": 2}, {"y": 3}, {"q": 3}, {"q": 4}, "clk", [(4, "ANDNOT", (3, 2))], "", "fixture", {}
    )
    p = dict(
        inputs={"en": 1},
        outputs={"y": 2},
        state={"q": 2},
        next={"q": -3},
        clock="clk",
        nodes={1: ("IN", []), 2: ("STATE", []), 3: ("OR", [-2, 1]), 4: ("FALSE", [])},
        positions={"4": [3, 70, 2]},
    )
    result = redproof.prove(g, p, tmp_path)
    assert result["status"] == "PROVED"
    assert result["checked_bits"] == 2 and result["scope"] == "single_clock_induction"
    p["next"]["q"] = 4
    failure = redproof.prove(g, p, tmp_path)
    assert failure["status"] == "COUNTEREXAMPLE"
    witness = failure["counterexample"]
    assert witness["inputs"] == {"en": 0} and witness["state"] == {"q": 1}
    assert witness["mismatches"][0]["endpoint"] == "next_state"
    assert witness["trace"]["nodes"][0]["position"] == [3, 70, 2]
    assert redproof.replay(g, p, tmp_path) == failure
    counterexample = tmp_path / "counterexample.json"
    witness["state"]["q"] = 0
    counterexample.write_text(json.dumps(witness))
    with pytest.raises(ValueError, match="counterexample"):
        redproof.replay(g, p, tmp_path)


def test_a_single_bad_word_in_forty_input_bits(tmp_path):
    inputs = {f"i{i}": i + 1 for i in range(40)}
    g = _ref(inputs, "0")
    nodes = {v: ("IN", []) for v in inputs.values()}
    nodes[70] = ("AND", list(inputs.values()))
    p = dict(inputs=inputs, outputs={"y": 70}, nodes=nodes)
    result = redproof.prove(g, p, tmp_path)
    assert result["status"] == "COUNTEREXAMPLE"
    assert sum(result["counterexample"]["inputs"].values()) == 40
    assert redproof.replay(g, p, tmp_path) == result


@pytest.mark.parametrize("unknown", ["x", "z"])
def test_unknown_leaves_are_fresh_and_cannot_create_binary_mismatches(tmp_path, unknown):
    p = dict(inputs={}, outputs={"y": 1}, nodes={1: ("FALSE", [])})
    g = _ref({}, 2, [(2, "XOR", (unknown, unknown))])
    uncertain = redproof.prove(g, p, tmp_path)
    assert uncertain["status"] == "UNKNOWN"
    assert uncertain["undef_sources"] == 2 and "X/Z" in uncertain["reason"]
    with pytest.raises(ValueError):
        redproof.replay(g, p, tmp_path)
    guarded = _ref({}, 2, [(2, "AND", (unknown, "0"))])
    assert redproof.prove(guarded, p, tmp_path)["status"] == "PROVED"
    p["outputs"]["y"] = -1
    bad = redproof.prove(guarded, p, tmp_path)
    assert bad["status"] == "COUNTEREXAMPLE"
    assert redproof.replay(guarded, p, tmp_path) == bad
    # Even a genuine mismatching assignment cannot skip the second proof
    # that fixing I and Q leaves the golden outputs invariant under X/Z.
    trace = tmp_path / "redproof.trace"
    records = trace.read_bytes().splitlines()
    assert json.loads(records[-1])[0] == "empty"
    trace.write_bytes(b"\n".join(records[:-1]) + b"\n")
    bad["evidence_sha256"] = hashlib.sha256(trace.read_bytes()).hexdigest()
    (tmp_path / "redproof.json").write_text(json.dumps(bad))
    with pytest.raises(ValueError, match="missing"):
        redproof.replay(guarded, p, tmp_path)


def test_replay_refuses_mixed_results_and_bad_time_fields(tmp_path):
    g, p = _primitive("BUF", 1, lambda a: a)
    report = redproof.prove(g, p, tmp_path)
    assert report["status"] == "PROVED"
    (tmp_path / "counterexample.json").write_text("{}")
    with pytest.raises(ValueError, match="unexpected counterexample"):
        redproof.replay(g, p, tmp_path)
    (tmp_path / "counterexample.json").unlink()
    for elapsed in (False, -1, "*", float("nan"), float("inf")):
        (tmp_path / "redproof.json").write_text(json.dumps(dict(report, elapsed_ms=elapsed)))
        with pytest.raises(ValueError, match="elapsed time"):
            redproof.replay(g, p, tmp_path)


def test_solver_result_after_deadline_cannot_discharge_a_guard(monkeypatch):
    expired = False
    original = Prover.solve

    def slow_search(self):
        nonlocal expired
        result = original(self)
        expired = True
        return result

    def deadline(_limit):
        if expired:
            raise TimeoutError("time expired just before accepting the model")

    monkeypatch.setattr(redproof, "check_deadline", deadline)
    monkeypatch.setattr(Prover, "solve", slow_search)
    assert redproof.guards({1: ("TRUE", ())}, [-1]) == ["unknown"]


@pytest.mark.parametrize(
    "body,permitted",
    [
        ("always @* y=a;", True),
        ("always @(*) y=a;", True),
        ("always @(*) y=a*1'b1;", True),
        ("always_ff @(*) y=a;", False),
        ("always @(* or posedge a) y=a;", False),
        ("always @* casex(a) 1'bx: y=a; endcase", False),
        ("always @* casez(a) 1'b?: y=a; endcase", True),
        ("always @* casez(a) 1'b0: y=a; endcase", False),
        ('\n`include "*.svh"\n', False),
    ],
)
def test_native_asterisk_sensitivity_is_not_a_logic_or_filename_wildcard(tmp_path, body, permitted):
    (tmp_path / "matching.svh").write_text("always @* y=a;\n")
    src = tmp_path / "dut.sv"
    src.write_text("module dut(input wire a, output reg y); " + body + " endmodule\n")
    p = dict(inputs={"a": 1}, outputs={"y": 1}, nodes={1: ("IN", [])})
    result = formal.prove(src, "dut", p, tmp_path / "f", proof_engine="redproof-native")
    assert result["status"] == ("PROVED" if permitted else "UNKNOWN"), result


def test_unknown_timeout_and_bad_interface_never_pass(tmp_path, monkeypatch):
    g, p = _primitive("BUF", 1, lambda a: a)
    assert redproof.prove(g, p, tmp_path, timeout_ms=0)["status"] == "UNKNOWN"
    broken = deepcopy(p)
    broken["outputs"] = {"bad": 1}
    assert redproof.prove(g, broken, tmp_path)["status"] == "UNKNOWN"

    def expire(*args):
        raise TimeoutError("injected time budget")

    monkeypatch.setattr(redproof, "check_deadline", expire)
    assert redproof.prove(g, p, tmp_path)["status"] == "UNKNOWN"
    assert redproof.guards({1: ("TRUE", ())}, [1, -1]) == ["unknown", "unknown"]


def test_reconverging_guard_cone_with_constant_and_repeated_literals():
    nodes = {
        1: ("TRUE", ()),
        2: ("IN", ("a",)),
        3: ("IN", ("b",)),
        4: ("XOR", (2, 3)),
        5: ("OR", (2, 3)),
        6: ("OR", (-2, -3)),
        7: ("OR", (-5, -6)),
        8: ("XOR", (4, -7)),
    }
    assert redproof.guards(nodes, (1, -1, 4, 8, -8, 8)) == [
        "sat",
        "unsat",
        "sat",
        "unsat",
        "sat",
        "unsat",
    ]


def test_guard_solver_cannot_claim_sat_with_conflicting_literal_polarities(monkeypatch):
    # A truth assignment declaring both x and !x true satisfies every
    # individual clause in isolation, including an impossible guard.
    monkeypatch.setattr(Prover, "solve", lambda self: [0] + [1] * (2 * self.n))
    assert redproof.guards({1: ("TRUE", ())}, [-1]) == ["unknown"]
    with pytest.raises(ValueError, match="true constant"):
        redproof.guards({1: ("IN", ("not-a-constant",))}, [-1])


def test_random_clause_search_and_resolution_vs_full_enumeration():
    rng = random.Random(261206)
    proved = found = 0
    for j in range(240):
        n = rng.randrange(2, 8)
        rows = []
        for _ in range(rng.randrange(1, n * 6)):
            size = rng.randint(1 if j % 3 == 0 else 2, min(4, n))
            row = tuple(rng.choice((-1, 1)) * i for i in rng.sample(range(1, n + 1), size))
            rows.append(row)

        def holds(values):
            return all(any(values[abs(v) - 1] == (v > 0) for v in row) for row in rows)

        evidence = []
        model = Prover(n, rows, monotonic() + 5, evidence.append).solve()
        if model is not None:
            assert holds([v > 0 for v in model[1 : n + 1]])
            found += 1
        else:
            assert not any(holds(values) for values in itertools.product([False, True], repeat=n))
            checked = rows.copy()
            for chain in evidence[:-1]:
                checked.append(derive(checked, chain))
            marker, index = evidence[-1]
            assert marker == "empty" and not checked[index]
            proved += 1
    assert found and proved
