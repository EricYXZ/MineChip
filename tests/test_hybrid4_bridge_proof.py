"""Dual-aperture extraction, unrestricted prior state, transport and hidden defects."""

from copy import deepcopy
from itertools import product
import json

import pytest

from tools.hybrid4 import bridge, bridge_proof as proof, bridge_verify_faults as faults
from tools.hybrid4 import proof_strobe, bridge_workload
from tools.hybrid4.bridge_extract import Extracted
from tools.hybrid4.workload import bits


@pytest.mark.parametrize("width,variant,span", [(8, 1, 0), (8, 2, 0), (32, 2, 64)])
def test_independent_boundaries_and_all_transparency_combinations(width, variant, span):
    board = bridge.build(width, variant=variant, span=span)
    e = Extracted(board)
    assert len(e.front) == 2 * width and len(e.back) == 2 * width + 1
    assert e.span == span and e.data_tracks == width // 2
    assert e.corridor_blocks == 3 * width * span // 4
    assert set(e.walls) == set(board.inputs[-3:])
    assert set(proof.integer_check(e)["combinations_per_lane"]) == {2048}
    taps, observe = proof.probes(board)
    assert taps == (*e.front, *e.back)
    mask = (1 << width) - 1
    a, imm = mask // 15 * 6, mask // 15 * 9
    for sel, sample, commit in product((0, 1), repeat=3):
        drive = bits(a, width) + bits(imm, width) + f"{sel}{sample}{commit}"
        x, t = (a, imm if sel else a) if sample else (mask, 3)
        # The old branch may be independent of the old Y. No such relation
        # is required of the initial state of an arbitrary inductive step.
        held = (
            bits(t, width) + bits(x & t, width) + str(int(bool(x & t)))
            if commit
            else "0" * (2 * width) + "1"
        )
        front = bits(x, width) + bits(t, width)
        states, levels = e.image(drive, held, front)
        assert states.keys() == board.blocks.keys() and levels.keys() == set(e.comparators)
        actual = e.levels(drive, held, front)
        assert "".join(format(actual[p], "x") for p in taps) == observe(drive, held, front)
        for bank, opened in ((e.front, sample), (e.back, commit)):
            assert all(("locked=false" if opened else "locked=true") in states[p] for p in bank)
        if sample:
            wrong = ("0" if front[0] == "1" else "1") + front[1:]
            with pytest.raises(ValueError, match="register"):
                e.levels(drive, held, wrong)


def test_transfer_distance_is_not_an_emitter_claim():
    b = bridge.build(8, variant=2, span=16)
    e = Extracted(b)
    assert all(x["blocks"] == 20 and x["diodes"] == 10 for x in e.channels)
    short = deepcopy(b)
    short.span -= 2
    with pytest.raises(ValueError, match="claimed span"):
        Extracted(short)
    damaged = deepcopy(b)
    start = e.channels[0]["start"]
    q = next(p for p in e.fanout[start] if p[0] > start[0])
    damaged.blocks[q] = "repeater[delay=1,facing=west]"
    with pytest.raises(ValueError, match="corridor"):
        Extracted(damaged)
    contaminated = deepcopy(b)
    x, y, z = b.inputs[0]
    contaminated.blocks[x, y - 2, z] = "redstone_torch"
    with pytest.raises(ValueError, match="component|shorted"):
        Extracted(contaminated)


def test_undeclared_edges_and_crossed_controls_are_rejected():
    board = bridge.build(8, variant=2)
    fake = deepcopy(board)
    fake.inputs[-1], fake.inputs[-2] = fake.inputs[-2], fake.inputs[-1]
    with pytest.raises(ValueError, match="aperture"):
        Extracted(fake)
    mislabeled = deepcopy(board)
    mislabeled.probes["front", "t", 1] = mislabeled.probes["front", "t", 0]
    with pytest.raises(ValueError, match="declaration"):
        Extracted(mislabeled)
    with pytest.raises(ValueError, match="skew"):
        Extracted(faults.skewed_aperture(board))


def test_terminal_proof_replay_from_geometry_and_masked_calibration_fault(tmp_path):
    b = bridge.build(8, variant=2, span=16)
    path = tmp_path / "proof"
    r = proof.certify(b, path)
    assert r["checked_bits"] == 556 and r["state_bits"] == 33
    assert r["sample_locks"] == 16 and r["commit_locks"] == 17
    assert r["tracks"] == 4 and r["corridor_rt"] == 8
    recovered = proof.load(path)
    assert proof.certify(recovered, path, replay=True) == r
    tri = proof_strobe.certify(recovered, tmp_path / "strobe")
    assert [x["pin"] for x in tri["columns"]] == [16, 17, 18]
    assert proof_strobe.certify(recovered, tmp_path / "strobe", replay=True) == tri
    witness = faults.study(recovered, tmp_path / "faults")
    assert witness == faults.study(b, tmp_path / "faults", replay=True)
    assert [(v["case"], v["stage"]) for v in witness["cases"]] == [
        ("payload", "RedProof"),
        ("immediate", "RedProof"),
        ("threshold", "RedProof"),
        ("aperture", "LVS"),
        ("commit", "LVS"),
        ("branch", "RedProof"),
    ]
    assert witness["cases"][-1]["proofs"][0]["status"] == "COUNTEREXAMPLE"
    calibrated = witness["cases"][2]["proofs"]
    assert [(row["checked_bits"], row["status"]) for row in calibrated] == [
        (552, "PROVED"),
        (556, "COUNTEREXAMPLE"),
    ]
    wrong = path / "channels.json"
    routes = json.loads(wrong.read_bytes())
    routes[0]["start"] = routes[1]["start"]
    wrong.write_text(json.dumps(routes), encoding="utf8")
    with pytest.raises(ValueError, match="altered"):
        proof.load(path)


def test_open_controls_do_not_conflict_with_registered_five_phase_vectors():
    board = bridge.build(8, variant=2, span=16)
    taps, expect = proof.probes(board)
    e = Extracted(board)
    for stage in bridge_workload.cold(8):
        for frame in (stage[0], *stage[8:13], stage[-1]):
            args = (frame.drive, frame.held, frame.front)
            values = e.levels(*args)
            assert expect(*args) == "".join(format(values[p], "x") for p in taps)
