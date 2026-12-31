"""A positive sub-check must not turn an unfinished engineering study into admission."""

import pytest

from tools.hybrid4 import diagnostic_replay as check, evidence_kit as kit, lab_io as io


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
