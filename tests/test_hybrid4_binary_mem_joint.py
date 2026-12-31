"""The dual-read joint release must preserve every word, even at hidden addresses."""

from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from tools.hybrid4 import binary_mem, binary_mem_joint as joint, mem_workload


@pytest.fixture(scope="module")
def board():
    return binary_mem.build(16, 8, 2)


def _rows():
    transactions = [
        (0x51, 0, (0, 0), 1),
        (0xC6, 15, (15, 0), 1),
        (0xFF, 15, (0, 15), 0),
        (0xE8, 4, (0, 15), 1),
        (0x00, 0, (4, 0), 1),
        (0x00, 0, (0, 0), 0),
    ]
    return [r for i, r in enumerate(mem_workload.apply(8, 2, transactions)) if i % 6 != 2]


def test_joint_release_audits_all_state_including_warmup_and_sentinel(board):
    rows = _rows()
    result = joint.verify(board, rows, warmup=1, sentinel=1)
    assert json.loads(json.dumps(result)) == result
    assert result["status"] == "PASS" and result["cycles"] == 4 and result["phases"] == 30
    assert result["storage_bits"] == 128 and result["lamps"] == 16
    assert result["capture_rt"] == 17 and result["mean_ticks"] == sum(result["mean_phase_ticks"])
    assert result["max_from_setup_rt"] > result["capture_rt"]
    assert not result["missing_edges"] and not result["extra_word_edges"]
    assert not result["extra_output_edges"]
    digest = sha256()
    old_words, old_lamps = 0, 0
    words, lights = 0, 0
    for row in rows:
        state = bytes(row.words)
        bits = int(row.held[::-1], 2)
        digest.update(row.drive.encode("ascii") + state + bits.to_bytes(2, "little"))
        value = int.from_bytes(state, "little")
        words += (value ^ old_words).bit_count()
        lights += (bits ^ old_lamps).bit_count()
        old_words, old_lamps = value, bits
    assert result["state_sha256"] == digest.hexdigest()
    assert (result["word_edges"], result["lamp_edges"]) == (words, lights)
    # The scoring window must never trim the scope of the physical audit.
    all_rows = joint.verify(board, rows, 0, 0)
    for key in ("state_sha256", "edges_sha256", "word_edges", "lamp_edges"):
        assert all_rows[key] == result[key]


@pytest.mark.parametrize("fault", ["clk", "we", "address", "unread", "held", "truncated"])
def test_reject_changed_grammar_and_self_inconsistent_oracle(board, fault):
    rows = _rows()
    if fault in ("clk", "we", "address"):
        index = {"clk": -2, "we": -3, "address": 8}[fault]
        drive = list(rows[2].drive)
        drive[index] = str(1 - int(drive[index]))
        rows[2] = replace(rows[2], drive="".join(drive))
    elif fault == "unread":
        values = list(rows[1].words)
        values[3] ^= 4
        rows[1] = replace(rows[1], words=tuple(values))
    elif fault == "held":
        rows[3] = replace(rows[3], held="0" * 16)
    else:
        rows.pop()
    with pytest.raises(ValueError, match="joint release|phase oracle|five-phase"):
        joint.verify(board, rows, 0, 0)


def test_hidden_storage_glitch_and_silent_lamp_loss_are_both_fatal():
    rows = _rows()[:5]
    # A single Q and lamp suffice to inject a temporary, subsequently
    # recovered error, independently of the full array's scheduler.
    audit = joint._Audit(rows, [0, 1, 1, 3, 3], ["q"], ["lamp"], 100)
    audit.changed_at(SimpleNamespace(now=105), "q", 15)
    with pytest.raises(ValueError, match="misaligned Q"):
        audit.changed_at(SimpleNamespace(now=107), "q", 0)
    with pytest.raises(ValueError, match="missing Q or lamp"):
        audit.finish(5)
