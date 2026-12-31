"""Production Java lifecycle, raw captures, sustained RUN and physical replay."""

from __future__ import annotations

from datetime import datetime
import re
from types import SimpleNamespace
import uuid

from minechip.paths import ROOT
from rededa import patterns, qualify, weave
from rededa.synth.wallclock import _sprint
from rededa.verify import mixed_clock
from tools import measure_wallclock
from tools.quiet_host import QuietHost, clean_record
from tools.weave3_micro.meter import digest, require, save

from . import lab_io as io
from .chip_lab_board import PLACEMENT, copy, inventory

EXTRA = (
    "build-only.txt",
    "osc.json",
    "run-trace.csv",
    "clock-hold.csv",
    "clock-skew.csv",
    "bank-pulses.csv",
    "gated-windows.csv",
    "program-rom.json",
    "rom-reads.csv",
)


def utc(value):
    dt = datetime.fromisoformat(value)
    require(dt.tzinfo is not None, "local clock cannot certify trial order")
    return dt


def collect(local, dest):
    """Preserve an incomplete capture too. Omit the game, launcher, and unfiltered logs."""
    dest.mkdir(parents=True, exist_ok=False)
    raw = io._collect(local, dest)
    for name in EXTRA:
        if (local / name).is_file():
            copy(local, dest, name)
            raw[name] = digest(local / name)
    return dict(source_sha256=raw, files=inventory(dest))


def check_raw(raw, record, board, *, role, program=None):
    """The same signed placement must have been inspected even on a zero-write launch."""
    files = inventory(raw)
    require(record["files"] == files, "changed Java evidence inventory")
    original = record["source_sha256"]
    for key, h in original.items():
        if key != "latest.log":
            require(files.get(io.ALIASES.get(key, key)) == h, f"changed original file {key}")
    require(
        re.fullmatch("[a-f0-9]{64}", original.get("latest.log", ""))
        and "lifecycle.txt" in files
        and int((raw / "pid.txt").read_text(encoding="utf-8-sig")) > 0
        and not {"failure.txt", "teardown-stall.txt", "levels.csv", "rom.csv"}.intersection(files),
        "failed or unexpectedly instrumented JVM",
    )
    lines = (raw / "lifecycle.txt").read_text(encoding="utf8").splitlines()
    require(
        any("Loading Minecraft 26.4 with Fabric Loader " in row for row in lines)
        and any("Stopping server" in row for row in lines)
        and any(
            "Saving chunks for level " in row and row.endswith("/minecraft:overworld")
            for row in lines
        ),
        "missing Java 26.4 launch, shutdown or saved world",
    )
    fab = role == "fab"
    program = board if program is None else program
    status = io.read(raw / "status.json")
    require(
        status["status"] == "PASS"
        and status["phase"] == "FINISHED"
        and status["build_only"] is fab
        and status["reload"] is not fab
        and status["errors"] == 0
        and status["fast"]
        and status["keep_chunks"]
        and bool(status.get("osc")) == (role == "osc")
        and status["chunks"] == io.read(board / "fab_status.json")["chunks"]
        and status["added_tickets"] == (status["chunks"] if fab else 0)
        and status["commands_placed"]
        == (io.read(board / "fab_status.json")["commands_placed"] if fab else 0)
        and ("build-only.txt" in files) == fab
        and ("reload.txt" in files) != fab,
        "unqualified Java launch or unexpected installation",
    )
    require(
        original["inspect.mcfunction"] == digest(board / PLACEMENT)
        and all(original[k] == digest(program / k) for k in ("test.txt", "lab.json"))
        and (
            original[PLACEMENT] == digest(board / PLACEMENT)
            if fab
            else not (raw / "placement.txt").read_text(encoding="ascii").strip()
        ),
        "modified drive program or installation",
    )
    return status


