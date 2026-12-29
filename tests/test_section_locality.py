"""Fixed-geometry gaming experiment: exercise phase arithmetic and the evidence chain."""

from collections import Counter
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from rededa.pnr.section_locality import phases, profile
from tools import section_trial


def test_negative_sections_and_remainders_respect_world_height():
    # Signs matter. (-1,*,0) and (+1,*,0) belong to different chunks.
    weight = Counter({(-1, -1, 0): 6, (-1, 0, 0): 4, (1, 0, 0): 8})
    ranked = phases(weight, low_y=-64, high_y=318)
    assert [r["dy"] for r in ranked] == [1, 0]
    assert ranked[0]["sections"] == 2 and ranked[1]["sections"] == 3
    assert ranked[0]["effective_sections"] == pytest.approx(18 * 18 / (10 * 10 + 8 * 8))
    assert phases(weight, low_y=-64, high_y=319) == [ranked[1]]
    assert all(row["signals"] == 18 for row in ranked)
    downward = phases(weight, low_y=-30, high_y=319)
    assert {r["dy"] for r in downward} == set(range(-15, 1))
    assert (
        downward[0]["dy"] == -1
        and downward[0]["effective_sections"] == ranked[0]["effective_sections"]
    )


def test_equal_concentration_picks_the_lowest_legal_phase():
    counts = {(3, 14, 9): 3, (18, 1, 9): 10}
    assert [r["dy"] for r in phases(counts, low_y=0, high_y=50)] == list(range(16))
    with pytest.raises(ValueError, match="vertical extent"):
        phases(counts, low_y=2, high_y=50)
    with pytest.raises(ValueError, match="positive"):
        phases({(0, 0, 0): False}, low_y=0, high_y=50)
    with pytest.raises(ValueError, match="clocked"):
        profile({"format": "weave/2"})


def test_independent_240_edge_replay_and_per_tick_limits():
    root = section_trial.DEFAULT
    evidence = section_trial.replay(root / "evidence.zip")
    assert evidence == json.loads((root / "trial.json").read_bytes())
    a, b = evidence["A"], evidence["B"]
    assert a["status"] == b["status"] == "CLOSED"
    assert a["blocks"] == b["blocks"] == 1324 and a["chunks"] == b["chunks"] == 9
    assert b["y"] - a["y"] == evidence["phases"][0]["dy"] == 11
    assert a["period_gt"] == b["period_gt"] == 160
    assert len(evidence["phases"]) == 16 and len(evidence["pair_ratios"]) == 4
    assert evidence["consistent_gain"] == all(v > 1 for v in evidence["pair_ratios"])
    assert all(r["observed_sections"] == (8 if r["board"] == "A" else 7) for r in evidence["runs"])
    assert sum(row["lock_pairs"] for row in evidence["runs"]) == 15360
    assert [row["board"] for row in evidence["runs"]] == list("ABBABAAB")
    assert all(
        r["peak_per_gt"] == 133 and not r["dust_changes"] and not r["skew_gt"]
        for r in evidence["runs"]
    )


def test_tampered_rigid_shift_cannot_reuse_original_receipt(tmp_path):
    with ZipFile(section_trial.DEFAULT / "evidence.zip") as archive:
        for file in section_trial.PROJECT:
            (tmp_path / file).write_bytes(archive.read("A/" + file))
    layout = json.loads((tmp_path / "layout.json").read_bytes())
    # Move one contact into an empty neighbouring voxel without changing
    # the count or creating a collision. The signed layout must still fail.
    occupied = {tuple(row[:3]) for row in layout["blocks"]}
    target = next(
        row
        for row in layout["blocks"]
        if row[1] < layout["high"][1] and (row[0], row[1] + 1, row[2]) not in occupied
    )
    target[1] += 1
    (tmp_path / "layout.json").write_text(json.dumps(layout))
    with pytest.raises(ValueError, match="changed circuit artifact"):
        section_trial._board(Path(tmp_path))
