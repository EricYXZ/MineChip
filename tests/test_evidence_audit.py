"""Java evidence checks with tiny physical fixtures and optional real releases."""

from __future__ import annotations

import copy
import csv
import gzip
import io
import json
import random
import shutil
import zipfile
from pathlib import Path

import pytest

from minechip import verify as verify_v2
from rededa.pnr import weave3
from rededa import evidence_audit as audit
from rededa import fabric, rtl, sram, weave
from rededa.voxel import Chip

ROOT = Path(__file__).resolve().parents[1]


def layout(chip):
    return dict(vars(chip), blocks=[[*pos, raw] for pos, raw in chip.blocks.items()])


def test_reversed_fill_negative_axis_and_missing_ticket():
    commands = [
        "fill 16 58 16 -1 58 15 minecraft:white_concrete",
        "# @settle",
        "setblock -17 76 -1 minecraft:redstone_torch",
        "setblock -19 80 -1 minecraft:repeater",
    ]
    expected = {(x, z) for x in (-1, 0, 1) for z in (0, 1)} | {(-2, -1)}
    tickets = [
        {"type": "minecraft:forced", "level": 31, "chunk_pos": p} for p in expected
    ]
    assert audit.check_tickets(commands, tickets) == 7
    for rows in [
        tickets[1:],
        [*tickets, tickets[0]],
        [*tickets, dict(tickets[0], chunk_pos=(2, 2))],
        [dict(tickets[0], level=33), *tickets[1:]],
        [dict(tickets[0], type="minecraft:player"), *tickets[1:]],
    ]:
        with pytest.raises(ValueError, match="chunk ticket"):
            audit.check_tickets(commands, rows)


def test_probe_values_and_activity_come_from_the_active_device():
    model = {
        "inputs": {"a": (-1, 66, 0)},
        "outputs": {"y": (1, 67, 0)},
        "registers": {},
        "cells": [{"pos": (0, 67, 0)}],
        "blocks": [
            [-1, 66, 0, "lever[face=wall,facing=west]"],
            [0, 66, 0, "red_concrete"],
            [0, 67, 0, "redstone_torch"],
            [1, 67, 0, "redstone_lamp"],
        ],
    }
    cases = [("0", "1", ""), ("1", "0", ""), ("0", "1", "")]
    plan = audit.Circuit(model).predict(cases, cases[0])
    assert plan.samples == ["f", "0", "f"]
    for forged in ("0", "5", "1", "?", "", "ff"):
        with pytest.raises(ValueError, match="internal probe"):
            plan.check_probe(0, forged, "trial")
    activity = {
        "changes": 3,
        "until_last_change_gt": 6,
        "torch_changes": 1,
        "repeater_changes": 0,
        "bulb_changes": 0,
        "max_changes_per_gt": 1,
    }
    plan.check_activity(1, activity, "trial")
    for key, value in (
        ("max_changes_per_gt", 0),
        ("torch_changes", 0),
        ("changes", 2),
        ("until_last_change_gt", 0),
    ):
        with pytest.raises(ValueError, match="activity"):
            plan.check_activity(1, {**activity, key: value}, "trial")


def test_packed_sampler_matches_serial_edges_and_keeps_hidden_state():
    rng = random.Random(43256)
    for count in (1, 2, 3, 8, 91, 231, 1827):
        mask = (1 << count) - 1
        for initial in (0, 1):
            for edges in (0, 1, mask, rng.getrandbits(count)):
                data = rng.getrandbits(count)
                level, result = initial, 0
                for j in range(count):
                    if (edges >> j) & 1:
                        level = (data >> j) & 1
                    result |= level << j
                assert audit._hold(data, edges, mask, initial) == result


def test_word_enable_replays_identical_writes_and_disabled_words():
    physical = audit.Circuit(layout(sram.make(2, 1)))
    # WE, ADDR, DIN, CLK. The same Q can mean either a disabled word or
    # a word that unlocked, sampled the same data, and locked again.
    cases = [
        ("0000", "0", "00"),
        ("1010", "0", "00"),
        ("1011", "1", "10"),
        ("1010", "1", "10"),
        ("1011", "1", "10"),
        ("0110", "0", "10"),
        ("0111", "0", "10"),
        ("0000", "1", "10"),
    ]
    plan = physical.predict(cases, cases[0])
    assert plan.samples == ["00", "00"] + ["f0"] * 6
    assert plan.unlocks == [(1 << 2) | (1 << 4), 0]
    assert set(plan.events(2)) == {(0, "clock"), (30, "Q0"), (32, "Q0"), (46, "Q0")}
    assert set(plan.events(4)) == {(0, "clock"), (30, "Q0"), (46, "Q0")}
    assert set(plan.events(6)) == {(0, "clock")}
    broken = cases[:]
    broken[6] = ("0111", "1", "11")
    with pytest.raises(ValueError, match="without a physical write"):
        physical.predict(broken, cases[0])


