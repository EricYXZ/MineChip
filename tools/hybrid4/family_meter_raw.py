"""Cold-load one genuine release and audit complete GTs for a family workload."""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import uuid

from minechip import verify as verification
from minechip.paths import ROOT
from rededa import bankaudit, clockaudit, qualify
from rededa.synth.wallclock import _sprint
from tools import measure_wallclock
from tools.quiet_host import QuietHost, clean_record
from tools.weave3_micro.meter import digest, require, save

from . import chip_lab_board as boards, chip_lab_raw as raw, lab_io as io, meter


def capture(folder, plan, world, label, tag, stamp):
    """The existing reload runner clones the image. Never install or patch it."""
    name = f"hy4_family_{tag}_{label}_{uuid.uuid4().hex[:16]}"
    local = ROOT / "build" / "lab" / name
    require(
        not local.exists() and io.sha(boards.inventory(world)) == stamp,
        "reused JVM directory or changed clean world",
    )
    folder.mkdir()
    save(folder / "launch.json", dict(take=name, board=label, source_sha256=stamp))
    host = QuietHost()
    try:
        with host:
            place = qualify.run_lab(
                plan.deck, name, reload=world, osc=plan.oscillator is not None, _retry=False
            )
            require(place == local, "unreported family launch retry")
    finally:
        host.record["take"] = name
        save(folder / "host.json", host.record)
        capture = raw.collect(local, folder / "raw")
        save(folder / "raw.json", capture)
    require(io.sha(boards.inventory(world)) == stamp, "source ZIP clone changed during scoring")


def _rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        require(
            reader.fieldnames and len(set(reader.fieldnames)) == len(reader.fieldnames),
            "duplicate telemetry header",
        )
        for r in reader:
            require(None not in r and None not in r.values(), "incomplete family telemetry")
            yield r


def _manual(source, plan, chunks):
    identity = plan.identity
    first, stop = identity["start"], identity["stop"]
    # Give the repository's full physical verifier exactly its ordinary
    # per-run filenames. Never change a signed report or a captured CSV.
    with TemporaryDirectory(prefix="family-observe-") as scratch:
        folder = Path(scratch)
        for name in ("lab.json", "test.txt"):
            boards.copy(plan.deck, folder, name)
        for suffix in boards.MANUAL_SUFFIXES:
            name = "samples.csv" if suffix == ".csv" else suffix[1:]
            boards.copy(source, folder, name, "take" + suffix)
        _, probes = verification._trial(
            folder, "take", plan.cases, plan.initial, plan.prediction, chunks
        )
    timing = list(_rows(source / "timing.csv"))
    activity = list(_rows(source / "activity.csv"))
    require(
        len(activity) == len(timing) == identity["total_vectors"] == stop + 1,
        "short manual workload or missing sentinel",
    )
    tick = [int(row["start_tick"]) for row in timing]
    require(
        int(timing[-1]["sample_tick"]) - tick[0] + 1 <= plan.settings["trace_limit"],
        "incomplete or truncated family telemetry",
    )
    measured = meter.counters(source, timing, activity, chunks, first, stop)
    ticks = tick[stop] - tick[first]
    warm = tick[first] - tick[0]
    require(
        warm >= identity["warmup_gt"]
        and ticks >= identity["target_gt"]
        and ticks == sum(int(t["elapsed_gt"]) + 1 for t in timing[first:stop]),
        "insufficient warm-up, duration or drive interval",
    )
    scored = activity[first:stop]
    return dict(
        ticks=ticks,
        warmup_ticks=warm,
        elapsed_ns=measured["elapsed_ns"],
        changes=sum(int(a["changes"]) for a in scored),
        neighbor_calls=measured["neighbor_calls"],
        peak=measured["peak_per_gt"],
        peak_calls=measured["peak_neighbors_per_gt"],
        manual_probe_sha256=probes,
        wallclock_sha256=digest(source / "wallclock.csv"),
        activity_sha256=digest(source / "activity.csv"),
    )


def _aperture(board, take, spec):
    """Recompute native pulse banks against the original qualified topology."""
    ev = clockaudit._Evidence(take)
    require(ev.json("osc.json") == spec, "aperture plan mismatch")
    status = ev.json("status.json")
    layout = io.read(board / "layout.json")
    report = io.read(board / "report.json")
    names = list(layout["registers"])
    period, split = spec["period_gt"], spec["pauseAfter"]
    count = len(spec["expected"])
    sources = len(spec["pulses"])
    width = report["formal"]["output_bits"]
    require(
        spec["mode"] == "aperture"
        and not spec.get("registers")
        and not spec.get("reset")
        and len(names) == layout["memories"]["bits"] == report["formal"]["state_bits"]
        and not any(layout.get("idle_state", {}).values())
        and 2 <= split <= count - 2
        and period == 4 * spec["half_rt"],
        "invalid memory ring shape",
    )
    expected = dict(
        mode="aperture",
        osc=True,
        osc_stage="DRAIN",
        detail="complete",
        root_rises=count,
        qualified_edges=count,
        vector=count - 1,
        total_vectors=count,
        q_bits=len(names),
        pulse_sources=sources,
        pulse_waves=count,
        qualified_pulses=count * sources,
        lock_waves=0,
        max_lock_spread_gt=0,
        max_pair_skew_gt=0,
    )
    require(all(status.get(k) == v for k, v in expected.items()), "incomplete aperture launch")
    clockaudit._lab(board, status)
    cycles, pulse = clockaudit._cycles(
        ev, spec, status, width, period, split, register_bits=len(names)
    )
    closed = bankaudit._plan(board, layout, report, spec)
    observed = bankaudit._waves(ev, spec, cycles, split, report["cts"])
    pause = clockaudit._hold(
        ev, spec, status, cycles, split, period, max(0, closed - pulse["high_gt"])
    )
    require(
        clockaudit._reference(board, spec, report, names, width, aperture=True)
        and pause["pause_gt"] >= period,
        "missing pulse DAG replay or incomplete hold",
    )
    measured = _sprint(take / "wallclock.csv", limit=spec.get("sprintLimit", 250_000))
    require(
        measured["segments"] == 2
        and measured["mode"] == "oscillator"
        and measured["ticks"] >= (count - 2) * period,
        "truncated memory ring timing",
    )
    measure_wallclock.check_activity(take, dict(chunks=status["chunks"], **measured))
    return dict(**observed, **pause, physical_replay=True, evidence_sha256=ev.sha.hexdigest())


