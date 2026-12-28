"""The timing fixtures are synthetic. Every circuit and its state graph are real."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

from rededa import bankaudit, hierarchy, optimize

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def write(path, data):
    path.write_text(json.dumps(data), encoding="utf8")


def table(path, header, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        w = csv.writer(f)
        w.writerow(header.split(","))
        w.writerows(rows)


def fixture_trace(out):
    """Create synthetic Java-format timestamps for the formal test design."""
    s = read(out / "osc.json")
    lab = read(out / "lab.json")
    period = s["period_gt"]
    split = s["pauseAfter"]
    n = len(s["expected"])
    taps = len(s["pulses"])
    pause = s["pauseTicks"]
    hold = 100 + split * period
    delay = s["sampleDelay"]
    waves, rows = [], []
    for edge, values in enumerate(s["expected"]):
        rise = 100 + edge * period + (pause + 12 if edge >= split else 0)
        fall = rise + period // 2
        segment = "run" if edge < split else "resume"
        first = edge in (0, split)
        q, y = values["q"], values["out"]
        rows.append(
            [
                edge,
                segment,
                rise,
                fall,
                "" if first else period,
                period // 2,
                "" if first else period // 2,
                rise + delay,
                int(edge + 1 not in (split, n)),
                0,
                0,
                s["inputs"],
                q,
                q,
                y,
                y,
                "PASS",
            ]
        )
        for bank, pin in enumerate(s["pulses"]):
            d, width = pin["delay_gt"], pin["width_gt"]
            waves.append(
                [
                    edge,
                    segment,
                    rise,
                    bank,
                    pin["name"],
                    rise + d,
                    rise + d + width,
                    d,
                    width,
                    d,
                    width,
                    "PASS",
                ]
            )
    table(
        out / "run-trace.csv",
        "edge,segment,rise_gt,fall_gt,period_gt,high_gt,low_gt,sample_gt,run,clock,root,inputs,"
        "expected_q,observed_q,expected,observed,status",
        rows,
    )
    table(
        out / "bank-pulses.csv",
        "edge,segment,root_gt,bank,name,rise_gt,fall_gt,delay_gt,width_gt,expected_delay_gt,expected_width_gt,status",
        waves,
    )
    stop = s["expected"][split - 1]
    table(
        out / "clock-hold.csv",
        "tick,elapsed_gt,run,clock,root,observed_q,observed,status",
        (
            [hold + j, j, 0, 0, 0, stop["q"], stop["out"], "PASS"]
            for j in range(pause + 1)
        ),
    )
    write(
        out / "osc-status.json",
        {
            "mode": "aperture",
            "status": "PASS",
            "phase": "FINISHED",
            "detail": "complete",
            "osc": True,
            "osc_stage": "DRAIN",
            "reload": True,
            "build_only": False,
            "errors": 0,
            "vector": n - 1,
            "total_vectors": n,
            "root_rises": n,
            "qualified_edges": n,
            "q_bits": len(q),
            "commands_placed": 0,
            "pulse_sources": taps,
            "pulse_waves": n,
            "qualified_pulses": taps * n,
            "lock_waves": 0,
            "max_lock_spread_gt": 0,
            "max_pair_skew_gt": 0,
            "min_period_gt": period,
            "max_period_gt": period,
            "paused_hold_gt": pause,
            "tick": rise + period,
            "max_ticks": lab["maxTicks"],
            "min_ticks": lab["minTicks"],
            "quiet_ticks": lab["quietTicks"],
            "settle_ticks": lab["settleTicks"],
            "keep_chunks": lab["keepChunks"],
            "fast": lab["fast"],
            "dynamic": lab["dynamic"],
        },
    )


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys required to build an independent physical reference")
    out = tmp_path_factory.mktemp("aperture")
    hierarchy.build_rtl(
        [ROOT / "examples/macros/rtl/memory_engine.sv"],
        "memory_engine",
        out,
        optimize.Options(effort="fast", mapper="factor", clock_source="ring", base=74),
        read(ROOT / "src/minechip/pdk/weave26.json"),
        display=False,
        limit=16,
        cycles=4,
        auto_edges=6,
    )
    fixture_trace(out)
    return out


@pytest.fixture
def trial(project, tmp_path):
    for f in project.iterdir():
        if f.suffix in (".json", ".csv") or f.name == "test.txt":
            shutil.copyfile(f, tmp_path / f.name)
    return tmp_path


def test_complete_experiment_including_all_state_bits(project):
    s = read(project / "osc.json")
    r = bankaudit.verify(project)
    assert r["edges"] == 6 and r["period_samples"] == 4
    assert r["pulse_sources"] == 2 and r["qualified_pulses"] == 12
    assert r["pause_gt"] == s["period_gt"] and r["hold_samples"] == s["period_gt"] + 1
    assert r["physical_replay"] and r["register_bits"] == 40 and r["output_bits"] == 4
    assert r["min_pulse_width_gt"] == r["max_pulse_width_gt"] == 16
    assert r["static_word_line_skew_gt"] > r["bank_skew_gt"]
    assert r["skew_gt"] == r["insertion_gt"] - r["min_insertion_gt"]
    assert bankaudit.verify(project) == r


def test_independent_nonzero_source_spread(tmp_path):
    # A narrow physical source spread is different from the spread across all Q locks.
    table(
        tmp_path / "bank-pulses.csv",
        bankaudit._HEADER,
        [
            [0, "run", 50, 0, "A", 60, 76, 10, 16, 10, 16, "PASS"],
            [0, "run", 50, 1, "B", 72, 88, 22, 16, 22, 16, "PASS"],
        ],
    )
    probes = [
        {"name": n, "pos": [x, 80, 0], "delay_gt": d, "width_gt": 16}
        for x, (n, d) in enumerate([("A", 10), ("B", 22)])
    ]
    got = bankaudit._waves(
        bankaudit.clock._Evidence(tmp_path),
        {"pulses": probes},
        [(50, 90, 100)],
        1,
        {"skew_rt": 33, "bank_skew_rt": 6, "pulse_width_rt": 8},
    )
    assert got["skew_gt"] == got["pulse_fall_skew_gt"] == 12
    assert got["static_word_line_skew_gt"] == 66


@pytest.mark.parametrize(
    "name,field",
    [
        ("bank-pulses", "edge"),
        ("bank-pulses", "segment"),
        ("bank-pulses", "root_gt"),
        ("bank-pulses", "bank"),
        ("bank-pulses", "name"),
        ("bank-pulses", "rise_gt"),
        ("bank-pulses", "fall_gt"),
        ("bank-pulses", "delay_gt"),
        ("bank-pulses", "width_gt"),
        ("bank-pulses", "expected_delay_gt"),
        ("bank-pulses", "expected_width_gt"),
        ("bank-pulses", "status"),
        ("bank-pulses", "drop"),
        ("bank-pulses", "duplicate"),
        ("bank-pulses", "order"),
        ("run-trace", "period_gt"),
        ("run-trace", "run"),
        ("run-trace", "sample_gt"),
        ("run-trace", "clock"),
        ("run-trace", "observed_q"),
        ("run-trace", "observed"),
        ("clock-hold", "tick"),
        ("clock-hold", "observed_q"),
        ("clock-hold", "observed"),
        ("clock-hold", "root"),
        ("clock-hold", "drop"),
    ],
)
def test_every_pulse_field_and_pause_sample_checked(trial, name, field):
    f = trial / (name + ".csv")
    rows = list(csv.reader(f.read_text(encoding="utf8").splitlines()))
    if field == "drop":
        rows.pop(2)
    elif field == "duplicate":
        rows[2] = rows[1]
    elif field == "order":
        rows[2], rows[1] = rows[1], rows[2]
    else:
        i = rows[0].index(field)
        old = rows[2][i]
        rows[2][i] = str(int(old) + 1) if old.isdigit() else old + "x"
    table(f, ",".join(rows[0]), rows[1:])
    with pytest.raises(ValueError, match="aperture clock evidence"):
        bankaudit.verify(trial)


@pytest.mark.parametrize(
    "fault",
    [
        "timestamp_and_deltas",
        "aliased_tap",
        "delay",
        "missing_tap",
        "invalid_mode",
        "pulse_count",
        "unreported_clocks",
        "hold_length",
        "forged_cts",
        "clock_path",
        "physical_position",
        "wrong_manual",
        "missing_feedback",
        "wrong_digest",
        "summary",
        "initial_q",
        "wrong_probe",
        "premature_sample",
        "unreported_skew",
    ],
)
def test_non_csv_contracts_and_correlated_edits(trial, fault):
    s = read(trial / "osc.json")
    status = read(trial / "osc-status.json")
    report = read(trial / "report.json")
    layout = read(trial / "layout.json")
    if fault == "timestamp_and_deltas":
        f = trial / "bank-pulses.csv"
        rows = list(csv.reader(f.read_text().splitlines()))
        for k in ("rise_gt", "fall_gt", "delay_gt", "expected_delay_gt"):
            i = rows[0].index(k)
            rows[1][i] = str(int(rows[1][i]) + 2)
        table(f, ",".join(rows[0]), rows[1:])
    if fault == "aliased_tap":
        s["pulses"][0]["pos"] = s["pulses"][1]["pos"]
    if fault == "delay":
        s["pulses"][0]["delay_gt"] += 2
    if fault == "missing_tap":
        s["pulses"].pop()
    if fault == "invalid_mode":
        s["mode"] = "locking"
    if fault == "pulse_count":
        status["qualified_pulses"] -= 1
    if fault == "unreported_clocks":
        status["root_rises"] += 1
    if fault == "hold_length":
        status["paused_hold_gt"] -= 1
    if fault == "forged_cts":
        report["cts"]["pulse_sources"][0]["open_rt"] += 1
    if fault == "clock_path":
        report["clock_paths"]["step[0]"]["close_rt"] += 1
    if fault == "physical_position":
        physical = read(trial / "physical.json")
        physical["positions"][str(physical["state"]["step[0]"])][0] += 1
        write(trial / "physical.json", physical)
    if fault == "wrong_manual":
        s["clock"] = s["run"]
    if fault == "missing_feedback":
        p = layout["events"][0]["receiver"]
        layout["blocks"] = [b for b in layout["blocks"] if b[:3] != p]
    if fault == "wrong_digest":
        report["formal"]["physical_graph_sha256"] = "0" * 64
    if fault == "summary":
        report["autonomous"]["period_gt"] += 1
    if fault == "initial_q":
        layout["idle_state"] = {"step[0]": 1}
    if fault == "wrong_probe":
        path = trial / "test.txt"
        lines = path.read_text().splitlines()
        j = next(i for i, row in enumerate(lines) if row.startswith("state "))
        lines[j], lines[j + 1] = lines[j + 1], lines[j]
        path.write_text("\n".join(lines) + "\n")
    if fault == "premature_sample":
        s["sampleDelay"] = s["period_gt"] // 2 + 2
        write(trial / "osc.json", s)
        fixture_trace(trial)
    if fault == "unreported_skew":
        measured = bankaudit.verify(trial)
        del measured["static_word_line_skew_gt"]
        report["autonomous"] = measured
        report["game"] = {"status": "PASS", "autonomous": measured}
    for name, data in [
        ("osc", s),
        ("osc-status", status),
        ("report", report),
        ("layout", layout),
    ]:
        write(trial / (name + ".json"), data)
    with pytest.raises(ValueError, match="aperture clock evidence"):
        bankaudit.verify(trial)


@pytest.mark.parametrize(
    "field,bit,edge",
    [
        ("q", 0, 0),
        ("q", 31, 1),
        ("q", 32, 3),
        ("q", 39, 5),
        ("out", 0, 0),
        ("out", 3, 5),
    ],
)
def test_trace_and_expected_both_tampered_still_fail_physical_replay(
    trial, field, bit, edge
):
    s = read(trial / "osc.json")
    old = s["expected"][edge][field]
    s["expected"][edge][field] = old[:bit] + str(1 - int(old[bit])) + old[bit + 1 :]
    write(trial / "osc.json", s)
    fixture_trace(trial)
    with pytest.raises(ValueError, match=f"physical replay edge {edge}"):
        bankaudit.verify(trial)


def test_optional_game_experiment():
    out = ROOT / "build/v2/memory_engine"
    if (
        not (out / "osc-status.json").exists()
        or read(out / "report.json")["game"]["status"] != "PASS"
    ):
        pytest.skip("optional real automatic-clock trial not published")
    got = bankaudit.verify(out)
    assert got["physical_replay"] and got["status"] == "PASS"
    assert got["qualified_pulses"] == got["edges"] * got["pulse_sources"]
    assert read(out / "report.json")["game"]["autonomous"] == got