def trace(plan, measurements):
    """One positive edge after a settled low initial drive."""
    drive = plan.cases[0][0]
    settle = "PASS elapsed=70 quiet=14"
    schedule = [("0", "71", "DRIVE", drive), ("0", "141", "SAMPLE", settle)]
    initial = {"tick": "70", "settled_gt": "16", "quiet_gt": "16"}
    raw = [
        (54, -1, "READY", "4 chunks at BLOCK_TICKING"),
        (54, -1, "WAIT", "RELOAD"),
        (70, -1, "SETTLED", "elapsed=16, quiet=16, writes=0"),
        (71, 0, "DRIVE", drive),
        *[(71 + dt, 0, kind, detail) for dt, kind, detail in measurements],
        (141, 0, "SAMPLE", settle),
        (141, 0, "COMPLETE", "all vectors"),
    ]
    rows = [
        dict(zip(("tick", "vector", "kind", "detail"), map(str, item), strict=True))
        for item in raw
    ]
    return rows, plan, schedule, initial, 4, "fixture"


@pytest.fixture(scope="module")
def ram_trial():
    plan = audit.Circuit(layout(sram.make(2, 1))).predict(
        [("1011", "1", "10")], ("1010", "0", "00")
    )
    lever = "-6, 67, -9 Block{minecraft:lever}[face=wall,facing=north,powered=true]"
    q = "0, 76, 1 Block{minecraft:repeater}[delay=1,facing=north,"
    measurements = [
        (0, "clock", lever),
        (30, "Q0", q + "locked=false,powered=false]"),
        (32, "Q0", q + "locked=false,powered=true]"),
        (46, "Q0", q + "locked=true,powered=true]"),
    ]
    evidence = trace(plan, measurements)
    audit.check_events(*evidence)
    return evidence


@pytest.mark.parametrize(
    "fault",
    [
        "no_open",
        "no_lock",
        "early",
        "delay",
        "facing",
        "phase",
        "other_word",
        "glitch",
        "duplicate",
        "clock_dir",
        "missing_wait",
        "unexpected_load",
        "unfinished",
    ],
)
def test_repeater_events_require_the_physical_enable_and_close(ram_trial, fault):
    rows, *args = ram_trial
    rows = copy.deepcopy(rows)
    if fault == "no_open":
        del rows[5]
    elif fault == "no_lock":
        del rows[7]
    elif fault == "early":
        rows[5]["tick"] = "97"
    elif fault == "delay":
        rows[6]["detail"] = rows[6]["detail"].replace("delay=1", "delay=2")
    elif fault == "facing":
        rows[6]["detail"] = rows[6]["detail"].replace("north", "east")
    elif fault == "phase":
        rows[6]["detail"] = rows[6]["detail"].replace("locked=false", "locked=true")
    elif fault == "other_word":
        rows[6]["kind"] = "Q1"
    elif fault == "glitch":
        rows[5]["detail"] = rows[5]["detail"].replace("powered=false", "powered=true")
    elif fault == "duplicate":
        rows.insert(6, rows[5])
    elif fault == "clock_dir":
        rows[4]["detail"] = rows[4]["detail"].replace("north", "west")
    elif fault == "missing_wait":
        del rows[1]
    elif fault == "unexpected_load":
        rows[0]["detail"] = "7 chunks at BLOCK_TICKING"
    elif fault == "unfinished":
        del rows[-1]
    with pytest.raises(ValueError):
        audit.check_events(rows, *args)


def test_same_value_write_cannot_disappear_from_event_log():
    plan = audit.Circuit(layout(sram.make(2, 1))).predict(
        [("1011", "1", "10")], ("1010", "1", "10")
    )
    lever = "-6, 67, -9 Block{minecraft:lever}[face=wall,facing=north,powered=true]"
    with pytest.raises(ValueError, match="missing CLK or Q probe"):
        audit.check_events(*trace(plan, [(0, "clock", lever)]))


