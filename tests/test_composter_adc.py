"""Check the static transfer from actual directed block rows at pitch four."""

from collections import Counter

import pytest

from rededa import composter_adc as adc


def test_three_bit_stable_code_and_reject_transient_or_invalid_levels():
    for level, code in zip((0, 1, 2, 3, 4, 5, 6, 8), range(8), strict=True):
        assert adc.transfer(level) == tuple((code >> i) & 1 for i in range(3))
    for invalid in (-1, 7, 9, 15, True, 2.0, "3"):
        with pytest.raises(ValueError):
            adc.transfer(invalid)


def test_complete_eleven_lane_footprint_and_analog_timing():
    tile = adc.build((11, -36, 20))
    assert tile["probes"] == [(21, -36, 22), (16, -36, 22), (11, -36, 22)]
    assert tile["outputs"] == [(21, -36, 23), (16, -36, 23), (11, -36, 23)]
    report = adc.verify(tile, channels=11, pitch=4)
    assert report["status"] == "PASS"
    assert report["arrival_rt"] == [16, 9, 3]
    assert 2 * max(report["arrival_rt"]) < report["settle_gt"]
    assert report["blocks_per_lane"] == 57
    occupied = set()
    for lane in range(11):
        part = adc.build((11, -36, 20 + 4 * lane))
        cells = {tuple(row[:3]): row[3] for row in part["rows"]}
        assert len(cells) == len(part["rows"]) and part["input"] not in cells
        assert all(cells[p] == "repeater[delay=1,facing=north]" for p in part["probes"])
        assert all(cells[p] == "orange_concrete" for p in part["outputs"])
        assert Counter(v for v in cells.values() if v.startswith("composter")) == {
            "composter[level=2]": 2,
            "composter[level=4]": 3,
            "composter[level=8]": 1,
        }
        points = {*cells, part["input"]}
        assert points.isdisjoint(occupied)
        occupied.update(points)
    assert len(occupied) == 11 * 58
    with pytest.raises(ValueError, match="pitch"):
        adc.verify(pitch=3)


@pytest.mark.parametrize(
    "position,replacement",
    [
        ((2, 0, 2), "composter[level=6]"),
        ((3, 0, 2), "comparator[mode=compare,facing=west]"),
        ((4, 0, 0), "comparator[mode=compare,facing=west]"),
        ((5, 0, 3), "repeater[delay=1,facing=north]"),
        ((10, 0, 2), "repeater[delay=1,facing=south]"),
        ((4, -1, 1), None),
    ],
)
def test_wrong_threshold_wrong_borrow_or_a_missing_support_is_detected(position, replacement):
    tile = adc.build()
    row = next(r for r in tile["rows"] if tuple(r[:3]) == position)
    if replacement:
        row[3] = replacement
    else:
        tile["rows"].remove(row)
    with pytest.raises(ValueError):
        adc.verify(tile)


def test_side_diode_must_not_lock_an_output_or_backfeed_the_next_input():
    tile = adc.build()
    tile["rows"].extend(
        [
            [1, -1, 2, "light_gray_concrete", "unexpected", "support"],
            [1, 0, 2, "repeater[delay=1,facing=east]", "unexpected", "lock"],
        ]
    )
    with pytest.raises(ValueError, match="lock"):
        adc.verify(tile)
    tile = adc.build()
    output = tile["outputs"][0]
    row = next(r for r in tile["rows"] if tuple(r[:3]) == output)
    row[3] = "repeater[delay=1,facing=north]"
    tile["rows"].append([10, -1, 3, "light_gray_concrete", "unexpected", "support"])
    with pytest.raises(ValueError):
        adc.verify(tile)
