"""A reproduced side input must preserve both the failure and its geometry."""

import json

import pytest

from tools.hybrid4 import evidence_kit, rejected_socket as study


def test_only_the_precise_failed_readback_and_real_clock_are_allowed(monkeypatch):
    point = (-1, 2, 3)
    blocks = {point: "redstone_block", **{
        (0, level, 3): "red_concrete" if level % 2 else "redstone_torch"
        for level in range(7)
    }}

    def rejected(*args):
        raise ValueError(f"side input on ROM clock feedthrough at {point}")

    monkeypatch.setattr(study.hex_program, "decode", rejected)
    data = study.fault(blocks, {"y": 0})
    assert data["point"] == point and data["adjacent"][0]["site"] == (0, 2, 3)
    del blocks[0, 4, 3]
    with pytest.raises(ValueError, match="no clock column"):
        study.fault(blocks, {"y": 0})
    del blocks[point]
    with pytest.raises(ValueError, match="not bound"):
        study.fault(blocks, {"y": 0})
    monkeypatch.setattr(study.hex_program, "decode", lambda *_: ())
    with pytest.raises(ValueError, match="no longer shows"):
        study.fault(blocks, {})


@pytest.mark.parametrize("mode,family", evidence_kit.DIAGNOSTIC_INPUTS.items())
def test_study_cannot_enter_a_production_slot(tmp_path, mode, family):
    receipt = tmp_path / evidence_kit.RECEIPTS[mode]
    receipt.write_text(json.dumps({"format": family}), encoding="utf8")
    with pytest.raises(ValueError, match="production"):
        evidence_kit._trial("data", tmp_path, mode, "PASS")
    grade = "REPLAYED" if mode == "pad-study" else "REJECT"
    assert evidence_kit._trial("data", tmp_path, mode, grade)["status"] == grade
    receipt.write_text(json.dumps({"format": "other"}), encoding="utf8")
    with pytest.raises(ValueError, match="production"):
        evidence_kit._trial("data", tmp_path, mode, grade)
