"""Native two-stage bridge controls, physical corridor and negative proofs."""

from copy import deepcopy
from itertools import product
import json
import subprocess

import pytest

from rededa.export import anvil
from tools.hybrid4 import binary_bridge as bb
from tools.hybrid4 import bridge_workload as workload


@pytest.fixture(scope="module")
def small():
    return bb.build(8)


def test_independent_645_bit_proof_and_hidden_fault_replay(tmp_path, monkeypatch):
    board = bb.build(32, 16)
    cert = bb.certify(board, tmp_path)
    assert cert["status"] == "PROVED" and cert["lvs"] == "PASS"
    assert cert["checked_bits"] == 645 and cert["masks"] == 64
    assert cert["sample_locks"] == 64 and cert["commit_locks"] == 65
    assert not cert["sample_skew_rt"] and not cert["capture_skew_rt"]
    assert cert["mutations"]["masked"]["mismatches"] == ["leg1"]
    assert {x["status"] for x in cert["mutations"].values()} == {"COUNTEREXAMPLE"}
    assert set(cert["mutations"]) == {"masked", "sample", "commit", "branch"}

    def forbidden(*args, **kwargs):
        pytest.fail("replay must not start a native solver")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    stored = bb.load(tmp_path)
    assert stored == board
    assert bb.certify(stored, tmp_path, replay=True) == cert
    fault = tmp_path / "masked" / "physical.json"
    data = json.loads(fault.read_bytes())
    data["outputs"]["leg1"] = data["outputs"]["leg0"]
    fault.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="changed physical"):
        bb.certify(stored, tmp_path, replay=True)
    with (tmp_path / "pins.json").open("ab") as marker:
        marker.write(b" ")
    with pytest.raises(ValueError, match="changed bridge pins"):
        bb.load(tmp_path)
    with pytest.raises(ValueError, match="refusing to overwrite"):
        bb.certify(board, tmp_path)


def test_corridor_has_independent_shortest_tracks_and_identical_two_apertures():
    base = bb.build(32)
    _, local = bb.extract(base)
    assert local["sample_rt"] == local["capture_rt"] == 28
    assert local["binary_subtractors"] == 64
    assert bb.sample_locks(base) + bb.commit_locks(base) == base.late
    for length in (0, 16, 32, 48, 64, 96, 128):
        b = bb.build(32, length)
        _, d = bb.extract(b)
        assert b.late == base.late and b.outputs == base.outputs
        assert b.inputs[-2:] == base.inputs[-2:]
        assert d["tracks"] == len(d["corridor_endpoints"]) == 64
        assert d["corridor_blocks"] == len(b.blocks) - len(base.blocks) == 96 * length
        assert d["corridor_rt"] == length // 2
        assert d["delay_rt"] - local["delay_rt"] == length // 2
        assert d["setup_rt"] - local["setup_rt"] == length // 2
        assert (d["sample_rt"], d["capture_rt"]) == (28, 28)
        for start, finish in d["corridor_endpoints"]:
            assert start[:2] == finish[:2] and finish[2] - start[2] == length


@pytest.mark.parametrize("subtract", (True, False))
def test_two_open_banks_and_inactive_old_states(subtract):
    board = bb._Grid(8, 8, subtract, 16).build()
    image, (probes, observe) = bb.imager(board), bb.probes(board)
    assert probes == board.late and len(probes) == len(set(probes)) == 33

    def word(v):
        return f"{v:08b}"[::-1]

    for sel, sample, commit in product((0, 1), repeat=3):
        drive = word(0xA3) + word(0x3C) + f"{sel}{sample}{commit}"
        x, t = (0xA3, 0x3C if sel else 0xA3) if sample else (0x16, 0xE9)
        front = word(x) + word(t)
        held = (
            word(t) + word(x & t) + str(int(bool(x & t)))
            if commit
            else word(0xEF) + word(0x91) + "0"
        )
        states, levels = image(drive, held, front)
        assert states.keys() == board.blocks.keys()
        assert len(levels) == (16 if subtract else 0)
        assert set(levels.values()) <= {0, 15}
        for p, v in levels.items():
            assert anvil._parse(states[p])[1]["powered"] == str(bool(v)).lower()
        actual = []
        for i, p in enumerate(probes):
            kind, props = anvil._parse(states[p])
            assert kind == "repeater"
            assert props["locked"] == str(not (sample if i < 16 else commit)).lower()
            actual.append("f" if props["powered"] == "true" else "0")
        assert "".join(actual) == observe(drive, held, front) == (front + held).replace("1", "f")
    with pytest.raises(ValueError, match="first-register"):
        observe(drive, held, "0" * 16)
    with pytest.raises(ValueError, match="open output"):
        image(drive, "1" * 17, front)


