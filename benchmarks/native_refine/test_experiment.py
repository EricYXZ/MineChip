"""Exercise budget construction and replay the delivered MineChip evidence."""

from __future__ import annotations

import pytest

from . import audit, run


def test_equal_budget_replaces_tail_and_skips_shared_placements():
    base = [("alpha", "ports", 0), ("beta", "ports", 1), ("gamma", "ports", 2)]
    extra = [("beta", "ports", 3), ("delta", "ports", 4)]
    groups = audit.budgets(base, extra)
    assert groups == {
        "default": [0, 1, 2],
        "extra": [4],
        "expanded": [0, 1, 2, 4],
        "capped": [4, 0, 1],
    }
    with pytest.raises(ValueError, match="pin mismatch"):
        audit.budgets(base, [("alpha", "other pins", 3)])


def test_disqualified_points_count_against_the_budget():
    rows = [{"rejected": "overflow"}, {"rejected": "collision"}]
    assert audit.select([1, 0], rows, [12, 4]) == {
        "points": 2,
        "legal": 0,
        "winner": None,
        "physical_ns": 16,
    }


def test_replay_all_winning_placements_and_audit_the_budgets():
    summary = run.verify()
    assert summary["regression"]["default"]["n"] == 9
    assert summary["new"]["default"]["n"] == 6
    all_cases = summary["all"]
    assert all_cases["distinct_proofs"] >= 15
    assert all_cases["default"]["points"] == all_cases["capped"]["points"]
    assert (
        all_cases["expanded"]["points"]
        == all_cases["default"]["points"] + all_cases["extra"]["points"]
    )
    assert all_cases["expanded"]["losses"] == 0
    for group in audit.GROUPS:
        item = all_cases[group]
        assert item["wins"] + item["losses"] + item["ties"] == item["n"]
        assert 0 < item["legal"] <= item["points"]
