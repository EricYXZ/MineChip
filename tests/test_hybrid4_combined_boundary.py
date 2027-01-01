"""Two anonymous stores, a registered receiver and an actual four-bit M1."""

from copy import deepcopy
from dataclasses import replace

import pytest

from rededa.verify.gold import Reference
from tools.hybrid4 import arithmetic_boundary_proof as alu, arithmetic_boundary_topology as at
from tools.hybrid4 import combined_boundary as trial
from tools.hybrid4 import combined_boundary_cross as cross, combined_boundary_graph as combined
from tools.hybrid4 import domain_search_graph as dg, lab_io as io, storage_boundary_topology as st
from tools.hybrid4 import storage_boundary_proof as mem
from tools.hybrid4.alu import Alu
from tools.hybrid4.extract import Extracted
from test_hybrid4_storage_boundary import Logic, _array


def _pair(*, unknown=False):
    b = Logic()
    width = 4
    a = b.signals(width, state=True)
    c = b.signals(width, state=True)
    select, transfer = b.signals(2)
    reads = []
    shapes = [st.Shape(width, 1, (0, 1)), st.Shape(width, 1, (3, 2, 0, 1))]
    for shape in shapes:
        wa, ra = b.signals(shape.address_bits), b.signals(shape.address_bits)
        data = b.signals(width)
        write, = b.signals(1)
        bus = ["x" if unknown else "0"] * width
        for code in shape.codes:
            active = b.decode(wa, code)
            read = b.decode(ra, code)
            word = b.signals(width, state=True)
            for j, q in enumerate(word):
                b.writes[q] = b.mux(write, b.mux(active, data[j], q), q)
                bus[j] = b.mux(read, q, bus[j])
        reads.append(bus)
    for i, word in enumerate((a, c)):
        for j, q in enumerate(word):
            b.writes[q] = b.mux(transfer, reads[i][j], q)

    def arm(sub):
        carry = "1" if sub else "0"
        bits = []
        for i, (x, y) in enumerate(zip(a, c, strict=True)):
            prop = b.gate("XOR", x, b.gate("NOT", y) if sub else y)
            bits.append(b.gate("XOR", prop, carry) if i else b.gate("NOT", prop) if sub else prop)
            carry = b.mux(prop, carry, x)
        return bits

    plus, minus = arm(False), arm(True)
    result = [b.mux(select, n, p) for p, n in zip(plus, minus, strict=True)]
    extra = b.gate("XOR", b.gate("NOT", plus[-1]), "z")
    raw = Reference(inputs=b.ports, state=b.state, outputs={f"result_{i}": v for i, v in
                    enumerate([*result, extra])}, gates=b.gates, clock="clk", source_digest="",
                    alias_matches={}, tool="small simultaneous gates",
                    next_state={k: b.writes[v] for k, v in b.state.items()})
    ref = dg.renumber(raw)
    g = dg.anonymous(ref)
    choices, _ = at.discover(g, width)
    stores, report = st.discover(g, tuple(shapes))
    assert len(stores) == len(shapes), report
    assert len(choices) == 1
    x = alu.Composition(ref, g, choices[0], Extracted(Alu(width).build()))
    y = mem.Assembly(ref, g, stores, tuple(_array(s) for s in shapes))
    return x, y


def test_free_edge_and_unconditional_receivers_share_actual_arithmetic_and_memory(tmp_path):
    a, m = _pair(unknown=True)
    c = combined.Combined(a, m)
    evidence = c.receipt()
    assert len(a.cut.external) and len(c.survey["escape_receivers"]) == len(a.cut.external)
    assert set(c.extra.values()).isdisjoint(c.m.ports.values())
    assert len(c.spec.inputs) == len(a.cpu)+len(a.extra)+1
    assert len(c.spec.outputs) == len(a.joined["outputs"])+len(m.frame["outputs"]) + c.local["distinct_signed_pairs"]
    assert len(c.a.g.unknown) == 9
    assert evidence["local"]["goals"] > evidence["local"]["distinct_signed_pairs"]
    assert len(c.survey["states"]) == 24
    for i in range(len(m.g.state)):
        assert f"mem_d{i}" in c.spec.outputs and f"alu_next{i}" in c.spec.outputs
    key = tmp_path / "joint"
    result = mem.check(key, c.spec, c.graph, replay=False, timeout_ms=30_000)
    assert result == mem.check(key, c.spec, c.graph, replay=True, timeout_ms=30_000)
    bad = deepcopy(c.graph)
    bad["outputs"]["alu_next0"] = bad["outputs"]["mem_d0"]
    muted = mem.check(tmp_path / "edge", c.spec, bad, replay=False, timeout_ms=30_000, expect="COUNTEREXAMPLE")
    assert muted["mismatches"] == ["alu_next0"]
    del bad["outputs"]["alu_next0"]
    with pytest.raises(ValueError, match="interfaces"):
        mem.check(tmp_path / "missing", c.spec, bad, replay=False, timeout_ms=30_000)