def test_wall_observer_activation_and_release_are_separate_events(tmp_path):
    src = tmp_path / "dut.sv"
    src.write_text(
        "module dut(input clk,d,output reg q); always @(posedge clk) q<=~d; endmodule",
        encoding="utf8",
    )
    circuit = fabric.cover(rtl.read_design(src, "dut"), "factor")
    chip = Chip(
        weave3.edge_route(fabric.plan(circuit)),
        weave.load_process(weave.PDK),
        "local",
        68,
    )
    plan = audit.Circuit(layout(chip)).predict([("01", "1", "1")], ("00", "0", "0"))
    lever = "-5, 74, -6 Block{minecraft:lever}[face=wall,facing=north,powered=true]"
    q = "-10, 68, 0 Block{minecraft:waxed_copper_bulb}[lit=true,powered="
    measurements = [
        (0, "clock", lever),
        (20, "Q0", q + "true]"),
        (22, "Q0", q + "false]"),
    ]
    audit.check_events(*trace(plan, measurements))
    for wrong in [
        measurements[:-1],
        [measurements[0], (0, "Q0", q + "true]"), measurements[2]],
        [
            measurements[0],
            (20, "Q0", q.replace("waxed_copper_bulb", "repeater") + "true]"),
            measurements[2],
        ],
        [*measurements[:-1], (22, "Q0", q + "true]")],
    ]:
        with pytest.raises(ValueError, match="Q probe"):
            audit.check_events(*trace(plan, wrong))


def published(tmp_path, name):
    src = ROOT / "build" / "v2" / name
    if not (src / f"{name}.zip").is_file():
        pytest.skip("optional published Java evidence absent")
    return shutil.copytree(src, tmp_path / "copy")


def test_matching_probe_corruption_in_both_loads_is_detected(tmp_path):
    out = published(tmp_path, "full_adder")
    for run in ("placed", "reloaded"):
        path = out / (run + ".csv")
        with path.open(encoding="utf8", newline="") as fp:
            rows = list(csv.DictReader(fp))
        powers = rows[0]["cell_power_hex"]
        rows[0]["cell_power_hex"] = ("f" if powers[0] == "0" else "0") + powers[1:]
        with path.open("w", encoding="utf8", newline="") as fp:
            writer = csv.DictWriter(fp, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
    with pytest.raises(ValueError, match="internal probe"):
        verify_v2.verify(out)


def test_archive_with_correct_crc_but_one_missing_forced_chunk_is_rejected(tmp_path):
    out = published(tmp_path, "full_adder")
    world = out / "full_adder.zip"
    copy = tmp_path / "changed.zip"
    missing = None
    with zipfile.ZipFile(world) as source, zipfile.ZipFile(copy, "w") as target:
        for info in source.infolist():
            raw = source.read(info)
            if info.filename.endswith("/overworld/data/minecraft/chunk_tickets.dat"):
                data = verify_v2._nbt(source, info.filename)
                missing = data["data"]["tickets"].pop()
                buf = io.BytesIO()
                data.write(buf)
                raw = gzip.compress(buf.getvalue())
            target.writestr(info, raw)
    assert missing
    copy.replace(world)
    with pytest.raises(ValueError, match="forced chunk tickets differ"):
        verify_v2.verify(out)


def test_automatic_run_cannot_restore_a_ticket_absent_before_the_test(tmp_path):
    out = published(tmp_path, "bcd_counter")
    path = out / "osc-status.json"
    status = json.loads(path.read_bytes())
    assert status["added_tickets"] == 0
    status["added_tickets"] = 1
    path.write_text(json.dumps(status), encoding="utf8")
    with pytest.raises(ValueError, match="autonomous reload: wrong added_tickets"):
        verify_v2.verify(out)


@pytest.mark.parametrize("name", ["pixel_count", "sweep"])
def test_written_back_sampler_replays_actual_cold_observations(name):
    src = ROOT / "build" / "v2" / name
    if not (src / f"{name}.zip").is_file():
        pytest.skip("optional physical sampler evidence absent")
    report = verify_v2._read(src / "report.json")
    circuit = audit.Circuit(verify_v2._read(src / "layout.json"))
    assert circuit.captures
    vectors = verify_v2._read(src / "vectors.json")
    states = verify_v2._read(src / "states.json")
    cases = [(a, y, q) for (a, y), q in zip(vectors, states, strict=True)]
    if report["return_to_zero"]:
        cases.append(cases[0])
    start = tuple("0" * len(word) for word in cases[0])
    prediction = circuit.predict(cases, start)
    assert prediction.samples == [
        row["cell_power_hex"] for row in verify_v2._rows(src / "reloaded.csv")
    ]
    cold = verify_v2._read(src / "cold-program.json")["samples"]
    replay = circuit.predict(cold, cold[0], retained=prediction.retained)
    stage = src / report["game"]["cold_reload"]["evidence"]
    assert replay.samples == [
        row["cell_power_hex"] for row in verify_v2._rows(stage / "retained.csv")
    ]
