"""Independent mixed-domain proof, cold-phase contract and negative controls."""

import json

import pytest

from tools.hybrid4 import proof, proof_strobe, verify_masks
from tools.hybrid4.alu import Alu
from tools.hybrid4.extract import Extracted
from tools.hybrid4.verify_alu import integer_check


@pytest.mark.parametrize("width", (8, 32))
def test_independent_integer_oracle_covers_every_limb(width):
    board = Alu(width, 3).build()
    e = Extracted(board)
    result = integer_check(e)
    assert result["exhaustive"] == (width == 8)
    assert result["rows"] == (262144 if width == 8 else 12288)
    assert result["combinations_per_limb"] == [1024] * (width // 4)
    assert len(proof.bitblast(e)["outputs"]) + len(e.locks) == (304 if width == 8 else 1120)


def test_clock_induction_and_missing_pulses(tmp_path):
    board = Alu(8, 3).build()
    dest = tmp_path / "strobe"
    record = proof_strobe.certify(board, dest)
    assert record["taps"] == 3 and record["checked_bits"] == 29
    assert {k: r["status"] for k, r in record["cases"].items()} == {
        "nominal": "PROVED", "lost": "COUNTEREXAMPLE", "double": "COUNTEREXAMPLE",
        "reader": "COUNTEREXAMPLE", "ignore_extra": "COUNTEREXAMPLE",
    }
    assert proof_strobe.certify(board, dest, replay=True) == record
    path = dest / "lost" / "counterexample.json"
    wrong = json.loads(path.read_bytes())
    wrong["inputs"]["command"] ^= 1
    path.write_text(json.dumps(wrong), encoding="utf8")
    with pytest.raises(ValueError, match="counterexample"):
        proof_strobe.certify(board, dest, replay=True)


def test_suppressed_carry_error_is_visible_only_on_the_internal_branch(tmp_path):
    board = Alu(8, 3).build()
    changed = verify_masks.inhibit(board)
    e = Extracted(changed)
    with pytest.raises(ValueError, match="propagate"):
        integer_check(e)
    for full, verdict in ((False,"PROVED"),(True,"COUNTEREXAMPLE")):
        folder = tmp_path / str(full)
        actual = verify_masks._prove(e, folder, full, False)
        assert actual["outcome"] == verdict
        assert verify_masks._prove(e, folder, full, True) == actual


def test_receipt_reextracts_from_blocks_and_rejects_lost_tap(tmp_path):
    board = Alu(8, 3).build()
    cert = proof.certify(board, tmp_path)
    assert cert["checked_bits"] == 304 and cert["status"] == "PROVED"
    stored = proof.load_board(tmp_path)
    assert proof.certify(stored, tmp_path, replay=True) == cert
    del stored.probes[0,"low"]
    with pytest.raises(ValueError, match="changed mixed certificate"):
        proof.certify(stored, tmp_path, replay=True)
