"""Pre-layout equivalence has no power-up, reset, or reachability assumptions."""

from __future__ import annotations

import builtins
from copy import deepcopy

import pytest

from rededa import gold, redproof, rtl, rtl_proof


def _register(tmp_path):
    path = tmp_path / "hold.sv"
    path.write_text(
        """module hold(input wire clk,rst,a, output wire y);
          reg q;
          always @(posedge clk) q <= rst ? 1'b0 : q;
          assign y = q ^ a;
        endmodule
        """
    )
    return path, rtl.read_design(path, "hold", frontend="native")


def test_as_physical_retains_signed_literals_and_is_detached(tmp_path):
    _, graph = _register(tmp_path)
    graph.outputs["y"] *= -1
    original = deepcopy(vars(graph))
    p = rtl_proof.as_physical(graph)
    assert p["inputs"] == graph.inputs
    assert p["outputs"] == graph.outputs
    assert p["state"] == graph.state_bits
    assert p["next"] == graph.next_bits
    assert p["clock"] == "clk"
    assert p["nodes"][graph.state_bits["q"]] == ("STATE", [])
    assert p["nodes"][graph.inputs["a"]] == ("IN", [])
    for i, (op, args) in graph.nodes.items():
        if op != "IN":
            assert p["nodes"][i] == (op, list(args))
    # A caller can rename its state cut without changing the synthesizer.
    p["state"]["renamed"] = p["state"].pop("q")
    p["next"]["renamed"] = p["next"].pop("q")
    p["nodes"][abs(p["outputs"]["y"])][1].clear()
    p["inputs"].clear()
    p["outputs"].clear()
    assert vars(graph) == original


def test_all_current_states_checked_even_if_reset_would_mask_a_fault(tmp_path):
    src, graph = _register(tmp_path)
    out = tmp_path / "evidence"
    good = rtl_proof.prove(src, "hold", graph, out)
    assert good["status"] == "PROVED"
    assert good["checked_bits"] == 2 and good["state_bits"] == 1
    assert good["symbolic_variables"] == 3
    # q=1 is unreachable from a zero start. An all-state check must
    # nevertheless expose its incorrect hold, even with correct outputs.
    graph.next_bits["q"] = -1
    with pytest.raises(ValueError):
        rtl_proof.prove(src, "hold", graph, out, replay=True)
    bad = rtl_proof.prove(src, "hold", graph, out)
    assert bad["status"] == "COUNTEREXAMPLE"
    witness = bad["counterexample"]
    assert witness["state"] == {"q": 1} and witness["inputs"]["rst"] == 0
    assert [bit["endpoint"] for bit in witness["mismatches"]] == ["next_state"]
    assert rtl_proof.prove(src, "hold", graph, out, replay=True) == bad


def test_native_sources_recompiled_for_replay_without_search(tmp_path, monkeypatch):
    top, leaf = tmp_path / "top.sv", tmp_path / "leaf.sv"
    top.write_text("module top(input wire a,output wire y); leaf u(a,y); endmodule\n")
    leaf.write_text(
        """module leaf(input wire a,output wire y);
        `ifdef INVERT
          assign y=~a;
        `else
          assign y=a;
        `endif
        endmodule
        """
    )
    files = [top, leaf]
    args = {"defines": ("INVERT",)}
    graph = rtl.read_design(files, "top", frontend="native", **args)
    original = deepcopy(vars(graph))
    imported = builtins.__import__

    def native_only(name, *a, **kw):
        if name.split(".")[0] in ("z3", "pyslang", "pysat"):
            pytest.fail("unexpected external dependency " + name)
        return imported(name, *a, **kw)

    def forbidden(*a, **kw):
        pytest.fail("unexpected synthesis or proof search during replay")

    monkeypatch.setattr(builtins, "__import__", native_only)
    monkeypatch.setattr(rtl, "read_design", forbidden)
    out = tmp_path / "evidence"
    proof = rtl_proof.prove(files, "top", graph, out, **args)
    assert proof["status"] == "PROVED" and proof["checked_bits"] == 1
    assert proof["scope"] == "combinational"
    monkeypatch.setattr(redproof, "Prover", forbidden)
    assert rtl_proof.prove(files, "top", graph, out, replay=True, **args) == proof
    with pytest.raises(ValueError):
        rtl_proof.prove(files, "top", graph, out, replay=True)
    (out / "redproof.trace").unlink()
    with pytest.raises(ValueError):
        rtl_proof.prove(files, "top", graph, out, replay=True, **args)
    assert not (out / "redproof.trace").exists()
    assert vars(graph) == original


