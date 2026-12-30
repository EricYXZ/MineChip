"""Differential and physical tests for the bounded native refinement pass."""

from __future__ import annotations

import copy
import itertools
import shutil

import pytest

from rededa import fabric, rtl, selection
from rededa import native_refine as refine


def _bank(sequential=False):
    g = rtl.Graph()
    g.inputs = {k: g.make("IN", k) for k in ("a", "b", "c", "d")}
    a, b, c, d = g.inputs.values()
    m = g.make
    g.outputs = {
        "a0": m("XOR", a, m("XOR", b, c)),
        "b0": m("XOR", m("XOR", a, c), d),
        "c0": m("XOR", b, m("XOR", a, d)),
        "d0": m("XOR", c, m("XOR", b, d)),
    }
    if sequential:
        g.state_bits = {k: g.make("IN", k) for k in ("u.q", "u.r", "u.s")}
        q = g.state_bits["u.q"]
        g.clock = "osc"
        z = m("OR", m("AND", q, -a), m("AND", b, -q))
        g.next_bits = {"u.q": z, "u.r": z, "u.s": 1}
        g.outputs.update({"$D.u.q": z, "const1": 1, "const0": -1, "Q": q})
    return g


def _compare(g, c, fanin):
    assert list(c.inputs) == list(g.inputs) and list(c.state) == list(g.state_bits)
    assert list(c.outputs) == list(g.outputs) and list(c.next) == list(g.next_bits)
    assert g.clock == c.clock
    assert len(set(c.next.values())) == len(c.next)
    assert not set(c.next.values()) & set(c.outputs.values())
    pins = [*g.inputs.values(), *g.state_bits.values()]
    for seq in itertools.product([False, True], repeat=len(pins)):
        gold = {1: True, **dict(zip(pins, seq, strict=True))}
        for i, (op, args) in g.nodes.items():
            if op in ("IN", "TRUE"):
                continue
            ins = [gold[abs(v)] != (v < 0) for v in args]
            gold[i] = (ins[0] != ins[1]) if op == "XOR" else any(ins)
        net = {
            **dict(zip([*c.inputs.values(), *c.state.values()], seq, strict=True)),
            **c.ties,
        }
        for i, gate in c.gates.items():
            assert i not in net and 1 <= len(gate.args) <= fanin
            assert all(v >= 0 and v in net for v in gate.args)
            net[i] = all(net[v] for v in gate.args) != gate.inv
        for sink, ref in ((c.outputs, g.outputs), (c.next, g.next_bits)):
            for k, v in ref.items():
                assert net[sink[k]] == (gold[abs(v)] != (v < 0))
    for late in (True, False):
        plan = fabric.plan(c, late)
        for d, row in enumerate(plan.rows[1:], 1):
            assert all(
                pin in plan.rows[d - 1] for gate in row.values() for pin in gate.args
            )


@pytest.mark.parametrize(
    ("sequential", "fanin", "objective"),
    [
        (False, 2, "quiet"),
        (True, 3, "compact"),
        (True, 6, "balanced"),
        (False, 8, "speed"),
    ],
)
def test_cross_cover_positive_pins_and_shared_d(sequential, fanin, objective):
    g = _bank(sequential)
    before = copy.deepcopy(vars(g))
    result = refine.candidates(g, fanin, objective=objective)
    assert result and tuple(result) == refine.MODES[: len(result)]
    intern = {}
    baseline = {
        selection._shape(c, intern)
        for c in selection.candidates(g, fanin, objective=objective).values()
    }
    for c in result.values():
        _compare(g, c, fanin)
        shape = selection._shape(c, intern)
        assert shape not in baseline
        baseline.add(shape)
    assert vars(g) == before


def test_replay_is_structural_and_does_not_mutate_ports():
    g = _bank()
    result = refine.candidates(g, 3)
    assert len(result) == 2
    for key, c in result.items():
        assert refine.cover(g, key, 3) == c
    assert list(refine.candidates(g, 3, limit=1).values()) == [
        next(iter(result.values()))
    ]
    # Renaming every pin must not select a different decomposition.
    g.inputs = {"rd_" + k: v for k, v in g.inputs.items()}
    g.outputs = {"lamp_" + k: v for k, v in g.outputs.items()}
    for k, v in g.inputs.items():
        g.nodes[v] = "IN", (k,)
    g.cache = {(op, args): i for i, (op, args) in g.nodes.items() if op != "TRUE"}
    rename = refine.candidates(g, 3)
    assert {k: c.gates for k, c in rename.items()} == {
        k: c.gates for k, c in result.items()
    }


def test_feedback_between_two_complement_classes_is_never_a_cover():
    pool = refine._Pool(_bank(), 6)
    pool.sinks = (200,)
    assert pool.reach({200: ((-200,), True), -200: ((200,), True)}) is None
    assert pool.reach({200: ((-200,), True)}) is None


@pytest.mark.parametrize(
    "args",
    [{"limit": 0}, {"limit": True}, {"fanin": 1}, {"fanin": 9}, {"objective": "area"}],
)
def test_bad_options(args):
    with pytest.raises(ValueError):
        refine.candidates(_bank(), **args)


def test_bounded_fallback_and_unknown_modes(monkeypatch):
    g = rtl.Graph()
    g.inputs = {f"pin[{i}]": g.make("IN", f"pin[{i}]") for i in range(256)}
    g.outputs = {"parity": g.make("OR", *g.inputs.values())}
    assert refine.candidates(g) == {}
    with pytest.raises(ValueError, match="unavailable"):
        refine.cover(g, "refine-1")
    with pytest.raises(ValueError, match="unknown"):
        refine.cover(g, "refine-3")
    monkeypatch.setattr(refine, "_MAX_TERMS", 1)
    assert refine.candidates(_bank()) == {}


def test_no_duplicate_candidate_for_a_trivial_port():
    g = rtl.Graph()
    g.inputs = {"p": g.make("IN", "p")}
    g.outputs = {"through": g.inputs["p"], "high": 1, "low": -1}
    assert refine.candidates(g) == {}


@pytest.mark.skipif(not shutil.which("yosys"), reason="Yosys unavailable")
def test_independent_extraction_and_proof(tmp_path):
    pytest.importorskip("z3")
    from rededa import formal, lvs, padcheck, weave
    from rededa.pnr import weave3
    from rededa.voxel import Chip

    path = tmp_path / "compare_pair.sv"
    path.write_text(
        """module compare_pair(input signed [2:0] x,y,output signed [2:0] small_value,big_value);
    wire choose = x < y;
    assign small_value = choose ? x : y;
    assign big_value = choose ? y : x;
    endmodule
    """,
        encoding="ascii",
    )
    g = rtl.read_design(path, "compare_pair", adder="auto")
    c = refine.cover(g, "refine-1")
    plan = fabric.plan(c)
    assert len(plan.rows) - 1 < min(
        fabric.plan(a).depth
        for a in selection.candidates(g).values()
        if len(a.gates) <= len(c.gates)
    )
    chip = Chip(weave3.edge_route(plan), weave.load_process(weave.PDK), "pads", 68, 150)
    pins = {
        k: getattr(chip, k)
        for k in ("inputs", "outputs", "pads", "registers", "clock", "oscillator")
    }
    extraction = lvs.extract(pins, chip.blocks)
    assert padcheck.verify(vars(chip), extraction)["status"] == "PASS"
    proof = formal.prove(path, "compare_pair", extraction.graph, tmp_path / "proof")
    assert proof["status"] == "PROVED" and proof["checked_bits"] == 6
