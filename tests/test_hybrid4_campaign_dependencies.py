"""A selected logical board also replays its earlier attempts."""

import pytest

from tools.hybrid4.campaign_replay import _board_cases


def _ledger():
    paths = [
        ("bare", "a/java/bare-001", "release", "CLOSED"),
        ("first", "a/java/packaged-001", "release", "INVALID"),
        ("final", "a/java/packaged-002", "release", "CLOSED"),
        ("broken", "a/meter-01", "failed", "FAILED"),
        ("valid", "a/meter-02", "family-meter", "REDESIGN"),
        ("unrelated", "b/java/packaged-001", "release", "CLOSED"),
        ("first_alt", "p/release-001", "failed", "FAILED"),
        ("replacement", "p/release-002", "release", "CLOSED"),
    ]
    return {k: dict(path="evidence/" + p, protocol=kind, status=status)
            for k, p, kind, status in paths}


def test_targeted_board_includes_only_its_own_attempt_series():
    selected = _board_cases(_ledger(), dict(role="family", bare="bare", package="final", meter="valid"))
    assert selected == {"bare", "first", "final", "broken", "valid"}
    other = _board_cases(_ledger(), dict(role="medium", bare="bare", package="replacement"))
    assert other == {"bare", "first_alt", "replacement"}


@pytest.mark.parametrize("key", ["first", "broken"])
@pytest.mark.parametrize("change", ["drop", "duplicate", "success", "wrong_kind"])
def test_suppressing_a_prior_trial_prevents_a_board_replay(key, change):
    rows = _ledger()
    if change == "drop":
        del rows[key]
    elif change == "duplicate":
        rows["copy"] = dict(rows[key])
    elif change == "wrong_kind":
        rows[key]["protocol"] = "views"
    else:
        rows[key]["status"] = "PASS"
    with pytest.raises(ValueError):
        _board_cases(rows, dict(role="family", bare="bare", package="final", meter="valid"))