def test_both_latch_stages_and_lamps_are_checked_at_every_game_tick(small):
    rows = workload.observed(8)
    result = bb.estimate(small, rows, warmup=0, sentinel=0)
    assert result["cycles"] * workload.GROUP == len(rows)
    assert result["cycles"] >= 32 + 16 + 512
    assert result["lamp_edges"] == result["commit_edges"] > 0 and result["sample_edges"] > 0
    assert not result["extra_lock_edges"] and not result["extra_output_edges"]
    assert len(result["mean_phase_ticks"]) == 5
    stages = workload.cold(8)
    checked = bb.estimate(small, sum(stages, []), warmup=0, sentinel=0)
    assert checked["cycles"] * workload.GROUP == sum(map(len, stages))


def test_native_layout_failures_cannot_hide_behind_nominal_pins(small):
    with pytest.raises(ValueError, match="even block"):
        bb.build(8, 15)
    b = bb.build(8, 16)
    b.span = 0
    with pytest.raises(ValueError, match="disagrees"):
        bb.extract(b)
    b.span = 16
    x, y, z = b.late[0]
    b.blocks[x, y, z - 3] = b.blocks[x, y, z - 3].replace("delay=1", "delay=2")
    with pytest.raises(ValueError, match="straight binary"):
        bb.extract(b)
    b = deepcopy(small)
    b.inputs[-2], b.inputs[-1] = b.inputs[-1], b.inputs[-2]
    with pytest.raises(ValueError, match="strobe"):
        bb.extract(b)
    b = deepcopy(small)
    b.late[0], b.late[8] = b.late[8], b.late[0]
    with pytest.raises(ValueError, match="inventory"):
        bb.extract(b)
    b = deepcopy(small)
    t = bb._trace(b)
    gate = t.network.locks[t.front[0]]
    b.blocks[gate] = b.blocks[gate].replace("delay=1", "delay=2")
    with pytest.raises(ValueError, match="unbalanced"):
        bb.extract(b)
    b = deepcopy(small)
    b.blocks[9, 90, 35] = "cyan_concrete"
    with pytest.raises(ValueError, match="backing"):
        bb.extract(b)


def test_receiver_transports_the_two_raw_words_and_one_real_select(tmp_path):
    plain = bb.build(32)
    assert plain == bb.build(32, 0, mux="receiver")
    for distance in (64, 96, 128):
        source = bb.build(32, distance)
        board = bb.build(32, distance, mux="receiver")
        assert board.inputs == source.inputs
        assert board.late == plain.late and board.outputs == plain.outputs
        _, report = bb.extract(board)
        assert report["mux"] == "receiver"
        assert report["tracks"] == report["data_tracks"] + report["control_tracks"] == 65
        assert (
            report["corridor_blocks"]
            == len(board.blocks) - len(plain.blocks)
            == 195 * distance // 2
        )
        assert len(board.blocks) - len(source.blocks) == 3 * distance // 2
        assert report["sample_rt"] == report["capture_rt"] == 28
        assert report["delay_rt"] == 51 + distance // 2
        a, b = report["corridor_endpoints"][-1]
        assert a[:2] == b[:2] and b[2] - a[2] == distance
    small = bb.build(8, 16, mux="receiver")
    signed = bb.certify(small, tmp_path)
    assert signed["checked_bits"] == 165 and signed["control_tracks"] == 1
    assert bb.certify(bb.load(tmp_path), tmp_path, replay=True) == signed
    a, _ = signed["corridor_endpoints"][-1]
    p = a[0], a[1], a[2] + 1
    small.blocks[p] = small.blocks[p].replace("delay=1", "delay=2")
    with pytest.raises(ValueError, match="straight binary"):
        bb.extract(small)


def test_receiver_eliminates_internal_wire_pulses_without_changing_latch_timing():
    rows = workload.apply(8, [(0, 0, 0), (255, 0, 1), (0, 255, 0), (255, 0, 1), (0, 0, 0)])
    results = [
        bb.estimate(bb.build(8, 16, mux=side), rows, warmup=0, sentinel=0, activity_audit=True)
        for side in ("sender", "receiver")
    ]
    sender, receiver = results
    assert sender["strobe_activity"] == receiver["strobe_activity"]
    assert sender["extra_corridor_transitions"] > 0
    assert receiver["extra_corridor_transitions"] == 0
    assert receiver["required_edges_per_stage"] == receiver["observed_edges_per_stage"]
    assert receiver["corridor_labels"] == ["A", "I", "sel"]
    assert receiver["corridor_transitions"] == sum(receiver["required_edges_per_stage"]) * 8
    assert receiver["strobe_activity"]["sample"]["source_edges"] == 10
    assert receiver["strobe_activity"]["commit"]["sinks"] == 17
    assert not receiver["extra_lock_edges"] and not receiver["extra_output_edges"]
