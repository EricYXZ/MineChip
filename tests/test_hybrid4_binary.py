"""Real binary ALU controls, independently re-extracted before and after serialization."""

from __future__ import annotations

from copy import deepcopy
import json
import subprocess

import pytest

from rededa import lvs
from rededa.export import anvil
from tools.hybrid4 import binary


def _bits(value, width):
    return f"{value & ((1 << width)-1):0{width}b}"[::-1]


@pytest.fixture(scope="module")
def small():
    return binary.build(8)


@pytest.mark.parametrize("width", [8, 32])
def test_binary_data_hold_and_all_flags(width, small):
    board = small if width == 8 else binary.build(width)
    graph, physical = binary.extract(board)
    n = width + 4
    assert set(physical["lock_arrivals_rt"]) == {physical["capture_rt"]-1}
    assert physical["delay_rt"] > 0 and physical["capture_skew_rt"] == 0
    assert len(graph["outputs"]) == 3*n and len(graph["state"]) == len(graph["next"]) == n
    assert not any(b.startswith(("comparator", "redstone_wire", "piston")) for b in board.blocks.values())
    taps, read = binary.probes(board)
    assert taps == list(board.probes.values()) and taps[n:] == board.late
    assert len(taps) == len(set(taps)) == 2*n
    evaluate = binary.imager(board)
    mask, high = (1 << width)-1, 1 << (width-1)
    # Carry, zero, sign, overflow. Signed overflow can occur with or without
    # an unsigned carry. Borrow-in on subtraction has the opposite polarity.
    for a, b, sub, cin, word, flags in (
        (0, 0, 0, 0, 0, "0100"),
        (mask, 0, 0, 1, 0, "1100"),
        (0, 0, 1, 1, mask, "1010"),
        (high-1, 0, 0, 1, high, "0011"),
        (high, 1, 1, 0, high-1, "0001"),
        (high-1, high, 1, 0, mask, "1011"),
        (high, high, 0, 0, 0, "1101"),
        (15, 1, 0, 0, 16, "0000"),
    ):
        inputs = _bits(a, width)+_bits(b, width)+f"{sub}{cin}"
        live = _bits(word, width)+flags
        for opened in (0, 1):
            held = live if opened else "10"*(n//2)
            drive = inputs+str(opened)
            assert read(drive, held) == (live+held).replace("1", "f")
            image, comparators = evaluate(drive, held)
            assert not comparators and image.keys() == board.blocks.keys()
            for p, bit in zip(board.late, held, strict=True):
                kind, fields = anvil._parse(image[p])
                assert kind == "repeater" and fields["locked"] == str(not opened).lower()
                assert fields["powered"] == str(bool(int(bit))).lower()
            assert "".join(str(int(anvil._parse(image[p])[1]["lit"] == "true"))
                           for p in board.outputs) == held
    with pytest.raises(ValueError, match="capture reference"):
        read("0"*(len(board.inputs)-1)+"1", "0"*n)


def test_binary_proof_replays_without_router_or_game(tmp_path, small, monkeypatch):
    folder = tmp_path / "binary"
    result = binary.certify(small, folder)
    assert result["status"] == "PROVED" and result["checked_bits"] == 48
    assert result["integer"]["rows"] == 1 << 18 and result["integer"]["exhaustive"]

    def forbid(*args, **kwargs):
        pytest.fail("offline proof launched another program")

    monkeypatch.setattr(subprocess, "Popen", forbid)
    restored = binary.load(folder)
    assert restored == small
    assert binary.certify(restored, folder, replay=True) == result
    data = json.loads((folder / "physical.json").read_bytes())
    data["outputs"]["live0"] = data["outputs"]["live1"]
    (folder / "physical.json").write_text(json.dumps(data))
    with pytest.raises(ValueError, match="changed binary certificate"):
        binary.certify(restored, folder, replay=True)
    with (folder / "pins.json").open("ab") as witness:
        witness.write(b" ")
    with pytest.raises(ValueError, match="changed binary image"):
        binary.load(folder)


def test_reject_missing_storage_skew_and_unobserved_mutations(small):
    board = deepcopy(small)
    del board.blocks[board.late[0]]
    with pytest.raises(ValueError):
        binary.extract(board)
    board = deepcopy(small)
    e, live, locks = binary._trace(board)
    contact = e.locks[locks[0]]
    delay = e.delay[contact]
    board.blocks[contact] = board.blocks[contact].replace(f"delay={delay}", f"delay={delay%4+1}")
    with pytest.raises(ValueError, match="skew"):
        binary.extract(board)
    board = deepcopy(small)
    # With sample low a swapped data lead is invisible at every lamp.
    # The locked state remains right, yet the physical truth table must fail.
    board.inputs[0], board.inputs[1] = board.inputs[1], board.inputs[0]
    with pytest.raises(ValueError, match="truth table"):
        binary._truth_table(board)
    assert all(e.kind(p) in lvs.TORCH | {"repeater"} for p in live)
