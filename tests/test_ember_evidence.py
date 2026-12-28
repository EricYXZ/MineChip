"""The public receipts can be checked without any installed game or browser."""

import csv
import hashlib
import json
from pathlib import Path
import shutil

import pytest

from examples.falling import measure, well8
from minechip.play import validate_loop

EVIDENCE = Path(__file__).resolve().parents[1] / "examples/falling/evidence"


def load(relative):
    return json.loads((EVIDENCE / relative).read_bytes())


def test_clean_room_build_matches_the_measured_board():
    build = load("native-audit.json")
    signoff = load("verification8.json")
    meter = load("measure8.json")
    assert build["pdk"] == {"status": "PASS", "cells": 27, "memory": 15}
    assert build["status"] == "PASS" and build["studio_frontend"] == "native"
    assert build["match"] == {
        "status": "PASS",
        "files": 9,
        "archive_sha256": signoff["archive"]["sha256"],
    }
    assert set(build["subprocesses"]) == {"compiler", "channel", "compact"}
    assert len(build["designs"]) == 8
    for design in build["designs"].values():
        assert design["status"] == "LAYOUT_PROVED"
        assert design["engine"] == "redproof-native"
    for name, key in [("well8-base", "baseline"), ("well8", "optimized")]:
        design = build["designs"][name]
        for field in ("rtl_sha256", "period_gt", "blocks", "top"):
            assert design[field] == meter[key][field]
        assert design["bits"] == signoff["rtl"]["checked_bits"]
    assert build["designs"]["well8"]["physical_sha256"] == signoff["physical_graph_sha256"]
    assert build["boot"]["edges"] == signoff["clock"]["edges"]
    assert build["programmed"]["edges"] == 5 + load("programmed/play-status.json")["samples"]


def test_meter_evidence_is_bound_to_identical_workloads():
    summary = load("measure8.json")
    base, opt = summary["baseline"], summary["optimized"]
    for k in ("rtl_sha256", "edges", "top", "panel", "meter_sha256"):
        assert base[k] == opt[k]
    for variant in ("baseline", "optimized"):
        item = summary[variant]
        file = EVIDENCE / (variant + "-activity.csv")
        assert measure.digest(file) == item["clock_activity_sha256"]
        rows = measure.load_csv(file)
        assert len(rows) == 2
        assert measure.measured(rows) == item["automatic"]
        assert item["automatic"]["bulb_changes"] == 2 * item["automatic"]["comparator_changes"]
        assert item["automatic"]["dust_changes"] == 0
        assert item["static_skew_gt"] == item["max_lock_spread_gt"] == 0
    assert opt["period_gt"] < base["period_gt"]
    for key in ("changes", "neighbor_calls", "max_changes_per_gt"):
        assert opt["automatic"][key] < base["automatic"][key]
    assert opt["volume"] > base["volume"]
    with pytest.raises(ValueError):
        measure.measured(rows[::-1])


def test_all_source_and_movie_endpoints():
    receipt = load("verification8.json")
    assert receipt["formal"] == "PROVED" and receipt["closure"] == "CLOSED"
    assert receipt["rtl"]["roots"] == 18 and receipt["rtl"]["checked_bits"] == 484
    files = well8.sources()
    h = hashlib.sha256()
    for file in files:
        data = file.read_bytes()
        h.update(len(data).to_bytes(8, "big"))
        h.update(data)
    assert h.hexdigest() == receipt["rtl"]["rtl_sha256"]
    shots = load("ember8.film.json")
    proof = shots["verified_lamp_pixels"]
    assert proof["frames"] == 32 and proof["samples"] == 4096
    assert proof["max_dark"] < 105 < proof["min_lit"]
    assert shots["world_sha256"] == receipt["archive"]["sha256"]
    assert shots["world_sha256"] == load("measure8.json")["optimized"]["archive_sha256"]
    images = EVIDENCE.parents[2] / "docs/images"
    originals = {photo["name"]: photo["sha256"] for photo in shots["photos"]}
    for dest, src in [("ember8", "edge-00525"), ("ember8-console", "live-console")]:
        assert measure.digest(images / (dest + ".png")) == originals[src + ".png"]
    frames = measure.load_csv(EVIDENCE / "frames8.csv")
    assert len(frames) == 32
    assert [f["edge"] for f in shots["photos"] if f["name"].startswith("edge-")] == [
        int(r["edge_1based"]) for r in frames
    ]
    for packet, ref in zip(frames, well8.reference()["writes"], strict=True):
        assert int(packet["edge_1based"]) == ref["edge"] + 1
        assert int(packet["led_128bit"], 16) == ref["led"]
        assert int(packet["write_data"], 16) == ref["data"]
        assert int(packet["mmio_address"], 16) == ref["address"]
        assert (
            int(packet["sample_gt"]) - int(packet["rise_gt"]) == receipt["clock"]["sample_delay_gt"]
        )


def test_htree_activity_is_an_independent_measurement():
    first = load("measure8.json")
    second = load("measure8-quiet.json")
    assert first["baseline"] == second["baseline"]
    prev, now = first["optimized"], second["optimized"]
    for key in (
        "edges",
        "period_gt",
        "rtl_sha256",
        "meter_sha256",
        "panel",
        "chunks",
        "size",
        "static_skew_gt",
        "max_lock_spread_gt",
        "return_counts",
        "active_walls",
    ):
        assert prev[key] == now[key]
    assert prev["archive_sha256"] != now["archive_sha256"]
    csv_file = EVIDENCE / "quiet-activity.csv"
    assert measure.digest(csv_file) == now["clock_activity_sha256"]
    assert measure.measured(measure.load_csv(csv_file)) == now["automatic"]
    assert now["automatic"]["changes"] < prev["automatic"]["changes"]
    assert now["automatic"]["neighbor_calls"] < prev["automatic"]["neighbor_calls"]
    assert now["manual_sample_gt"] == prev["manual_sample_gt"] + 8


def test_programmed_console_checks_every_lamp_and_clock_edge(tmp_path):
    """Exercise the production comparator against the independent software model."""
    signoff = load("verification8.json")
    closure = dict(archive_sha256=signoff["archive"]["sha256"], clock=signoff["clock"])
    (tmp_path / "closure.json").write_text(json.dumps(closure), encoding="ascii")
    model = well8.reference()
    writes = {w["edge"]: w["led"] for w in model["writes"]}
    with (tmp_path / "run-trace.csv").open("w", newline="", encoding="ascii") as file:
        writer = csv.writer(file)
        writer.writerow(["edge", "observed", "status"])
        led = 0
        for i in range(667):
            led = writes.get(i, led)
            writer.writerow([i, f"{led:0128b}"[::-1], "PASS"])
    status = load("programmed/play-status.json")
    dest = tmp_path / "trial"
    shutil.copytree(EVIDENCE / "programmed", dest)
    assert validate_loop(tmp_path, dest, status) == 32
    with pytest.raises(ValueError, match="program inputs"):
        validate_loop(tmp_path, dest, dict(status, program_inputs=[1] * 5))
    csv_file = dest / "player-lamps.csv"
    original = csv_file.read_text(encoding="ascii").splitlines()
    for field, value in ((0, "2"), (1, "-1"), (2, "-1"), (3, "1")):
        lines = original.copy()
        words = lines[500].split(",")
        words[field] = value
        lines[500] = ",".join(words)
        csv_file.write_text("\n".join(lines) + "\n", encoding="ascii")
        with pytest.raises(ValueError, match="edge 500"):
            validate_loop(tmp_path, dest, status)
