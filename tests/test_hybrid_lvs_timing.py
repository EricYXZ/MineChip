"""The independent path pass may not accept a forged delay or dropped arc."""

import pytest

from rededa.pnr.clocktree import ring
from rededa.verify import hybrid_timing, lvs
from test_near_bank import _mixed


def _ring():
    board, _, _ = _mixed()
    pad = board.inputs[board.clock]
    for mapping in (board.blocks, board.classes, board.tags):
        del mapping[pad]
    ring(board, 20, 20, -4, 1, 110)
    board.put((20, 21, -4), "redstone_torch")
    board.solid((20, 22, -4), "clock")
    board.put((20, 23, -4), "redstone_torch")
    e = lvs.Extractor(vars(board), board.blocks)
    return e, e.extract()


def test_second_clock_sweep_matches_each_physical_bound():
    e, result = _ring()
    second = hybrid_timing.audit(e, result)
    tree = result.stats["cts"]
    assert second["insertion_rt"] == tree["insertion_rt"] == 29
    assert second["feedback_rt"] == tree["feedback_rt"]
    assert second["delay_rt"] == result.stats["delay_rt"]
    assert second["min_hold_rt"] == min(
        r["hold_rt"] for r in e.reg.values() if r["hold_rt"] is not None
    )
    assert second["min_half_rt"] == tree["min_half_rt"]
    for key in ("shortest_hold", "longest_setup"):
        path = second[key]
        assert path["steps"] and path["arrival_rt"] - path["start_rt"] == sum(
            step[-1] for step in path["steps"]
        )


@pytest.mark.parametrize(
    "fault", ("zero-return", "missing-driver", "early-data", "long-hold", "clock")
)
def test_path_cross_check_fails_closed(fault):
    e, result = _ring()
    pair = next(r for r in e.reg.values() if "master" in r)
    if fault == "zero-return":
        e.delay[pair["q"]] = 0
    elif fault == "missing-driver":
        q = next(p for p in e.order if len(e.inputs_by_device[p]) > 1)
        e.inputs_by_device[q] = e.inputs_by_device[q][1:]
    elif fault == "early-data":
        e.arr[pair["d"]] -= 1
    elif fault == "long-hold":
        r = next(r for r in e.reg.values() if r["hold_rt"] is not None)
        r["hold_rt"] += 1
    else:
        result.stats["cts"]["feedback_rt"] -= 1
    with pytest.raises(lvs.RuleError, match="HYBRID.TIMING"):
        hybrid_timing.audit(e, result)
