"""An old output-only pass must not erase an unexpected internal transition."""

import pytest

from tools.hybrid4.mask_history import classify


def _observation(extra=0, missing=0):
    return dict(status="FAIL" if extra or missing else "PASS", stages=[
        dict(stage=j, expected=20, observed=20+extra-missing, unexpected=extra, missing=missing)
        for j in range(4)
    ])


@pytest.mark.parametrize("extra,missing", [(1, 0), (0, 1), (4, 4)])
def test_control_loss_or_glitch_forces_rejection(extra, missing):
    checks = _observation(extra, missing)
    assert classify("PASS", checks) == "REDESIGN"
    assert classify("REDESIGN", checks) == "REDESIGN"
    checks["status"] = "PASS"
    with pytest.raises(ValueError):
        classify("PASS", checks)


def test_chain_integrity_and_no_rehabilitation():
    assert classify("REDESIGN", _observation()) == "REDESIGN"
    sample = _observation()
    sample["stages"][2]["expected"] -= 1
    with pytest.raises(ValueError, match="totals"):
        classify("PASS", sample)
    sample["stages"].pop()
    with pytest.raises(ValueError, match="incomplete"):
        classify("PASS", sample)
