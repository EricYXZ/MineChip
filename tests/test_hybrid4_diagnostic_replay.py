"""A positive sub-check must not turn an unfinished engineering study into admission."""

import pytest

from tools.hybrid4 import diagnostic_replay as check, evidence_kit as kit, lab_io as io


def test_staggered_input_ambiguity_is_retained_even_on_a_clean_candidate():
    sample = dict(format="minechip/async-retiming-screen-1", kind="file", admission="DEFER",
                  scored=False, java=False, status="SCREENED", runs=[])
    for reverse in (False, True):
        for variant, scenarios in (("original", ("payload", "all_pairs")),
                                   ("candidate", ("payload", "all_pairs", "staggered"))):
            for case in scenarios:
                grade = "REJECT" if case == "staggered" or variant == "original" else "SCREENED"
                sample["runs"].append(dict(reverse=reverse, variant=variant, mode=case, status=grade))
    assert check.grade("async-retiming", sample) == "SCREENED"
    sample["runs"][-1]["status"] = "SCREENED"
    with pytest.raises(ValueError, match="staggered"):
        check.grade("async-retiming", sample)
    sample["runs"].pop()
    with pytest.raises(ValueError, match="staggered"):
        check.grade("async-retiming", sample)


def test_binary_monitors_include_internal_controls_and_never_earn_admission():
    cone = dict(watched=20, extra={}, first={}, off_time={})
    take = dict(status="PASS", physical=dict(read_cone=cone))
    row = dict(format="minechip/async-read-observation-1", status="PASS", scored=False,
               admission="DEFER", take=take)
    assert check.grade("async-observation", row) == "SCREENED"
    for field in ("extra", "first", "off_time"):
        bad = dict(cone, **{field: {"gate": 1}})
        wrong = dict(row, take=dict(take, physical=dict(read_cone=bad)))
        with pytest.raises(ValueError, match="internal transition"):
            check.grade("async-observation", wrong)


def test_observation_and_capture_are_separate_from_clocked_performance(tmp_path):
    trial = dict(format="minechip/byte-observation-1", admission="DEFER",
                 side="A", scored=False, status="PASS", take={"status": "PASS"})
    io.freeze(tmp_path / "result.json", trial, False)
    with pytest.raises(ValueError, match="unsubstantiated"):
        kit._trial("one", tmp_path, "byte-observe", "PASS")
    assert kit._trial("one", tmp_path, "byte-observe", "SCREENED")["status"] == "SCREENED"
    for flag in ({"scored": True}, {"side": "C"}, {"admission": "PASS"}, {"status": "INVALID"}):
        with pytest.raises(ValueError):
            check.grade("byte-observe", {**trial, **flag})
    for outcome in ("INVALID", "REJECT"):
        raw = dict(trial, status=outcome, take={"status": outcome})
        assert check.grade("byte-observe", raw) == outcome
    pair = dict(format="minechip/byte-lab-1", base=io.BASE, game="Java 26.4",
                status="READY", scored=False)
    assert check.grade("byte-release", pair) == "SCREENED"
    with pytest.raises(ValueError):
        check.grade("byte-release", dict(pair, scored=True))
    capture = dict(format="minechip/byte-read-interfaces-1", status="DEFER", java=False, scored=False)
    assert check.grade("byte-interfaces", capture) == "DEFER"
    with pytest.raises(ValueError):
        check.grade("byte-interfaces", dict(capture, java=True))


def test_budget_excludes_missing_and_differently_facing_material():
    raw = dict(format="minechip/physical-relay-budget-2", mismatch=[], matched=True, absent=0)
    assert check.grade("relay-budget", raw) == "ANALYSIS"
    for m in ({"absent": 1}, {"mismatch": [1]}, {"matched": False}):
        with pytest.raises(ValueError, match="census"):
            check.grade("relay-budget", {**raw, **m})
    local = dict(format="minechip/paired-local-mesh-1", status="REJECT", production=False)
    assert check.grade("mesh-rescue", local) == "REJECT"
    with pytest.raises(ValueError):
        check.grade("mesh-rescue", dict(local, status="PASS"))
    with pytest.raises(ValueError):
        check.grade("mesh-rescue", dict(local, production=True))


def test_reference_last_keeps_the_first_blind_contract_separate():
    record = dict(format="minechip/byte-observation-2", admission="DEFER", side="B",
                  scored=False, status="REJECT", take={"status": "REJECT"}, startup_sha256="c"*64)
    assert check.grade("byte-armed", record) == "REJECT"
    assert check.grade("byte-armed", dict(record, status="PASS", take={"status": "PASS"})) == "SCREENED"
    for change in ({"side": "A"}, {"format": "minechip/byte-observation-1"}, {"scored": True},
                   {"startup_sha256": ""}, {"admission": "PASS"}, {"take": {"status": "PASS"}}):
        with pytest.raises(ValueError):
            check.grade("byte-armed", {**record, **change})
    with pytest.raises(ValueError):
        check.grade("byte-observe", record)


