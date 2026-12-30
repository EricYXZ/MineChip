"""A physical 32-bit identity link, including its strength converters."""

import pytest

from tools.weave3_micro import hexbus


@pytest.fixture(scope="module")
def pair():
    return hexbus.pairs(32)["hex32"]


def test_hex_compares_equal_binary_work_and_includes_both_codecs(pair):
    a, b = pair
    assert a.vectors == b.vectors
    assert all(i == o and len(i) == 32 for i, o in a.vectors)
    for offset in range(0, 32, 4):
        for start in (0, 16):
            codes = {int(i[offset:offset + 4][::-1], 2) for i, _ in b.vectors[start:start + 16]}
            assert codes == set(range(16))
    for board, tracks in zip(pair, (32, 8), strict=True):
        d = board.details
        assert len(board.inputs) == len(board.outputs) == 32
        assert d["tracks"] == d["isolated_lanes"] == tracks
        assert d["trunk_length"] == 96 and d["trunk_delay_rt"] == 48
        assert d["trunk_blocks"] == 144 * tracks
        assert d["tx_blocks"] + d["trunk_blocks"] + d["rx_blocks"] == len(board.blocks)
        assert board.period_gt >= 2 * d["delay_rt"] + 18
        assert d["analog_inputs"] == 0 and "barrel" not in d["materials"]
        assert d["lvs"] == "PASS" and d["redproof"]["status"] == "PROVED"
        assert d["redproof"]["checked_bits"] == 32
    assert a.details["redproof"]["reference_sha256"] == b.details["redproof"]["reference_sha256"]
    assert a.details["redproof"]["physical_graph_sha256"] != b.details["redproof"]["physical_graph_sha256"]
    assert b.details["levels_per_lane"] == 16
    assert b.details["tx_blocks"] > a.details["tx_blocks"]
    assert b.details["rx_blocks"] > a.details["rx_blocks"]
    assert b.details["delay_rt"] > a.details["delay_rt"]
    assert len(b.blocks) < len(a.blocks)
    assert set(b.late) == {p for p, raw in b.blocks.items()
                           if raw.startswith(("redstone_block", "composter["))}


def test_hex_redproof_rejects_an_incorrect_receiver_threshold(pair):
    _, b = pair
    blocks = dict(b.blocks)
    # This moves the high-bit decision point without disturbing any trunk.
    blocks[hexbus.SPAN - 1, hexbus.BASE, 3] = "composter[level=6]"
    with pytest.raises(ValueError, match="incorrect decoded binary word"):
        hexbus.verify(blocks, b.inputs, b.outputs, encoded=True)


def test_hex_rejects_crossed_contacts_even_with_uniform_lane_stimulus(pair):
    _, b = pair
    inputs = b.inputs.copy()
    inputs[0], inputs[4] = inputs[4], inputs[0]
    with pytest.raises(ValueError, match="crossed lane"):
        hexbus.verify(b.blocks, inputs, b.outputs, encoded=True)


@pytest.mark.parametrize("change", ["support", "launch", "lamp", "extra"])
def test_hex_rejects_invalid_material_or_connection(pair, change):
    _, b = pair
    blocks = dict(b.blocks)
    if change == "support":
        del blocks[1, hexbus.BASE - 1, 0]
    elif change == "launch":
        blocks[-15, hexbus.BASE, 2] = "composter[level=2]"
    elif change == "lamp":
        x, y, z = b.outputs[0]
        blocks[x, y + 1, z] = "redstone_block"
    else:
        blocks[5, hexbus.BASE, 12] = "redstone_block"
    with pytest.raises(ValueError):
        hexbus.verify(blocks, b.inputs, b.outputs, encoded=True)
