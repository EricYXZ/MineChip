"""Portable replay and negative checks for the fully accelerated Java captures."""

from __future__ import annotations

import json
from pathlib import Path
import zipfile

import pytest

from tools import calibrate_wallclock as calibration


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "benchmarks" / "wallclock"
MODEL = ROOT / "src" / "minechip" / "pdk" / "wallclock.json"


def test_checked_capture_replays_every_timestamp_and_counter():
    model = calibration.verify(
        MODEL, evidence=SAMPLES / "samples.json", archive=SAMPLES / "evidence.zip"
    )
    assert model["base_ns_per_gt"] > 0
    assert all(model[k] > 0 for k in calibration.WEIGHTS)
    captures = json.loads((SAMPLES / "samples.json").read_bytes())["runs"]
    assert [r["blocks"] for r in captures] == [84, 624, 2624]
    assert [r["chunks"] for r in captures] == [1, 8, 32]
    assert all(r["elapsed_gt"] == 4895 and r["segments"] == 102 for r in captures)
    assert all(r["totals"]["dust_neighbor_calls"] and r["totals"]["rail_changes"] for r in captures)
    assert captures[0]["r_max_gt_s"] > captures[1]["r_max_gt_s"] > captures[2]["r_max_gt_s"]
    with pytest.raises(ValueError, match="three distinct"):
        calibration.fit(captures[:2])


def test_calibration_rejects_trace_discontinuity_and_inconsistent_counters(tmp_path):
    first = json.loads((SAMPLES / "samples.json").read_bytes())["runs"][0]
    folder = tmp_path / first["take"]
    calibration.fixture(folder, first["chunks"])
    (folder / "place.mcfunction").rename(folder / "inspect.mcfunction")
    with zipfile.ZipFile(SAMPLES / "evidence.zip") as z:
        assert all(Path(name).suffix in {".json", ".csv"} for name in z.namelist())
        for key in first["sha256"].keys() - {"test.txt", "inspect.mcfunction"}:
            assert Path(key).name == key
            (folder / key).write_bytes(z.read(first["take"] + "/" + key))
    path = folder / "wallclock.csv"
    rows = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(rows[:14] + rows[15:]))
    with pytest.raises(ValueError, match="trace gap"):
        calibration.collect(folder)
    parts = rows[10].split(b",")
    parts[7] = b"99"
    rows[10] = b",".join(parts)
    path.write_bytes(b"".join(rows))
    with pytest.raises(ValueError, match="changes differ"):
        calibration.collect(folder)
    path = folder / "status.json"
    path.write_text('{"status":"FAIL"}')
    with pytest.raises(ValueError, match="completed PASS"):
        calibration.collect(folder)


def test_model_and_evidence_are_bound(tmp_path):
    model = json.loads(MODEL.read_bytes())
    model["change_ns"] *= 2
    file = tmp_path / "model.json"
    file.write_text(json.dumps(model))
    with pytest.raises(ValueError, match="differs from fit"):
        calibration.verify(file, evidence=SAMPLES / "samples.json")
    data = tmp_path / "samples.json"
    data.write_bytes((SAMPLES / "samples.json").read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed calibration capture"):
        calibration.verify(MODEL, evidence=data)


@pytest.mark.parametrize("lanes", [1, 8, 32])
def test_reproducible_isolated_calibration_fixture(lanes, tmp_path):
    folder = calibration.fixture(tmp_path / "fixture", lanes)
    row = next(
        r
        for r in json.loads((SAMPLES / "samples.json").read_bytes())["runs"]
        if r["chunks"] == lanes
    )
    assert calibration.digest(folder / "test.txt") == row["sha256"]["test.txt"]
    assert calibration.digest(folder / "place.mcfunction") == row["sha256"]["inspect.mcfunction"]
