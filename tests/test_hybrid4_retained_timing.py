"""Constraints on the actual WA, WE and D intersections of the 8x4 tile."""

import pytest

from tools.hybrid4 import retained_lvs, retained_macro, retained_timing as timing


def test_clock_meetings_setup_hold_and_unique_real_watch_points():
    array = retained_lvs.Array(retained_macro.build())
    base = timing.bounds(array)
    strict = timing.bounds(array, setup_rt=2, hold_rt=4)
    assert base["open_relative_to_clk_rt"] == 31
    assert base["close_relative_to_open_rt"] == 6
    assert {p["index"] for p in base["inputs"]} == {0, 1, 2, 3, 4, 5, 6, 10}
    assert len({r["comparator"] for r in base["rows"]}) == 8
    for row in base["rows"]:
        assert len(row["requirements"]) == 8
        assert len(row["q_to_output_rt"]) == 4
        for witness in row["requirements"]:
            assert witness["closing_rt"] - witness["opening_rt"] == (
                6 if witness["pin"] in array.data else 4
            )
    for a, b in zip(base["inputs"], strict["inputs"], strict=True):
        assert a["latest_setup_rt"] - 1 == b["latest_setup_rt"]
        assert a["earliest_change_rt"] + 1 == b["earliest_change_rt"]
    with pytest.raises(ValueError, match="four-RT"):
        timing.bounds(array, width_rt=3)
