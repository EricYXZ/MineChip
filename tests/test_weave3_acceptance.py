"""Recompute the whole performance gate, including rejected ABBA sets."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from tools import measure_wallclock as trial
from tools import quiet_host, weave3_cold, weave3_replay
from tools.quiet_host import clean_record
from tools.weave3_acceptance import (
    check_campaign, check_reference, check_sections, cold_recipe, limits,
)


def _host(i):
    return dict(valid=True, interval_s=3, take=f"take_{i}",
                start_utc=f"2026-12-01T12:0{i}:00+00:00",
                end_utc=f"2026-12-01T12:0{i}:08+00:00",
                preflight=[.12, .4, 3700], samples=[[.3, .6, 3120, {}], [.2, .7, 2900, {}]])


def _set(path, *, dirty=False, slow=1100):
    path.mkdir(parents=True)
    rows = []
    for i, label in enumerate("ABBA"):
        record = _host(i)
        record["take"] = f"{path.name}-{i}"
        if dirty and i == 2:
            record["samples"][1][3] = {"pytest": 1}
        log = path / f"host-{i}-{label}.json"
        log.write_text(json.dumps(record))
        rows.append(dict(take=record["take"], board=label, order=i, ticks=1000,
                         elapsed_ns=(1000, 751, 750, slow)[i], period_gt=100,
                         host_sha256=hashlib.sha256(log.read_bytes()).hexdigest()))
        (path / f"clock-{i}-{label}.json").write_text("{}")
    (path / "measurements.json").write_text(json.dumps(rows))
    return rows


def test_preflight_is_recomputed_including_contiguous_load_and_missing_intervals():
    assert clean_record(_host(0))
    for key, bad in (
        ("interval_s", 20), ("valid", 1), ("samples", []),
        ("start_utc", "2026-12-01T11:50:00+00:00"), ("end_utc", "yesterday"),
        ("preflight", [.8, 1, 4096]), ("preflight", [.2, .4, 1500]),
        ("samples", [[.8, 1, 4500, {}], [.2, 4.1, 4300, {}]]),
        ("samples", [[.2, .3, 3900, {"java": 1}], [.2, .3, 3910, {}]]),
        ("samples", [[.2, float("nan"), 4000, {}]]),
    ):
        assert not clean_record({**_host(0), key: bad})


def test_monitored_job_preserves_argv_and_never_overwrites_a_log(monkeypatch, tmp_path):
    class Monitor:
        def __enter__(self):
            self.record = _host(0)

        def __exit__(self, *exc):
            pass

    logs = []
    monkeypatch.setattr(quiet_host, "QuietHost", Monitor)
    monkeypatch.setattr(subprocess, "run", lambda cmd: logs.append(cmd) or SimpleNamespace(returncode=0))
    path = tmp_path / "release.host.json"
    args = [str(path), "release", "project path", "--no-install", "--runs", "2"]
    quiet_host.main(args)
    record = json.loads(path.read_bytes())
    assert clean_record(record)
    assert logs[0][4] == "-m"
    assert record["command"] == logs[0][5:] == ["minechip", *args[1:]]
    with pytest.raises(FileExistsError):
        quiet_host.main(args)
    assert len(logs) == 1


def test_jitter_uses_exact_full_rates_and_the_inclusive_boundary(tmp_path):
    folder = tmp_path / "takes"
    rows = _set(folder)
    result = trial.stability(rows, folder)
    assert result["valid"] and result["jitter"]["A"] == .1
    changed = deepcopy(rows)
    changed[3]["elapsed_ns"] += 1
    assert not trial.stability(changed, folder)["valid"]
    changed[3]["ticks"] += 1
    assert trial.stability(changed, folder)["valid"]
    changed[3]["take"] = changed[0]["take"]
    with pytest.raises(ValueError, match="independent"):
        trial.stability(changed, folder)
    (folder / "host-0-A.json").write_text("{}")
    with pytest.raises(ValueError, match="record changed"):
        trial.stability(rows, folder)


def test_dirty_and_slow_sets_are_preserved_before_publishing_first_clean_set(
        monkeypatch, tmp_path):
    out = tmp_path / "run"
    monkeypatch.setattr(trial, "setup", lambda *_: (None, {"expected": [0]}))

    def attempt(args, boards, folder):
        n = int(folder.name)
        rows = _set(folder, dirty=n == 1, slow=1111 if n == 2 else 1099)
        return trial.stability(rows, folder)

    monkeypatch.setattr(trial, "_attempt", attempt)
    trial.main(["a", "b", "--out", str(out)])
    assert check_campaign(out)["attempts"] == 3
    assert json.loads((out / "attempts.json").read_bytes())[0]["quiet"] is False
    shutil.copyfile(out / "attempts/2/measurements.json", out / "measurements.json")
    with pytest.raises(ValueError, match="selected ABBA"):
        check_campaign(out)
    shutil.copyfile(out / "attempts/1/measurements.json", out / "attempts/2/measurements.json")
    with pytest.raises(ValueError, match="reused"):
        check_campaign(out)


def test_activity_is_bound_to_every_interval_of_the_timed_trace(tmp_path):
    clock = tmp_path / "wallclock.csv"
    summary = tmp_path / "activity.csv"
    counters = "changes,neighbor_calls,rail_changes,dust_changes,dust_neighbor_calls"
    raw = (f"gt,segment,mode,chunks,{counters}\n"
           "41,0,oscillator,5,2,31,0,0,0\n42,0,oscillator,5,5,60,1,0,0\n"
           "83,1,oscillator,5,1,20,0,0,0\n84,1,oscillator,5,0,0,0,0,0\n")
    activity = (f"vector,until_last_change_gt,max_changes_per_gt,{counters}\n"
                "0,1,5,7,91,1,0,0\n1,0,1,1,20,0,0,0\n")
    clock.write_bytes(raw.encode())
    summary.write_bytes(activity.encode())
    run = dict(chunks=5, ticks=2, sha256=hashlib.sha256(clock.read_bytes()).hexdigest())
    values = trial.check_activity(tmp_path, run)
    assert values["neighbor_calls"] == 111 and values["changes"] == 8 and values["peak"] == 5
    for before, after in (("91,", "90,"), ("91,", "-91,"), ("0,1,5,", "1,1,5,"),
                          ("0,1,5,", "0,1,4,"), ("0,1,5,", "0,0,5,")):
        summary.write_bytes(activity.replace(before, after).encode())
        with pytest.raises(ValueError, match="per-GT counters"):
            trial.check_activity(tmp_path, run)
    summary.write_bytes(activity.encode())
    forged = raw.replace("2,31,", "2,-1,").replace("5,60,", "5,92,")
    clock.write_bytes(forged.encode())
    with pytest.raises(ValueError, match="changed per-GT trace"):
        trial.check_activity(tmp_path, run)
    with pytest.raises(ValueError, match="negative per-GT"):
        trial.check_activity(tmp_path, dict(run, sha256=hashlib.sha256(clock.read_bytes()).hexdigest()))


def test_older_stacked_die_is_the_only_denominator():
    pair = json.loads((weave3_replay.DEFAULT / "comparison.json").read_bytes())["boards"]
    check_reference(pair)
    for key in ("route_sha256", "layout_sha256", "snapshot_sha256", "physical_graph_sha256"):
        wrong = deepcopy(pair)
        wrong["A"][key] = wrong["B"][key]
        with pytest.raises(ValueError, match="published stacked die"):
            check_reference(wrong)
    pair["B"]["reference"]["image"] = "ff" * 32
    with pytest.raises(ValueError, match="different HDL"):
        check_reference(pair)


def test_sustained_device_must_be_the_measured_default_cold_compile(tmp_path, monkeypatch):
    recipe = dict(parameters={}, defines=[], physical=dict(grid=None, floorplan=None))
    for key, value in [("floorplan", "route.json"), ("grid", [10, 11, 5])]:
        changed = deepcopy(recipe)
        changed["physical"][key] = value
        (tmp_path / "recipe.json").write_text(json.dumps(changed))
        with pytest.raises(ValueError, match="cold compile"):
            cold_recipe(tmp_path)
    (tmp_path / "recipe.json").write_text(json.dumps(recipe))
    cold_recipe(tmp_path)
    family, sources = "clocked", ("examples/clocked/traffic_lights.sv",)
    monkeypatch.setattr(weave3_cold, "cases", lambda: ((family, sources),))
    row = dict(family=family, top="traffic_lights", inputs=list(sources), status="LAYOUT_PROVED",
               blocks=3312, size=[10, 40, 10], volume=4000, checked_bits=17,
               layout_sha256="12" * 32, physical_graph_sha256="34" * 32)
    weave3_cold.check_manifest([row], row.copy())
    with pytest.raises(ValueError, match="timed board"):
        weave3_cold.check_manifest([row], {**row, "layout_sha256": "00" * 32})
    with pytest.raises(ValueError, match="substituted"):
        weave3_cold.check_manifest([{**row, "inputs": ["--grid", "4x4x2"]}], row)


def test_check_all_physical_limits_and_relative_reduction():
    candidate = dict(chunks=240, blocks=550_000, volume=12_000_000, size=[191, 280, 207], balance=.85,
                     dust=0, protrusion=0, skew_gt=0, period_gt=950,
                     sustained=dict(hz=4.5, neighbor_calls_per_cycle=546_000))
    baseline = dict(sustained=dict(neighbor_calls_per_cycle=840_000))
    assert all(limits(candidate, baseline).values())
    assert limits({**candidate, "size": [190, 340, 180]})["height"]
    assert not limits({**candidate, "size": [190, 279, 180]})["height"]
    assert not limits({**candidate, "size": [209, 280, 180]})["footprint"]
    assert not limits({**candidate, "size": [180, 280, 209]})["footprint"]
    for key, value in (("chunks", 241), ("blocks", 550_001), ("volume", 12_000_001),
                       ("skew_gt", 1), ("dust", 1), ("protrusion", .00001), ("balance", .849),
                       ("period_gt", 951)):
        assert not limits({**candidate, key: value}, baseline)[key]
    candidate["sustained"].update(hz=4.499, neighbor_calls_per_cycle=546_001)
    result = limits(candidate, baseline)
    assert not result["neighbor_reduction"] and result["neighbor_calls"] and not result["hz"]
    candidate["sustained"]["neighbor_calls_per_cycle"] = 550_001
    assert not limits(candidate, baseline)["neighbor_calls"]


def test_balance_includes_empty_bands_and_the_partial_top():
    common = dict(size=[10, 33, 10], blocks=100, volume=3300)
    layers = [
        dict(low=-11, high=4, occupied=60, area=81, cover=.6),
        dict(low=5, high=20, occupied=0, area=0, cover=0.0),
        dict(low=21, high=21, occupied=40, area=40, cover=.4),
    ]
    shape = dict(**common, protruding_blocks=0, protrusion_ratio=0, layers=layers,
                 section_balance=.66666667)
    seal = dict(**common, die_shape=shape, die=dict(low=[0, -11, 0], high=[9, 21, 9]))
    check_sections(seal)
    shape["section_balance"] = .9
    with pytest.raises(ValueError, match="balance"):
        check_sections(seal)
    shape["section_balance"] = .66666667
    layers[-1]["high"] += 15
    with pytest.raises(ValueError, match="projection"):
        check_sections(seal)
    layers.pop()
    with pytest.raises(ValueError):
        check_sections(seal)


def test_portable_receipts_bind_the_cold_builds_and_repeat(tmp_path):
    root = weave3_replay.DEFAULT
    reference = json.loads((root / "comparison.json").read_bytes())
    projects = tmp_path / "cold"
    shutil.copytree(root / "cold", projects)
    candidate = reference["boards"]["B"]
    rows = weave3_cold.check(projects, candidate, portable=True)
    assert rows == reference["common"]["cold"]
    assert all(row["release"]["status"] == "CLOSED" for row in rows)
    campaign = root / "campaign"
    logs = json.loads((campaign / "publication.json").read_bytes())
    repeat = json.loads((projects / "repeat.json").read_bytes())
    weave3_replay.check_hosts(logs, rows, campaign, repeat)
    with pytest.raises(ValueError, match="missing monitored"):
        weave3_replay.check_hosts(logs[:-1], rows, campaign, repeat)
    collision = deepcopy(logs)
    for key in ("start_utc", "end_utc", "samples"):
        collision[0][key] = collision[1][key]
    with pytest.raises(ValueError, match="overlapped"):
        weave3_replay.check_hosts(collision, rows, campaign, repeat)
    with pytest.raises(ValueError, match="overlapped"):
        weave3_replay.check_hosts(logs, rows, campaign, dict(host=logs[0]))
    weave3_cold.check_repeat(projects, repeat)
    broken = deepcopy(repeat)
    broken["runs"][-1]["artifacts"]["route.json"] = "00" * 32
    with pytest.raises(ValueError, match="non-reproducible"):
        weave3_cold.check_repeat(projects, broken)
    broken = deepcopy(repeat)
    broken["host"]["samples"][-1][3] = {"java": 1}
    with pytest.raises(ValueError, match="idle host"):
        weave3_cold.check_repeat(projects, broken)
    path = projects / rows[0]["top"] / "recipe.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="changed cold signoff"):
        weave3_cold.check(projects, candidate, portable=True)


def test_published_summary_matches_timings_and_targets():
    data = json.loads((weave3_replay.DEFAULT / "comparison.json").read_bytes())
    a, b = (data["boards"][key] for key in "AB")
    assert limits(b, a) == data["numeric_targets"]
    assert all(data["numeric_targets"].values()) and not data["failed_targets"]
    rows = json.loads((weave3_replay.DEFAULT / "campaign/measurements.json").read_bytes())
    for take, original in zip(weave3_replay._runs(data), rows, strict=True):
        assert all(take[k] == value for k, value in original.items())
        assert len(bytes.fromhex(data["telemetry"][f"take-{take['order']}.zip"])) == 32


@pytest.mark.skipif(not any(weave3_replay.DEFAULT.glob("take-*.zip")),
                    reason="optional raw telemetry, see benchmarks/wallclock/README.md")
def test_commit_replays_the_whole_run_without_local_saves():
    data = weave3_replay.replay(weave3_replay.DEFAULT)
    assert data["failed_targets"] == []
    assert all(data["numeric_targets"].values())
    assert data["common"]["campaign"]["valid"]
    assert sum(b["sustained"]["edges"] for b in data["boards"].values()) == 960
