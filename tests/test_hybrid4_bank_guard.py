"""Small, non-admitting screens of direct mask gating in a physical binary bank."""

from __future__ import annotations

from copy import deepcopy

import pytest

from rededa.pnr import near_bank, near_bank_lvs
from tools.hybrid4 import bank_guard, bank_guard_study


@pytest.mark.parametrize(
    "width,groups,fold", [(8, 1, False), (8, 1, True), (8, 2, False), (8, 4, True)]
)
def test_real_group_guard_model_and_independent_local_truth(width, groups, fold):
    source = near_bank.make(range(8), width, groups, south_read=fold)
    e, base = near_bank_lvs._probe(source)
    original = source.blocks.copy()
    trial, columns, after = bank_guard.build(source)
    assert original == source.blocks
    assert len({c.enable for c in columns}) == groups
    assert len(columns) == width
    predicted = bank_guard.estimate(source, e, columns)
    bank_guard.check_estimate(
        bank_guard.metrics(source, (e, base)), bank_guard.metrics(trial, after), predicted
    )
    assert len(trial.registers) == len(source.registers) == 8 * width
    assert trial.registers == source.registers
    assert bank_guard.metrics(trial, after)["dual_role_pins"] == groups
    assert predicted["added_blocks"] > 0 and predicted["added_devices"] > 0


def test_guard_is_invariant_to_all_identifiers_and_order():
    source = near_bank.make(range(8), 8, 2, south_read=True)
    altered = deepcopy(source)
    mapping = {k: f"renamed_{i * 71}" for i, k in enumerate(source.inputs)}
    altered.inputs = {mapping[k]: p for k, p in reversed(list(source.inputs.items()))}
    altered.clock = mapping[source.clock]
    altered.outputs = {
        f"light{i}": p for i, p in enumerate(reversed(list(source.outputs.values())))
    }
    altered.registers = {
        f"r{i}": r for i, r in enumerate(reversed(list(source.registers.values())))
    }
    a, ac, _ = bank_guard.build(source)
    b, bc, _ = bank_guard.build(altered)
    assert a.blocks == b.blocks and ac == bc


def test_unmatched_or_already_guarded_master_fails_closed():
    source = near_bank.make(range(8), 8, 1, south_data=True)
    with pytest.raises(ValueError):
        bank_guard.build(source)
    good, cols, _ = bank_guard.build(near_bank.make(range(8), 8, 1))
    with pytest.raises(ValueError, match="additional driver"):
        bank_guard.build(good)
    altered = deepcopy(good)
    e, _ = near_bank_lvs._probe(good)
    merge = cols[0].junction
    (side,) = (q for q in e.driven[merge] if e.kind(q) == "repeater")
    del altered.blocks[side]
    with pytest.raises(ValueError, match="missing or cross-fed"):
        bank_guard.validate(altered, cols)


def test_arbitrary_state_redproof_hidden_branch_and_tick_pair(tmp_path):
    original = near_bank.make(range(4), 4, 2)
    folder = tmp_path / "evidence"
    options = dict(count=8, profiles=("idle", "mixed", "busy"), folder=folder, negative=True)
    receipt = bank_guard_study.compare(original, **options)
    assert receipt == bank_guard_study.compare(original, **options, replay=True)
    assert receipt["proof"]["state_bits"] == 16
    assert receipt["proof"]["checked_bits"] == 3 * 16 + 4
    assert receipt["missing_guard"]["public"]["status"] == "PROVED"
    assert receipt["missing_guard"]["full"]["status"] == "COUNTEREXAMPLE"
    cold = receipt["profiles"]["idle"]
    assert cold["guard"]["d_endpoint_changes"] == 0
    assert cold["guard"]["changes"] < cold["baseline"]["changes"]
    for pair in receipt["profiles"].values():
        assert pair["baseline"]["trace_sha256"] == pair["guard"]["trace_sha256"]
        assert all(
            pair[key]["changes"] >= pair[key]["phase_floor"] for key in ("baseline", "guard")
        )


def test_matched_input_legs_remove_excess_d_transitions_at_the_master():
    source = near_bank.make(range(8), 8, 2, south_read=True)
    cases = dict(count=12, profiles=("idle", "sparse", "mixed", "busy"))
    first = bank_guard_study.compare(source, **cases)
    second = bank_guard_study.compare(source, **cases, balance=True)
    assert first["profiles"]["mixed"]["guard"]["d_extra"] > 0
    for k, screen in second["profiles"].items():
        assert screen["guard"]["d_extra"] == 0
        assert screen["baseline"]["trace_sha256"] == screen["guard"]["trace_sha256"]
        assert screen["baseline"] == first["profiles"][k]["baseline"]
    assert second["guard"]["setup_rt"] == first["baseline"]["setup_rt"]
    assert second["guard"]["blocks"] > first["guard"]["blocks"]


def test_long_single_group_uses_two_folded_decks_without_moving_a_q(tmp_path):
    source = near_bank.make(range(8), 16, 1, south_read=True)
    with pytest.raises(ValueError, match="private D approach"):
        bank_guard.build(source, balance=True)
    variant, _, _ = bank_guard.build(source, balance="fold")
    assert variant.registers == source.registers
    assert sum(variant.inputs[k] != p for k, p in source.inputs.items()) > 0
    folder = tmp_path / "fold"
    result = bank_guard_study.compare(
        source, count=8, profiles=("mixed",), folder=folder, balance="fold"
    )
    assert result["profiles"]["mixed"]["guard"]["d_extra"] == 0
    assert result == bank_guard_study.replay(folder)