def test_six_step_traces_may_not_be_substituted_with_a_smoke_or_clock_receipt():
    order = ("forward", "reverse")
    shapes = ("base", "returns", "guarded")
    record = dict(format="minechip/address-install-crossover-1", status="REJECT", verdict="DEFER",
                  states=1779, edges=24, differences=[{"order": k} for k in order],
                  cases=dict.fromkeys(shapes), measurements={f"{v}-{o}": "f"*64 for v in shapes for o in order})
    assert check.grade("address-orders", record) == "REJECT"
    assert check.grade("address-orders", dict(record, status="SCREENED")) == "SCREENED"
    partial = {k: v for k, v in record["measurements"].items() if k != "returns-reverse"}
    for change in ({"status": "PASS"}, {"verdict": "PASS"}, {"states": 1778}, {"edges": 2},
                   {"differences": record["differences"][::-1]}, {"measurements": partial}, {"cases": {}}):
        with pytest.raises(ValueError, match="STEP"):
            check.grade("address-orders", {**record, **change})


def test_satisfied_address_slack_cannot_certify_whole_board():
    raw = dict(format="minechip/address-fast-transfer-1", fault={"status": "REJECT"},
               verdict="DEFER", status="SCREENED")
    assert check.grade("address-transfer", raw) == "DEFER"
    for m in ({"status": "PASS"}, {"fault": {"status": "PASS"}}, {"verdict": "PASS"}):
        with pytest.raises(ValueError):
            check.grade("address-transfer", {**raw, **m})


def test_no_credit_for_failed_arms_or_writes_under_a_different_protocol():
    exposure = dict(status="DEFER", java=False, scored=False, arrays=[{"status": "SCREENED"}])
    assert check.grade("rf-topology", exposure) == "DEFER"
    exposure["arrays"].append({"status": "REJECT"})
    assert check.grade("rf-topology", exposure) == "REJECT"
    row = dict(format="minechip/dual-read-controls-1", status="REJECT", scored=False,
               java=False, swapped={"native_result": "COUNTEREXAMPLE"})
    assert check.grade("rf-negative", row) == "REJECT"
    with pytest.raises(ValueError):
        check.grade("rf-negative", dict(row, swapped={"native_result": "PROVED"}))
    proposal = dict(format="minechip/collective-displacement-1", status="ANALYSIS",
                    scored=False, routing=None)
    assert check.grade("mesh-collective", proposal) == "ANALYSIS"
    with pytest.raises(ValueError):
        check.grade("mesh-collective", dict(proposal, status="SCREENED"))


def test_recovered_false_positive_still_requires_fresh_release():
    row = dict(format="minechip/pad-phase-witness-1", status="REPRODUCED", installation_status="FAILED",
               release_qualified=False, current_audit="PASS", false_positives=26, actual_negative_controls=2)
    assert check.grade("pad-phase", row) == "FAILED"
    for change in ({"release_qualified": True}, {"false_positives": 25}, {"actual_negative_controls": 0},
                   {"current_audit": "FAIL"}, {"installation_status": "CLOSED"}):
        with pytest.raises(ValueError):
            check.grade("pad-phase", {**row, **change})


def test_material_credit_cannot_be_presented_as_a_completed_implementation():
    bounds = dict(bare=100, catalogue_union=15, free_catalogue_floor=85)
    row = dict(format="minechip/mux-islands-1", status="ANALYSIS", baseline=io.BASE,
               production=False, lower=bounds)
    assert check.grade("mux-coverage", row) == "ANALYSIS"
    for change in ({"production": True}, {"lower": dict(bounds, free_catalogue_floor=84)}):
        with pytest.raises(ValueError):
            check.grade("mux-coverage", {**row, **change})


def test_both_negative_proofs_are_required_for_nested_write_apertures():
    traces = {k: {"status": "COUNTEREXAMPLE"} for k in ("guard", "masked")}
    traces["positive"] = {"status": "PROVED"}
    proof = dict(status="PROVED", total=43, original=11, exposed=32, proofs=traces)
    row = dict(format="minechip/paired-aperture-1", status="CUT_PROVED", full={"switched": 8},
               scored=False, production=False, verdict="DEFER", proof=proof)
    assert check.grade("nested-hold", row) == "CUT_PROVED"
    for change in ({"proof": dict(proof, exposed=31)}, {"scored": True}, {"verdict": "PASS"}):
        with pytest.raises(ValueError):
            check.grade("nested-hold", {**row, **change})
    traces["masked"]["status"] = "PROVED"
    with pytest.raises(ValueError):
        check.grade("nested-hold", row)
