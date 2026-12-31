"""The clock cost ledger distinguishes exact and partially observed pulses."""

from types import SimpleNamespace

import pytest

from rededa.verify import lvs
from tools.hybrid4 import clock_census, clock_data


def _network():
    # Two last-stage predicates can hide activity in their shared parent.
    fan = {1: (0, 7), 2: (1,), 3: (2, 8), 4: (3, 9), 5: (3, 10), 6: (5,)}
    e = SimpleNamespace(order=tuple(fan), inputs_by_device=fan)
    wave = SimpleNamespace(pulses={1}, source={p: 1 for p in fan})
    return e, wave


def test_hidden_clock_branch_preserves_the_union_bound_instead_of_summing_taps():
    e, wave = _network()
    values = clock_census._pulse_tree(e, wave, {4: 0b1100, 6: 0b0110}, 0b1111)
    assert values == {1: (4, 4), 2: (4, 4), 3: (3, 4), 4: (2, 2), 5: (2, 2), 6: (2, 2)}
    values = clock_census._pulse_tree(e, wave, {4: 0b1100, 6: 0b0110, 3: 0b1110}, 0b1111)
    assert values[3] == (3, 3)
    with pytest.raises(lvs.RuleError, match="without a parent pulse"):
        clock_census._pulse_tree(e, wave, {4: 0b1100, 6: 0b0110, 3: 0b1100}, 0b1111)
    with pytest.raises(lvs.RuleError, match="unmasked pulse"):
        clock_census._pulse_tree(e, wave, {2: 0b1100}, 0b1111)


def test_q_lift_lower_bound_uses_only_complete_measured_periods():
    points = tuple((0, 2*i, 0) for i in range(4))
    e = SimpleNamespace(
        order=points,
        inputs_by_device={p: ((points[i-1],) if i else ()) for i, p in enumerate(points)},
        reg={"x": dict(q=points[0])},
        kind=lambda p: ("redstone_torch" if p in points[1:] else "repeater"),
        inputs={}, subtract={}, hybrid_rom=None,
    )
    samples = [
        dict(rise_gt=t, observed_q=v, inputs="0")
        for t, v in [(1, "0"), (9, "1"), (31, "0"), (39, "0")]
    ]
    spec = dict(period_gt=8, inputs="0", registers=[dict(name="x")])
    report = clock_data.data(e, SimpleNamespace(time={}), samples, spec)
    assert report["complete_pairs"] == 2
    assert report["unbranched_lifts"]["q_columns"] == 1
    assert report["total_devices"] == 3
    assert report["calls"] == report["q_lift_calls"] == 3*42/2
    with pytest.raises(lvs.RuleError, match="held-zero"):
        clock_data.data(e, SimpleNamespace(time={}), samples, dict(spec, inputs="1"))


def test_reconcile_clock_segment_and_real_ticks_before_any_projection(tmp_path):
    (tmp_path / "activity.csv").write_text(
        "changes,neighbor_calls,max_changes_per_gt,torch_changes\n2,84,1,2\n", encoding="ascii",
    )
    clock = tmp_path / "wallclock.csv"
    clock.write_text(
        "gt,segment,start_ns,tick_ns,changes,neighbor_calls\n"
        "1,0,5,100,1,42\n2,0,105,20,0,0\n3,0,125,100,1,42\n",
        encoding="ascii",
    )
    (tmp_path / "gated-windows.csv").write_text("edge\n", encoding="ascii")
    (tmp_path / "run-trace.csv").write_text(
        "status,observed_q,expected_q,observed,expected\nPASS,1,1,0,0\nPASS,0,0,1,1\n",
        encoding="ascii",
    )
    measured, _, _ = clock_census.measured(tmp_path, 2)
    assert measured["calls"] == 42 and measured["elapsed_ns"] == 120
    assert measured["idle_median_ns"] == 20
    estimate = clock_census.scenario(measured, 21)
    assert estimate["models"]["idle_floor"]["gt_per_s"] == 1e9/40
    assert estimate["models"]["zero_background"]["gt_per_s"] == 1e9/30
    clock.write_text(clock.read_text().replace(",1,42", ",1,41"), encoding="ascii")
    with pytest.raises(lvs.RuleError, match="counters differ"):
        clock_census.measured(tmp_path, 2)
