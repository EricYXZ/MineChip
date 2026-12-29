"""Freeze raw evidence and keep short and sustained wall-clock results distinct."""

import csv
import json
from pathlib import Path

import pytest

from tools.check_wallclock_trials import ROOT, TRIALS, verify
from tools.verify_expansion import BOARDS


def test_reloaded_expansion_manifest_has_independent_proofs_and_exact_counts():
    path = ROOT / "benchmarks/improvements/expansion.csv"
    with path.open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == len({r["case"] for r in rows}) == 26
    assert tuple(r["case"] for r in rows) == BOARDS
    assert all(r["status"] == "CLOSED" and int(r["reloads"]) == 2 for r in rows)
    assert sum(int(r["reloads"]) * int(r["sample_count"]) for r in rows) == 8168
    for record in rows:
        for k in ("rtl_sha256", "physical_graph_sha256", "placement_sha256", "test_plan_sha256"):
            assert len(bytes.fromhex(record[k])) == 32
    paired = json.loads((path.parent / "wallclock-trials.json").read_bytes())
    cases = {r["case"]: r for r in rows}
    for pair in paired["pairs"]:
        for key, r in pair["boards"].items():
            assert r["graph_sha256"] == cases[key]["physical_graph_sha256"]
            assert r["rtl_sha256"] == cases[key]["rtl_sha256"]
            assert r["vectors"] == int(cases[key]["sample_count"])


def test_sustained_evidence_replays_without_hiding_the_short_run_reversal():
    result = verify()
    assert result["short_order"] == [True, False]
    assert result["long_order"] is True
    assert result["pads_hz"] == pytest.approx(41.737685, abs=1e-5)
    assert result["rail_hz"] == pytest.approx(51.265261, abs=1e-5)


def test_changed_sprint_evidence_cannot_be_used_for_a_frequency(tmp_path):
    from shutil import copyfile

    copyfile(TRIALS / "trials.zip", tmp_path / "trials.zip")
    rows = json.loads((TRIALS / "sustained.json").read_bytes())
    rows[0]["elapsed_ns"] += 1
    (tmp_path / "sustained.json").write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="timestamp mismatch"):
        verify(Path(tmp_path))
