"""Extraction, timing and negative controls for the two event transport boards."""

from copy import deepcopy

import pytest

from rededa import lvs
from tools.weave3_micro import trunks


@pytest.fixture(scope="module")
def links():
    return trunks.pairs(36)


@pytest.mark.parametrize(("name", "span", "delays"), [
    ("rail", 69, (35, 8)),
    ("wall", 48, (49, 3)),
])
def test_trunks_use_matching_ports_and_restore_both_edges(links, name, span, delays):
    a, b = links[name]
    assert a.inputs == b.inputs and a.outputs == b.outputs and a.vectors == b.vectors
    assert len(a.inputs) == len(a.outputs) == 8
    assert a.geometry["chunks"] == b.geometry["chunks"]
    for board, delay in zip((a, b), delays, strict=True):
        info = board.details
        assert info["span"] == span and info["delay_rt"] == delay
        assert board.period_gt >= 2 * delay + 4 + 15
        assert info["lvs"] == info["preflight"]["status"] == "PASS"
        assert info["redproof"]["status"] == "PROVED"
        assert info["redproof"]["checked_bits"] == 8
        assert info["preflight"]["tested_interval_gt"] == info["min_edge_spacing_gt"]
        assert info["preflight"]["transitions_per_lane"] == 6
        for drive, expected in board.vectors:
            assert drive == expected
        for i in range(8):
            changes = {left[0][i] + right[0][i] for left, right in zip(board.vectors, board.vectors[1:])}
            assert changes == {"00", "01", "10", "11"}
    assert b.details["materials"]["waxed_copper_bulb"] == 8
    if name == "rail":
        assert b.details["materials"]["observer"] == 8 * 6
        assert b.details["materials"]["powered_rail"] == 8 * 6 * 9
    else:
        assert a.details["materials"]["observer"] == 47 * 8
        assert b.details["materials"]["observer"] == 8
        assert b.details["materials"]["deepslate_brick_wall"] == 48 * 8


@pytest.mark.parametrize(("name", "which", "q", "raw"), [
    ("rail", 1, (2, 72, 0), "powered_rail[shape=north_south]"),
    ("rail", 1, (11, 72, 0), "observer[facing=east]"),
    ("rail", 1, (67, 72, 0), "waxed_copper_bulb[lit=true]"),
    ("rail", 1, (0, 72, 0), "repeater[facing=west,delay=2]"),
    ("rail", 0, (36, 72, 0), None),
    ("wall", 0, (1, 96, 1), "observer[facing=down]"),
    ("wall", 1, (1, 121, 0), "iron_trapdoor[half=bottom,facing=south]"),
    ("wall", 1, (1, 121, 1), "deepslate_brick_wall[east=low,west=low,up=true]"),
    ("wall", 1, (1, 120, 2), None),
    ("wall", 1, (0, 80, 1), None),
    ("wall", 1, (1, 99, 1), None),
    ("wall", 1, (1, 72, 1), "waxed_copper_bulb[powered=true]"),
])
def test_invalid_taps_cannot_keep_an_old_trunk_proof(links, name, which, q, raw):
    board = deepcopy(links[name][which])
    if raw is None:
        del board.blocks[q]
    else:
        assert q in board.blocks
        board.blocks[q] = raw
    with pytest.raises(lvs.RuleError):
        trunks.audit(board)


@pytest.mark.parametrize("name", ["rail", "wall"])
def test_crossed_lanes_do_not_prove_even_if_timing_is_unchanged(links, name):
    board = deepcopy(links[name][1])
    board.outputs.reverse()
    with pytest.raises(ValueError, match="link equivalence failed"):
        trunks.audit(board)


@pytest.mark.parametrize("n", [0, -1, True, 1.0])
def test_nonpositive_campaign_is_rejected(n):
    with pytest.raises(ValueError):
        trunks.pairs(n)
