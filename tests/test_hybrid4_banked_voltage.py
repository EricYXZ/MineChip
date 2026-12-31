"""Byte-level storage timing, wiring, full-pulse and enrollment counterexamples."""

from copy import deepcopy

import pytest

from tools.hybrid4 import banked_voltage as tile, banked_voltage_check as check
from tools.hybrid4 import banked_voltage_clock as clock, banked_voltage_gt as wave
from tools.hybrid4 import banked_wave_audit as audit


@pytest.mark.parametrize("width", (0, 1, 4, True, 12, 36))
def test_no_partial_byte_or_unfitted_word(width):
    with pytest.raises(ValueError, match="byte slices"):
        tile.build(width)


def test_each_enable_only_owns_its_eight_bits_on_a_shared_control():
    body = tile.build(32, aligned=True)
    lanes = check.extract(body)
    assert len(lanes) == 8
    assert len({c.junction for lane in lanes for c in lane.cells}) == 64
    assert len({e.we for e in lanes}) == 4
    assert len({(e.open_rt, e.inhibit_rt, e.close_rt) for e in lanes}) == 1
    assert {e.ra for e in lanes} == {tuple(body.inputs[35:38])}
    assert all(lanes[k].we == lanes[k+1].we for k in range(0, 8, 2))
    clocked = clock.attach(body)
    ports = clock.validate(clocked, lanes)
    summary = clock.sweep(clocked, ports)
    assert len(ports) == 12 and summary["cases"] == 42 and summary["width_rt"] == 4
    clocked.blocks[clocked.pulse] = "cyan_concrete"
    with pytest.raises(ValueError):
        clock.validate(clocked, lanes)


def test_physical_masks_and_upper_aperture_cannot_be_relabelled():
    body = tile.build(16)
    cross = deepcopy(body)
    cross.inputs[-3], cross.inputs[-2] = cross.inputs[-2], cross.inputs[-3]
    with pytest.raises(ValueError, match="foreign"):
        check.extract(cross)
    cross = deepcopy(body)
    p = cross.lane_probes[0]["word", 1]
    q = p[0]-1, p[1], p[2]
    assert "delay=3" in cross.blocks[q]
    cross.blocks[q] = cross.blocks[q].replace("delay=3", "delay=1")
    with pytest.raises(ValueError, match="skew"):
        check.extract(cross)
    extra = deepcopy(body)
    extra.blocks[100, 100, 100] = "cyan_concrete"
    with pytest.raises(ValueError, match="orphan"):
        check.extract(extra)


def test_every_mask_and_ordered_amplitude_pair_is_actually_exercised():
    ops = wave.operations(32)
    assert len(ops) == 1610
    assert len({(w, r, mask) for _, w, r, mask in ops}) == 1024
    observed = [set() for _ in range(8)]
    words = (0,) * 8
    for data, w, r, enable in ops:
        previous = words
        words = wave.transition(previous, data, w, enable, 32)
        assert all(x == y for i, (x, y) in enumerate(zip(previous, words, strict=True)) if i != w)
        for lane in range(8):
            a = (previous[w] >> (4*lane)) & 15
            b = (words[w] >> (4*lane)) & 15
            if not enable >> (lane//2) & 1:
                assert a == b
            elif r == w:
                observed[lane].add((a, b))
    assert all(len(seen) == 256 for seen in observed)


@pytest.mark.parametrize("aligned,expected", [(False, "REJECT"), (True, "SCREENED")])
def test_do_not_promote_stable_reads_if_the_mask_data_input_glitches(tmp_path, aligned, expected):
    root = tmp_path / "pulse"
    raw = wave.run(root, 8, limit=4, half_gt=350, aligned=aligned)
    assert raw["status"] == "SCREENED"
    result = audit.run(tmp_path / "all", root)
    assert result["status"] == expected
    if not aligned:
        assert result["exposures"][0]["excess"]["din"] > 0
    assert result == audit.run(tmp_path / "all", root, replay=True)
    assert raw == wave.run(root, 8, limit=4, half_gt=350, aligned=aligned, replay=True)
    with (root / "events-0.bin.gz").open("ab") as stream:
        stream.write(b"x")
    with pytest.raises((OSError, ValueError, EOFError)):
        audit.run(tmp_path / "all", root, replay=True)