def test_crossed_entry_is_a_real_load_with_a_second_frame_arithmetic_failure(tmp_path):
    c = combined.Combined(*_pair())
    paths = cross.transfers(c)
    assert len(paths) == 8
    expected, graph, bad, binding = cross.window(c, paths[0])
    assert binding["reused_state"] == len(c.a.g.state)+len(c.a.extra)-1
    assert binding["new_free"] == len(c.a.g.inputs)+len(c.a.g.unknown)+2
    assert binding["injected"] == -binding["original"]
    assert binding["path"]["edges"][-1][1] == "D"
    assert sum(v != bad["nodes"][k] for k, v in graph["nodes"].items()) == 1
    assert mem.check(tmp_path / "cross", expected, graph, replay=False, timeout_ms=30_000)["checked"] == 2
    witness = mem.check(tmp_path / "wrong", expected, bad, replay=False, timeout_ms=30_000,
                        expect="COUNTEREXAMPLE")
    assert set(witness["mismatches"]) == {"following_result", "following_operand"}
    with pytest.raises(ValueError, match="inter-region path"):
        cross.window(c, dict(paths[0], q=-1))


def test_interacting_retirements_and_changed_donor_sign_do_not_disappear():
    a, m = _pair()
    overlap = replace(a.cut, replaced=(*a.cut.replaced, min(m.cuts[0].retired)))
    conflicts = combined.survey(a.g, overlap, m.cuts)["conflicts"]
    assert any(c["reason"] == "common primitive" for c in conflicts)
    c = combined.Combined(a, m)
    nominal = c._splice(c.spec.inputs)
    c.audit(nominal)
    root = abs(a.cut.roots[0])
    wire, = nominal["nodes"][root][1]
    nominal["nodes"][root] = ("BUF", (-wire,))
    with pytest.raises(ValueError, match="splice order or polarity"):
        c.audit(nominal)
    nominal = c._splice(c.spec.inputs)
    dest = m.donors[0]["after", 0]
    nominal["nodes"][dest] = ("NOT", nominal["nodes"][dest][1])
    with pytest.raises(ValueError, match="successor changed"):
        c.audit(nominal)
    foreign = deepcopy(m)
    with pytest.raises(ValueError, match="CPU prefix"):
        combined.Combined(a, foreign)


def test_joined_redproof_binds_nonpublic_electrodes_and_rejects_a_stale_witness(tmp_path):
    c = combined.Combined(*_pair(unknown=True))
    report = trial.prove(c, tmp_path, replay=False, timeout_ms=30_000)
    assert report[0] == "CUT_PROVED" and report[1]["fault_edge"] == 1
    assert report == trial.prove(c, tmp_path, replay=True, timeout_ms=30_000)
    taps = c.graph["outputs"].copy()
    taps["electrode_0"] *= -1
    bad = trial.check(tmp_path / "electrode", c.spec, dict(c.graph, outputs=taps),
                      replay=False, timeout_ms=30_000)
    assert bad["mismatches"] == ["electrode_0"]
    del taps["electrode_0"]
    with pytest.raises(ValueError, match="endpoints"):
        trial.check(tmp_path / "electrode", c.spec, dict(c.graph, outputs=taps),
                    replay=True, timeout_ms=30_000)
    (tmp_path / "inverted-receiver/counterexample.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError):
        trial.prove(c, tmp_path, replay=True, timeout_ms=30_000)


def test_failed_attempt_is_content_bound_and_never_a_joint_admission(tmp_path):
    log = tmp_path / "early.txt"
    log.write_text("partial", encoding="utf8")
    io.freeze(tmp_path / "failed.json", dict(format=trial.FORMAT, status="FAILED", verdict="DEFER",
              scored=False, files=trial._inventory(tmp_path)), False)
    assert trial.check_failure(tmp_path)["status"] == "FAILED"
    log.write_text("complete", encoding="utf8")
    with pytest.raises(ValueError, match="different or promoted"):
        trial.check_failure(tmp_path)
    roots = (tmp_path,) * 6
    with pytest.raises(ValueError, match="overlaps"):
        trial.run(*roots, tmp_path / "inside")


def test_prior_receipt_cannot_be_reused_for_a_reversed_operand_or_changed_rom_goal(tmp_path):
    a, _ = _pair()
    ref, actual = a.cpu_oracle(direct=True), a.joined
    io.freeze(tmp_path / "header.json", dict(format=trial.ar.FORMAT, direct=True), False)
    io.freeze(tmp_path / "mapping.json", a.signature(), False)
    receipt = alu._obligation(tmp_path / "direct", ref, actual, replay=False, timeout_ms=30_000)
    io.freeze(tmp_path / "result.json", dict(
        format=trial.ar.FORMAT, status="CUT_PROVED", method="compositional-and-direct",
        verdict="DEFER", java=False, routed=False, scored=False,
        header=trial.digest(tmp_path / "header.json"), mapping=trial.digest(tmp_path / "mapping.json"),
        proofs={"direct": receipt}), False)
    assert trial._prior(tmp_path, trial.ar.FORMAT, ref, actual)[2]["checked"] == len(ref.outputs)
    swapped = dict(actual, outputs={**actual["outputs"], "port_a0": -actual["outputs"]["port_a0"]})
    with pytest.raises(ValueError, match="different circuit"):
        trial._prior(tmp_path, trial.ar.FORMAT, ref, swapped)
    altered = replace(ref, outputs={**ref.outputs, "out0": "1"})
    with pytest.raises(ValueError, match="different circuit"):
        trial._prior(tmp_path, trial.ar.FORMAT, altered, actual)
