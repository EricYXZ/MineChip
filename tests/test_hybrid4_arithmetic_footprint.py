"""Small correspondence, cofactor, ownership and incomplete-boundary witnesses."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa.synth.fabric import Gate
from tools.hybrid4 import arithmetic_footprint as study
from tools.hybrid4 import arithmetic_footprint_junctions as junctions
from tools.hybrid4 import arithmetic_footprint_match as match
from tools.hybrid4 import arithmetic_footprint_material as material
from tools.hybrid4 import domain_search_graph as graph
from tools.hybrid4 import lab_io as io
from tools.hybrid4.alu import Alu
from tools.hybrid4.mesh_cut import Network


def _graphs(*, fused=False, missing=False):
    # The receiver has three read taps on the same XOR. One is inverted.
    logical = {6: ("XOR", (2, 3)), 7: ("AND", (6, 4)), 8: ("OR", (-6, 5)),
               9: ("MUX", (7, 8, 4))}
    g = graph.ReferenceGraph(logical, (2, 3, 4, 5), (), {}, (9, 6), {}, frozenset({10}), {})
    ref = SimpleNamespace(inputs=dict(x=2, y=3, ctrl=4, other=5),
                          state={}, outputs={"visible": 9, "tap": 6})
    table = {i: ("IN", ()) for i in range(1, 5)}
    table.update({5: ("NOT", (2,)), 6: ("AND", (1, 5)), 7: ("NOT", (1,)),
                  8: ("AND", (7, 2)), 9: ("OR", (6, 8)), 10: ("BUF", (9,)),
                  11: ("NOT", (10,))})
    # This alternate input is equivalent in ordinary operation since
    # x & ~y implies XOR. Perturbing only the old XOR reveals the merger.
    table[12] = ("OR", (9, -3, 6)) if fused else ("BUF", (9,))
    table[13] = "AND", (12, 3)
    table[14] = "OR", (11, 4)
    table[15] = "MUX", (13, 14, 3)
    table[16] = "NOT", (15,)
    table[17] = "NOT", (16,)
    raw = dict(inputs=dict(x=1, y=2, ctrl=3, other=4), state={}, next={}, nodes=table,
               outputs=dict(visible=13 if missing else 17, tap=10),
               positions={i: [i, 64, 8] for i in table})
    cut = SimpleNamespace(select=4, a=(2,), b=(3,), roots=(9,),
                          addition=SimpleNamespace(sum=(6,), propagated=(6,)),
                          subtraction=SimpleNamespace(sum=(7,)),
                          external=((6, "gate", 7, 0), (6, "gate", 8, 0), (6, "out", 1, 0)))
    return g, cut, match._reduce(raw, ref, g, {})


@pytest.mark.parametrize("fused", [False, True])
def test_native_correspondence_and_receiver_cofactors(tmp_path, fused):
    g, cut, circuit = _graphs(fused=fused)
    assert circuit.aliases[9] == circuit.aliases[10] == -circuit.aliases[11]
    assert tuple(circuit.ports.values()) == (*g.inputs, *g.unknown)
    matches, levels = match.correspondence(g, circuit, cut, tmp_path)
    assert levels["proofs"][-1]["status"] == "PROVED" and matches["result/0"]
    assert matches["source/0"] == tuple(-v for v in matches["source/1"])
    recheck, records = match.correspondence(g, circuit, cut, tmp_path, replay=True)
    assert recheck == matches and records == levels
    checked = match.loads(g, circuit, cut, matches, tmp_path)
    assert checked == match.loads(g, circuit, cut, matches, tmp_path, replay=True)
    assert len(checked["observations"]) == 3
    assert checked["counts"]["PROVED"] == (2 if fused else 3)
    if fused:
        assert checked["counts"]["FUSED_OR_SHARED_INCIDENCE"] == 1
        assert checked["proofs"][0]["status"] == "COUNTEREXAMPLE"
    else:
        trace = tmp_path / "levels/round-000/redproof.trace"
        trace.write_bytes(trace.read_bytes() + b"extra")
        with pytest.raises(ValueError):
            match.correspondence(g, circuit, cut, tmp_path, replay=True)


def test_negative_sampling_can_exclude_but_cannot_admit_a_voltage(tmp_path, monkeypatch):
    g, cut, circuit = _graphs(missing=True)
    goals, extra = match._targets(g, cut)
    offers, details = match.screen(g, circuit, goals, extra)
    assert 9 not in offers and sum(details["exclusions"][9].values()) == 2 * len(circuit.live)
    # Deliberately supply a false signature collision. It cannot survive the
    # separate exact miter, even if the proposal list itself is corrupted.
    bad = {**offers, 9: (circuit.aliases[10],)}
    monkeypatch.setattr(match, "screen", lambda *args: (bad, details))
    named, result = match.correspondence(g, circuit, cut, tmp_path)
    assert not named["result/0"] and result["rejected"] == 1
    assert result["proofs"][0]["status"] == "COUNTEREXAMPLE"
    assert study._diagnose(1, named)["results"] == 0


def test_physical_phase_and_or_collection_are_checked_on_both_polarities():
    nodes = {1: ("TRUE", ()), **{i: ("IN", ()) for i in (2, 3, 4)},
             5: ("OR", (-2, -3)), 6: ("OR", (5, -4))}
    assert material._conjunction(nodes, -6, [2, 3, 4], False)
    assert material._conjunction(nodes, 6, [2, 3, 4], True)
    assert not material._conjunction(nodes, 6, [2, 3, 4], False)
    assert not material._conjunction(nodes, -6, [2, 3], False)
    assert material.contact_map({10: -6, 11: 6, 12: 5}, {"tap": (6,)}) == {"tap": [-10, 11]}


def _ownership():
    # 6 is required by 8 as well as the chosen arithmetic output 7. 9 is
    # the first consumer outside the all-free closed-subgraph relaxation.
    net = Network(free=(1, 2, 3, 4), gates={6: Gate((1, 2), False), 7: Gate((6, 3), True),
                                         8: Gate((6, 4), False), 9: Gate((7, 4), True)},
                  ports=(8, 9), rank={1: 0, 2: 0, 3: 0, 4: 0, 6: 1, 7: 2, 8: 2, 9: 3})
    return net.check(), {"select": [3], "a/0": [1], "b/0": [-2], "result/0": [-7]}


def test_external_users_keep_the_complete_upstream_cone():
    net, pins = _ownership()
    claim = material.ownership(net, pins, 1)
    assert claim.cone == {6, 7} and claim.protected == {6} and claim.private == {7}
    assert claim.envelope == {6, 7} and claim.obligations == {6, 7}
    pins["source/0"] = [7]
    retained = material.ownership(net, pins, 1)
    assert not retained.private
    pins["result/0"] = [8]
    foreign = material.ownership(net, pins, 1)
    assert foreign.incomplete == {0: "outside_declared_boundary"}


def test_unverified_load_or_missing_result_has_no_full_word_credit():
    deck = dict(contact_map={"a/0": [1], "b/0": [2], "select": [3], "result/0": [-7]},
                incomplete={}, blocked_collectors=[], preserved_launches=[7], roots={0: [-7]},
                private=[7], protected=[6], charged_once=17, shared_or_reserved=14,
                clocks={"minimum_allowance_rt": -9},
                relaxed=dict(eligible=[6, 7], credit=33))
    args = ({"boards": {"mesh": deck}}, {"total": 3, "counts": {"PROVED": 3}},
            dict(results=1, select=True, absent_operands=[]), 100, dict(width=1, variable_cone_blocks=22))
    good = study._bounds(*args)["mesh"]
    assert good["free_donor_board_floor"] == 83 and good["fixed_disjoint_m1_saving_ceiling"] == -5
    for fault in ("unproved", "missing", "wrong_collector"):
        other = deepcopy(args)
        if fault == "unproved":
            other[1]["counts"]["PROVED"] -= 1
        elif fault == "missing":
            other[2]["results"] = 0
        else:
            other[0]["boards"]["mesh"]["blocked_collectors"].append(7)
        result = study._bounds(*other)["mesh"]
        assert result["obstacles"] and result["free_donor_saving_ceiling"] is None
        assert result["fixed_disjoint_m1_board_floor"] is None
        assert result["closed_subgraph_floor"] == 67


def test_fixed_cell_envelope_uses_actual_combinational_contacts(monkeypatch, tmp_path):
    board = Alu(4).build()
    monkeypatch.setattr(material.proof, "load_board", lambda path: board)
    result = material.cost_cell(tmp_path)
    assert 0 < result["variable_cone_blocks"] < result["full_fixture_blocks"]
    assert len(result["lane_rt"]) == 4 and min(result["lane_rt"]) > 0
    assert "lock" not in result["included"] and "lever" not in result["included"]


def test_partial_attempt_never_becomes_an_admission(tmp_path):
    evidence = tmp_path / "header.json"
    evidence.write_text("{}", encoding="utf8")
    io.freeze(tmp_path / "failed.json", dict(format=study.FORMAT, status="FAILED", scored=False,
              captured={"header.json": study.digest(evidence)}), False)
    assert study.check_failure(tmp_path)["status"] == "FAILED"
    evidence.write_text('{"changed":true}', encoding="utf8")
    with pytest.raises(ValueError, match="different failed attempt"):
        study.check_failure(tmp_path)


def test_ring_budget_keeps_both_readout_and_clock_insertion_terms():
    cts = dict(feedback_rt=66, readout_rt=62, insertion_rt=30, guard_rt=12,
               min_half_rt=39, skew_rt=0, source={"period_gt": 156})
    seal = dict(oscillator_gt=156, minimum_oscillator_gt=156, period_slack_gt=0,
                static_sink_skew_gt=0)
    result = junctions.timing(cts, seal, target=120)
    assert result["single_term_floors_gt"] == {"feedback": 156, "readout": 148, "insertion": 144}
    assert result["feedback_free_floor_gt"] == 148
    assert result["limits_rt"] == {"feedback": 48, "readout": 48, "insertion": 24}
    assert result["required_cuts_rt"] == {"feedback": 18, "readout": 14, "insertion": 6}
    with pytest.raises(ValueError, match="ring inequalities"):
        junctions.timing(dict(cts, insertion_rt=45), seal)
    with pytest.raises(ValueError, match="timing budget"):
        junctions.timing(cts, seal, target=119)


def test_a_refuted_voltage_cannot_be_reported_as_a_residual_receiver():
    parent = dict(positive_levels=1, literal_width=2, matched={"results": 1})
    levels = dict(proofs=[dict(status="COUNTEREXAMPLE", refuted=["bad"]),
                          dict(status="PROVED", refuted=[])],
                  offers={"ok": [10, -100], "bad": [20, 200]},
                  requests={"result/0": 10, "result/1": 20},
                  accepted={"result/0": [-100], "result/1": []})
    points = {"100": [[17, 1, 2, 3, 4]], "200": [[23, 1, 4, 5, 6]]}
    rows, absent = junctions._selection(parent, levels, points)
    assert rows[0]["phase"] == -1 and rows[0]["point"] == [2, 3, 4] and absent == [1]
    levels["accepted"]["result/1"].append(200)
    with pytest.raises(ValueError, match="lacks native proof"):
        junctions._selection(parent, levels, points)
