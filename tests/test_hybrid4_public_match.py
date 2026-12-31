"""Proof clocks may vary. Logical certificates, physical traces and holds may not."""

import pytest

from tools.hybrid4.public_match import _proof_profile


def test_equality_preserves_unknown_fields_and_logical_proof_timing():
    original = dict(status="PROVED", elapsed_ms=54., solver_ms=48., hold_rt=23,
                    subproof={"elapsed_ms": 4., "trace": "evidence"})
    first, clock = _proof_profile(original, ("elapsed_ms", "solver_ms"))
    assert clock == dict(elapsed_ms=54., solver_ms=48.)
    assert original["elapsed_ms"] == 54. and first["subproof"]["elapsed_ms"] == 4.
    second, other = _proof_profile(dict(original, elapsed_ms=175., solver_ms=130.),
                                    ("elapsed_ms", "solver_ms"))
    assert first == second and clock != other
    for changed in (dict(status="FAILED"), dict(hold_rt=22), dict(trace="different")):
        altered, _ = _proof_profile({**original, **changed}, ("elapsed_ms", "solver_ms"))
        assert altered != first


@pytest.mark.parametrize("bad", [-1, None, float("nan"), float("inf"), False, "10"])
def test_bad_proof_duration_is_an_error_even_when_ignored_for_equivalence(bad):
    with pytest.raises(ValueError, match="duration"):
        _proof_profile(dict(elapsed_ms=bad), ("elapsed_ms",))