def sustained_plan(board, dest, edges):
    """Extend only the duration. Recompute every Q and lamp from the signed RTL oracle."""
    spec = io.read(board / "osc.json")
    recipe = io.read(board / "recipe.json")
    report = io.read(board / "report.json")
    require(
        type(edges) is int
        and edges >= len(spec["expected"])
        and not edges % 2
        and spec.get("mode", "locks") in ("mixed", "locks")
        and recipe["power_on"]
        and "reset" not in spec
        and set(spec["inputs"]) == {"0"},
        "unmatched sustained stimulus",
    )
    dest.mkdir(parents=True, exist_ok=False)
    for key in ("lab.json", "layout.json", "test.txt", PLACEMENT, "program-rom.json"):
        if (board / key).is_file():
            copy(board, dest, key)
    oracle = patterns.Oracle(
        board, report["top"], SimpleNamespace(**io.read(board / "netlist.json"))
    )
    weave.generate_clock_test(
        dest, io.read(board / "layout.json"), oracle, edges, spec["inputs"][:-1], power_on=True
    )
    active = io.read(dest / "osc.json")
    require(
        len(active["expected"]) == edges
        and active["pauseAfter"] == edges // 2
        and active["expected"][: len(spec["expected"])] == spec["expected"]
        and {k: v for k, v in active.items() if k not in {"expected", "pauseAfter"}}
        == {k: v for k, v in spec.items() if k not in {"expected", "pauseAfter"}},
        "extensions changed controls, contacts or golden prefix",
    )
    needed = (edges + 4) * active["period_gt"]
    require(needed < 1_000_000, "long RUN exceeds telemetry capacity")
    if needed >= 250_000:
        active["sprintLimit"] = 1_000_000
        save(dest / "osc.json", active)
    return active


def capture(folder, program, world, board, tag, world_sha256):
    name = f"hy4_chip_{tag}_{board}_{uuid.uuid4().hex[:16]}"
    local = ROOT / "build" / "lab" / name
    require(
        not local.exists() and io.sha(inventory(world)) == world_sha256,
        "missing clean source or reused JVM directory",
    )
    folder.mkdir()
    launch = dict(take=name, board=board, source_sha256=world_sha256)
    save(folder / "launch.json", launch)
    host = QuietHost()
    try:
        with host:
            place = qualify.run_lab(program, name, reload=world, osc=True, _retry=False)
            require(place == local, "unreported Java retry")
    finally:
        host.record["take"] = name
        save(folder / "host.json", host.record)
        record = collect(local, folder / "raw")
        save(folder / "raw.json", record)
    require(io.sha(inventory(world)) == world_sha256, "sustained trial altered clean release")


def check_sprint(raw, board, spec):
    """Replay every edge, clock, gated hold window, ROM read, GT and activity segment."""
    status = io.read(raw / "status.json")
    period, count = spec["period_gt"], len(spec["expected"])
    require(
        status["status"] == "PASS"
        and status["fast"]
        and not status["errors"]
        and status["max_pair_skew_gt"] == status["max_lock_spread_gt"] == 0
        and status.get("max_gate_skew_gt", 0) == 0
        and status["paused_hold_gt"] >= period
        and status["qualified_edges"] == count
        and status["max_period_gt"] == status["min_period_gt"] == period
        and digest(raw / "lab.json") == digest(board / "lab.json"),
        "failed or incomplete RUN",
    )
    measured = _sprint(raw / "wallclock.csv", limit=spec.get("sprintLimit", 250_000))
    require(
        measured["mode"] == "oscillator"
        and measured["segments"] == 2
        and measured["ticks"] >= (count - 2) * period,
        "truncated RUN",
    )
    row = dict(
        chunks=status["chunks"],
        period_gt=period,
        edges=count,
        measured_hz=measured["measured_tps"] / period,
        **measured,
    )
    row.update(measure_wallclock.check_activity(raw, row))
    wave = mixed_clock.sustained(board, raw, expected=spec)
    require(
        wave["physical_replay"]
        and wave["skew_gt"] == 0
        and wave["pause_gt"] >= period
        and wave["edges"] == count
        and wave.get("max_gate_skew_gt", 0) == 0,
        "bad clock aperture or skipped edge",
    )
    return dict(**row, clock_evidence_sha256=wave["evidence_sha256"], clock=wave)


def take(folder, board, spec, key, tag, index, world_sha256):
    raw = folder / "raw"
    launch = io.read(folder / "launch.json")
    host = io.read(folder / "host.json")
    require(
        launch["board"] == key
        and launch["source_sha256"] == world_sha256
        and re.fullmatch(f"hy4_chip_{re.escape(tag)}_{key}_[0-9a-f]{{16}}", launch["take"])
        and host["take"] == launch["take"],
        "relabeled JVM or wrong signed save",
    )
    check_raw(raw, io.read(folder / "raw.json"), board, role="osc")
    stamp = check_sprint(raw, board, spec)
    start, stop = (utc(host[k]) for k in ("start_utc", "end_utc"))
    require(
        start < stop and (stop - start).total_seconds() * 1e9 >= stamp["elapsed_ns"],
        "sprint outside the corresponding load monitor",
    )
    return dict(
        **launch,
        **stamp,
        order=index,
        pid=int((raw / "pid.txt").read_text(encoding="utf-8-sig")),
        start_utc=host["start_utc"],
        end_utc=host["end_utc"],
        clean=clean_record(host),
        files=io.hashes(folder),
    )
