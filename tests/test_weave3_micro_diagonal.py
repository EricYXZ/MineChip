"""Exercise actual stepped links and the independent block-level checker."""

from collections import Counter
from copy import deepcopy

import pytest

from rededa import lvs
from tools.weave3_micro import diagonal
from tools.weave3_micro.meter import source


@pytest.fixture(scope="module")
def links():
    return diagonal.pairs(64)["diagonal"]


def test_equal_launch_capture_activity_and_clock_budget(links):
    a, b = links
    assert a.inputs == b.inputs and a.outputs == b.outputs and a.vectors == b.vectors
    assert source(a)[1] == source(b)[1]
    assert a.period_gt == b.period_gt == 32
    assert a.bounds == b.bounds
    assert a.geometry["chunks"] == b.geometry["chunks"] == 28
    assert a.geometry["blocks"] == 18 * 28 and b.geometry["blocks"] == 16 * 28
    for board in links:
        assert all(drive == expected for drive, expected in board.vectors)
        for i in range(28):
            edges = {a[0][i] + b[0][i] for a, b in zip(board.vectors, board.vectors[1:])}
            assert edges == {"00", "01", "10", "11"}
        info = board.details
        assert info["lvs"] == info["preflight"]["status"] == "PASS"
        assert info["redproof"]["status"] == "PROVED" and info["redproof"]["checked_bits"] == 28
        assert info["delay_rt"] == 6 and info["core_delay_rt"] == 4
        assert info["rise"] == info["planar_distance"] == 4
        assert info["preflight"]["tested_interval_gt"] == 16
        result = lvs.extract(dict(inputs={f"d{i}": p for i, p in enumerate(board.inputs)},
                                  outputs={f"q{i}": p for i, p in enumerate(board.outputs)}),
                             board.blocks)
        for lane in range(28):
            one = {f"d{i}": int(i == lane) for i in range(28)}
            assert result.values(one)["outputs"] == {f"q{i}": int(i == lane) for i in range(28)}


def test_all_rotation_classes_and_all_six_reference_orders_are_real(links):
    a, b = links
    assert set(a.details["orders"]) == {"UURR", "URUR", "URRU", "RUUR", "RURU", "RRUU"}
    assert b.details["orders"] == {"WWWW": 28}
    assert b.details["bends"] == {"0": 4, "1": 8, "2": 8, "3": 8}
    for board, n, upright, side, core in ((a, 4, 2, 0, 10), (b, 2, 0, 4, 8)):
        materials = Counter(lvs.parse(raw)[0] for raw in board.blocks.values())
        assert materials["redstone_wall_torch"] == 28 * side
        assert materials["redstone_torch"] == 28 * upright
        glass = materials["cyan_stained_glass"] + materials["blue_stained_glass"]
        assert materials["repeater"] == glass == 28 * n
        assert board.details["core_blocks_per_lane"] == core
    directions = Counter(lvs.parse(raw)[1]["facing"] for raw in b.blocks.values()
                         if raw.startswith("redstone_wall_torch"))
    assert directions == {name: 28 for name in lvs.SIDE}


@pytest.mark.parametrize(("which", "point", "replacement"), [
    (0, (9, 71, 8), None),
    (0, (9, 72, 8), "repeater[facing=west,delay=2]"),
    (0, (12, 73, 8), "redstone_wall_torch[facing=east]"),
    (1, (9, 72, 8), "redstone_wall_torch[facing=west]"),
    (1, (10, 74, 8), None),
    (1, (12, 75, 8), "redstone_torch"),
    (1, (7, 71, 8), "cyan_concrete"),
    (1, (7, 72, 8), "repeater[facing=west,delay=1,locked=true]"),
    (1, (5, 72, 8), "lever[face=wall,facing=west,powered=true]"),
    (1, (13, 76, 8), "repeater[facing=east]"),
])
def test_physical_damage_and_precharged_links_cannot_reuse_an_old_proof(links, which, point, replacement):
    board = deepcopy(links[which])
    assert point in board.blocks
    if replacement is None:
        del board.blocks[point]
    else:
        board.blocks[point] = replacement
    with pytest.raises((lvs.RuleError, ValueError)):
        diagonal.audit(board)


def test_crossed_lanes_and_disconnected_material_are_rejected(links):
    board = deepcopy(links[1])
    board.outputs.reverse()
    with pytest.raises(ValueError, match="equivalence"):
        diagonal.audit(board)
    board.outputs.reverse()
    board.blocks[0, 72, 0] = "cyan_concrete"
    with pytest.raises(ValueError, match="unaccounted material"):
        diagonal.audit(board)


@pytest.mark.parametrize("count", [0, -1, 1.1, True])
def test_bad_campaign_lengths(count):
    with pytest.raises(ValueError):
        diagonal.pairs(count)
