"""Identical stimuli and pads, measured physical clocks and independent word checks."""

import pytest

from rededa import lvs
from rededa.verify import preview
from tools.weave3_micro import word


@pytest.fixture(scope="module")
def boards():
    return word.pairs(16)


@pytest.mark.parametrize("width", [8, 16, 32])
def test_same_primary_pins_and_workload_for_fragmented_and_shared_words(boards, width):
    a, b = boards[f"word{width}"]
    assert a.inputs == b.inputs and len(a.inputs) == width + 2
    assert a.outputs == b.outputs and len(a.outputs) == width
    assert a.late == b.late and len(a.late) == width
    assert a.vectors == b.vectors and len(a.vectors) == 32
    assert a.group == b.group == 2 and a.period_gt == b.period_gt
    assert a.details["redproof"]["reference_sha256"] == b.details["redproof"]["reference_sha256"]
    for board, sources in ((a, width // 2), (b, 1)):
        info = board.details
        assert info["redproof"]["status"] == "PROVED"
        assert info["redproof"]["checked_bits"] == 2 * width
        assert info["pulse_sources"] == info["enable_sockets"] == sources
        assert info["skew_rt"] == 0 and info["aperture_rt"] == 4
        assert board.period_gt >= 2 * info["delay_rt"] + 4 + 14
        assert info["enabled_cycles"] == 4
    assert b.details["clock_devices"] < a.details["clock_devices"]
    assert len(b.blocks) < len(a.blocks)


@pytest.mark.parametrize("side", [0, 1])
def test_word_clock_gates_are_closed_while_disabled_and_capture_each_write(boards, side):
    bench = boards["word8"][side]
    tile = word._assemble(8, bench.details["bits_per_pulse"])
    layout = tile.layout("word")
    layout["near_banks"] = True
    drives = [
        dict(gt=i * bench.period_gt, inputs=dict(zip(tile.inputs, map(int, drive), strict=True)))
        for i, (drive, _) in enumerate(bench.vectors)
    ]
    timing = preview.preview(layout, stimulus=drives)
    assert not timing["warnings"]
    mem = timing["memory"]
    assert mem["opened"] == mem["closed"] == 8 * bench.details["enabled_cycles"]
    assert all(w["close_gt"] - w["open_gt"] == 8 for w in mem["windows"])
    for i, (_, expected) in enumerate(bench.vectors):
        deadline = (i + 1) * bench.period_gt
        at = next(s["signals"] for s in reversed(timing["samples"]) if s["gt"] < deadline)
        assert "".join(str(int(at[name] > 0)) for name in tile.outputs) == expected


def test_extraction_and_proof_reject_a_missing_lock_or_swapped_data():
    tile = word._assemble(8, 8)
    x, y, z = tile.registers["word[0]"]["q"]
    del tile.blocks[x + 1, y, z]
    with pytest.raises(lvs.RuleError):
        word._verify(tile, 8, 8)
    tile = word._assemble(8, 2)
    pins = tile.inputs
    pins["din[0]"], pins["din[1]"] = pins["din[1]"], pins["din[0]"]
    with pytest.raises(ValueError, match="word correspondence failed"):
        word._verify(tile, 8, 2)