def test_missing_state_and_invalid_budget_are_not_vacuous_proofs(tmp_path):
    src, graph = _register(tmp_path)
    out = tmp_path / "evidence"
    with pytest.raises(ValueError, match="time budget"):
        rtl_proof.prove(src, "hold", graph, out, timeout_ms=0)
    graph.next_bits.clear()
    with pytest.raises(ValueError, match="next-state"):
        rtl_proof.prove(src, "hold", graph, out)
    assert not out.exists()


def test_constant_slot_cannot_be_rebound_to_an_input():
    graph = rtl.Graph()
    graph.nodes[1] = ("IN", ("a",))
    graph.inputs["a"] = graph.outputs["y"] = 1
    with pytest.raises(ValueError, match="true constant"):
        rtl_proof.as_physical(graph)


def test_timeout_and_reference_failure_do_not_fall_back(tmp_path, monkeypatch):
    src, graph = _register(tmp_path)
    out = tmp_path / "evidence"

    def expired(self):
        raise TimeoutError("test budget exhausted")

    monkeypatch.setattr(redproof.Prover, "solve", expired)
    result = rtl_proof.prove(src, "hold", graph, out)
    assert result["status"] == "UNKNOWN" and "budget exhausted" in result["reason"]
    assert not (out / "redproof.trace").exists()

    def unsupported(*a, **kw):
        raise ValueError("native reference rejected the source")

    monkeypatch.setattr(rtl_proof.reference_rtl_native, "compile_module", unsupported)
    with pytest.raises(ValueError, match="native reference rejected"):
        rtl_proof.prove(src, "hold", graph, out)


def _parity_miter(*, fault=False):
    """An XOR chain and the same chain built from signed sum-of-products."""
    g = rtl.Graph()
    for i in range(72):
        key = f"bit{i}"
        g.inputs[key] = g.make("IN", key)
    leaves = list(g.inputs.values())
    a = b = leaves[0]
    gates = []
    for i, other in enumerate(leaves[1:], 100):
        gates.append((i, "XOR", (a, other)))
        a = i
        b = g.make("OR", g.make("AND", b, -other), g.make("AND", -b, other))
    if fault:
        # A one-word mismatch. Corrupt one mixed input so even explicit
        # all-zero and all-one sample vectors agree on both sides.
        rare = g.make("AND", -leaves[0], *leaves[1:])
        b = g.make("XOR", b, rare)
    g.outputs["y"] = b
    ref = gold.Reference(g.inputs, {"y": a}, {}, {}, None, gates, "", "fixture", {})
    return ref, rtl_proof.as_physical(g)


def test_internal_lemmas_discharge_temporary_units_and_replay_as_plain_resolution(
    tmp_path, monkeypatch
):
    ref, p = _parity_miter()
    original = redproof.CutProver.prove
    cuts = []

    def observe(self, goal, pairs):
        solved = original(self, goal, pairs)
        cuts.append((solved, len(self.links)))
        return solved

    monkeypatch.setattr(redproof.CutProver, "prove", observe)
    result = redproof.prove(ref, p, tmp_path, lemmas=True, timeout_ms=5000)
    assert result["status"] == "PROVED", result
    assert len(cuts) == 1 and cuts[0][0] and cuts[0][1] > 100

    def forbid(*a, **kw):
        pytest.fail("ordinary replay may not regenerate or trust internal cuts")

    monkeypatch.setattr(redproof, "CutProver", forbid)
    monkeypatch.setattr(redproof, "Prover", forbid)
    assert redproof.replay(ref, p, tmp_path) == result


def test_sampling_collision_cannot_turn_a_rare_error_into_a_lemma(tmp_path, monkeypatch):
    ref, p = _parity_miter(fault=True)
    # Confirm that the candidate generator actually proposed a false
    # equality between the two output literals.
    original = redproof._Circuit.candidates
    proposed = []

    def observe(self, local, deadline):
        pairs = list(original(self, local, deadline))
        _, _, _, left, right, _ = self.endpoints[0]
        sign = 1 if (left > 0) == (right > 0) else -1
        proposed.append((local[abs(right)], sign * local[abs(left)]) in pairs)
        yield from pairs

    monkeypatch.setattr(redproof._Circuit, "candidates", observe)
    result = redproof.prove(ref, p, tmp_path, lemmas=True, timeout_ms=5000)
    assert proposed == [True]
    assert result["status"] == "COUNTEREXAMPLE", result
    values = result["counterexample"]["inputs"]
    assert values["bit0"] == 0 and sum(values.values()) == 71
    assert redproof.replay(ref, p, tmp_path) == result
