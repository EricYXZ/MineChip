"""Physical isolation, ownership and phase checks for independent command walls."""

from itertools import product

import pytest

from rededa.export import anvil
from tools.hybrid4 import wallclock
from tools.hybrid4.geometry import BASE, Tiles


def _board():
    board = Tiles()
    wallclock.install(board, 8, 10, [-8, 0, 4, 8], key="we")
    wallclock.install(board, 24, 10, [0, 4, 8])
    board.block(40, 10)
    board.pin("extra", 40, 10)
    return board


def test_recover_by_contact_and_expand_all_independent_command_phases():
    board = _board()
    clean, links, spines = wallclock.recover_many(board.blocks, reversed(board.pins.values()))
    c, w = board.pins["capture"], board.pins["we"]
    assert set(spines) == {c, w}
    assert links == {
        **{(8, BASE + y, 7): w for y in (-8, 0, 4, 8)},
        **{(24, BASE + y, 7): c for y in (0, 4, 8)},
    }
    assert (clean, links, spines) == wallclock.recover_many(
        dict(reversed(board.blocks.items())), (c, w)
    )
    assert set(board.pins.values()) <= clean.keys() and links.keys() <= clean.keys()
    assert spines[c].raw.keys().isdisjoint(spines[w].raw)
    assert {**clean, **spines[c].raw, **spines[w].raw} == board.blocks
    for capture, write in product((False, True), repeat=2):
        image = {}
        for control, phase in ((c, capture), (w, write)):
            wallclock.expand(spines[control], phase, image)
        for reader, control in links.items():
            x, y, z = reader
            flag = str(capture if control == c else write).lower()
            name, attrs = anvil._parse(image[x, y, z + 1])
            assert name == wallclock.BULB and attrs["lit"] == flag
            assert attrs["powered"] == "false"
            assert anvil._parse(image[x, y, z + 3])[1]["up"] == flag
            a, h, b = spines[control].head
            assert anvil._parse(image[a - 1, h, b])[1]["open"] == flag


def test_single_wall_compatibility_and_unbound_column_rejection():
    board = Tiles()
    wallclock.install(board, 8, 10, [0, 8])
    c = board.pins["capture"]
    clean, links, spines = wallclock.recover_many(board.blocks, (c,))
    assert wallclock.recover(board.blocks, c) == (clean, links, spines[c])
    dual = _board()
    with pytest.raises(ValueError, match="wall command"):
        wallclock.recover(dual.blocks, dual.pins["capture"])
    with pytest.raises(ValueError, match="wall command"):
        wallclock.recover_many(dual.blocks, (dual.pins["we"], dual.pins["extra"]))
    with pytest.raises(ValueError, match="no wall"):
        wallclock.recover_many({}, ())


@pytest.mark.parametrize(
    "point, state, failure",
    [
        ((8, 1, 10), None, "broken"),
        ((8, 14, 10), "glass", "capped"),
        ((8, 0, 9), "observer[facing=north]", "altered"),
        ((8, 0, 8), wallclock.BULB + "[lit=true]", "altered"),
        ((8, 0, 7), "comparator[mode=subtract,facing=south]", "altered"),
        ((7, 0, 7), "redstone_block", "reader side"),
        ((9, 0, 8), "redstone_block", "bulb contact"),
        ((9, 0, 10), "cyan_concrete", "horizontal contact"),
        ((6, 12, 9), "repeater[delay=1,facing=north]", "command has another"),
        ((5, 11, 10), "redstone_torch", "command has another"),
        ((7, 13, 9), "redstone_block", "actuator has another"),
        ((80, 0, 8), wallclock.BULB, "unverified"),
        ((80, 0, 9), "observer[facing=south]", "unverified"),
    ],
)
def test_cross_axis_contacts_and_hidden_devices_fail_closed(point, state, failure):
    board = _board()
    p = (point[0], BASE + point[1], point[2])
    if state is None:
        del board.blocks[p]
    else:
        board.blocks[p] = state
    with pytest.raises(ValueError, match=failure):
        wallclock.recover_many(board.blocks, board.pins.values())


def test_two_individually_valid_columns_cannot_claim_the_same_brace():
    # Stagger the taps so the sole physical overlap is the glass between
    # the two shafts. An extractor checking columns in isolation misses it.
    first, second = Tiles(), Tiles()
    wallclock.install(first, 8, 10, [0, 4])
    wallclock.install(second, 8, 12, [-8, 14], key="we")
    shared = first.blocks.keys() & second.blocks.keys()
    assert shared and all(first.blocks[p] == second.blocks[p] == wallclock.BRACE for p in shared)
    with pytest.raises(ValueError, match="share a physical contact"):
        wallclock.recover_many(
            {**first.blocks, **second.blocks}, (first.pins["capture"], second.pins["we"])
        )