def resumed(trace, wallclock, *, split, period, units, chunks):
    """Score only complete resume cycles. Keep and verify the warm-up GTs too."""
    require(len(trace) == split + units + 1 and split >= 2 and units >= 2, "missing ring interval")
    first, last = int(trace[split]["rise_gt"]), int(trace[-1]["rise_gt"])
    warm = int(trace[split - 1]["rise_gt"]) - int(trace[0]["rise_gt"])
    require(
        last - first == period * units
        and warm == (split - 1) * period
        and all(
            row["segment"] == ("run" if i < split else "resume") for i, row in enumerate(trace)
        ),
        "altered, missing or aperiodic resume boundary",
    )
    counters = Counter()
    start_ns = end_ns = None
    peak = peak_calls = 0
    seen = 0
    for row in wallclock:
        gt = int(row["gt"])
        if not first <= gt <= last:
            continue
        require(
            row["mode"] == "oscillator"
            and int(row["segment"]) == 1
            and int(row["chunks"]) == chunks
            and gt == first + seen
            and int(row["tick_ns"]) > 0,
            "resume interval outside the recorded ring segment",
        )
        seen += 1
        if gt == first:
            start_ns = int(row["start_ns"])
        if gt == last:
            end_ns = int(row["start_ns"])
            continue
        for key in ("changes", "neighbor_calls"):
            require(int(row[key]) >= 0, "negative active tick count")
            counters[key] += int(row[key])
        peak = max(peak, int(row["changes"]))
        peak_calls = max(peak_calls, int(row["neighbor_calls"]))
    require(
        seen == last - first + 1
        and start_ns is not None
        and end_ns is not None
        and 0 <= start_ns < end_ns,
        "incomplete root-to-root telemetry",
    )
    return dict(
        ticks=last - first,
        warmup_ticks=warm,
        elapsed_ns=end_ns - start_ns,
        peak=peak,
        peak_calls=peak_calls,
        changes=counters["changes"],
        neighbor_calls=counters["neighbor_calls"],
    )


def _ring(source, plan, chunks):
    spec = plan.oscillator
    if spec.get("mode") == "aperture":
        proof = _aperture(plan.board, source, spec)
    else:
        proof = raw.check_sprint(source, plan.board, spec)["clock"]
    identity = plan.identity
    measured = resumed(
        list(_rows(source / "run-trace.csv")),
        _rows(source / "wallclock.csv"),
        split=spec["pauseAfter"],
        period=spec["period_gt"],
        units=identity["units"],
        chunks=chunks,
    )
    require(
        measured["ticks"] >= identity["target_gt"]
        and measured["warmup_ticks"] >= identity["warmup_gt"],
        "insufficient sustained clock work",
    )
    return dict(
        **measured,
        clock=proof,
        wallclock_sha256=digest(source / "wallclock.csv"),
        activity_sha256=digest(source / "activity.csv"),
    )


def check(folder, plan, label, tag, index, stamp):
    launch = io.read(folder / "launch.json")
    host = io.read(folder / "host.json")
    source = folder / "raw"
    require(
        launch["board"] == label
        and launch["source_sha256"] == stamp
        and re.fullmatch(f"hy4_family_{re.escape(tag)}_{label}_[0-9a-f]{{16}}", launch["take"])
        and host["take"] == launch["take"],
        "relabeled or unbound family take",
    )
    status = raw.check_raw(
        source,
        io.read(folder / "raw.json"),
        plan.board,
        role="osc" if plan.oscillator is not None else "vectors",
        program=plan.deck,
    )
    measure = _ring if plan.oscillator is not None else _manual
    stamp_data = measure(source, plan, status["chunks"])
    begin, end = (raw.utc(host[k]) for k in ("start_utc", "end_utc"))
    require(
        begin < end and (end - begin).total_seconds() * 1e9 >= stamp_data["elapsed_ns"] > 0,
        "measurement outside the quiet host window",
    )
    return dict(
        **launch,
        **stamp_data,
        order=index,
        pid=int((source / "pid.txt").read_text(encoding="utf-8-sig")),
        chunks=status["chunks"],
        clean=clean_record(host),
        files=io.hashes(folder),
        units=plan.identity["units"],
        start_utc=host["start_utc"],
        end_utc=host["end_utc"],
    )
