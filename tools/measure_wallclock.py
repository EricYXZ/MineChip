"""Interleave long, isolated RUN measurements for an already qualified pair."""

from __future__ import annotations

from argparse import ArgumentParser
import csv
from datetime import datetime
from fractions import Fraction
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import shutil
import uuid

from minechip.paths import ROOT
from rededa import patterns, qualify, weave
from rededa.synth.wallclock import _sprint
from rededa.export import dump
from .quiet_host import QuietHost, clean_record
from .verify_improvements import read, require


def setup(folder, dest, edges):
    report = read(folder, "report.json")
    receipt = read(folder, "closure.json")
    require(
        receipt["status"] == "CLOSED" and report["game"]["status"] == "PASS",
        "use a qualified board",
    )
    spec = read(folder, "osc.json")
    require(spec.get("mode", "locks") in ("locks", "mixed"), "expected a single clock")
    power_on = "reset" not in spec and read(folder, "recipe.json").get("power_on", False)
    require(power_on or "reset" in spec, "expected power-on or resettable single clock")
    key = report["game"]["lab"]
    require(len(key) == 10 and all(c in "0123456789abcdef" for c in key), "unexpected lab key")
    clean = ROOT / "build" / "lab" / ("fab_" + key) / "release"
    require(clean.is_dir(), "the matching local clean lab save is required")
    layout = read(folder, "layout.json")
    oracle = patterns.Oracle(folder, report["top"], SimpleNamespace(**read(folder, "netlist.json")))
    dest.mkdir()
    for name in ("lab.json", "layout.json", "test.txt", "place.mcfunction"):
        shutil.copyfile(folder / name, dest / name)
    if (folder / "program-rom.json").is_file():
        shutil.copyfile(folder / "program-rom.json", dest / "program-rom.json")
    weave.generate_clock_test(dest, layout, oracle, edges, spec["inputs"][:-1], power_on=power_on)
    longer = read(dest, "osc.json")
    require(longer["expected"][: len(spec["expected"])] == spec["expected"], "oracle changed")
    require(
        all(longer[k] == v for k, v in spec.items() if k not in ("expected", "pauseAfter")),
        "probe changed more than the duration",
    )
    # Keep the old capture cap for short trials. Make room for the
    # complete RUN segments on slow boards, including startup and drain.
    required = (edges + 4) * longer["period_gt"]
    require(required < 1_000_000, "reduce --edges to fit the sustained trace")
    if required >= 250_000:
        longer["sprintLimit"] = 1_000_000
        dump(dest / "osc.json", longer)
    return clean, longer


def stability(results, folder):
    """Keep a complete interleaved set or reject it in its entirety.

    Ratios use the raw tick/time pairs. Comparing the exact fractions keeps
    the inclusive ten-percent boundary independent of rounding displayed Hz.
    """
    require([r["board"] for r in results] == list("ABBA")
            and [r["order"] for r in results] == list(range(4))
            and len({r["take"] for r in results}) == 4, "missing independent ABBA takes")
    quiet = True
    previous = None
    for i, row in enumerate(results):
        path = folder / f"host-{i}-{row['board']}.json"
        require(hashlib.sha256(path.read_bytes()).hexdigest() == row["host_sha256"],
                "host record changed")
        record = read(folder, path.name)
        require(record["take"] == row["take"], "host record belongs to another take")
        clean = clean_record(record)
        if clean:
            start, end = (datetime.fromisoformat(record[k]) for k in ("start_utc", "end_utc"))
            clean = ((previous is None or start > previous)
                     and (end - start).total_seconds() * 1e9 >= row["elapsed_ns"])
            previous = end
        quiet &= clean
    jitter = {}
    for key in "AB":
        takes = [r for r in results if r["board"] == key]
        require(takes[0]["period_gt"] == takes[1]["period_gt"]
                and all(type(r[k]) is int and r[k] > 0
                        for r in takes for k in ("period_gt", "elapsed_ns", "ticks")),
                "invalid timing counters")
        rates = [Fraction(r["ticks"], r["elapsed_ns"] * r["period_gt"]) for r in takes]
        jitter[key] = max(rates) / min(rates) - 1
    valid = quiet and max(jitter.values()) <= Fraction(1, 10)
    return dict(valid=valid, quiet=quiet, jitter={k: float(v) for k, v in jitter.items()})


def check_activity(folder, run):
    """Recover the two RUN intervals directly from the hashed per-GT trace.

    The server also writes a small per-segment table. It cannot replace
    counters from the original wall-clock recording or move the pause.
    """
    trace = folder / "wallclock.csv"
    summary = folder / "activity.csv"
    require(hashlib.sha256(trace.read_bytes()).hexdigest() == run["sha256"],
            "changed per-GT trace")
    fields = ("changes", "neighbor_calls", "rail_changes", "dust_changes", "dust_neighbor_calls")
    segments = []
    ticks = 0
    with trace.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        require(len(set(rows.fieldnames)) == len(rows.fieldnames), "ambiguous per-GT counters")
        for row in rows:
            index, gt = int(row["segment"]), int(row["gt"])
            if index == len(segments):
                require(index < 2, "extra RUN interval")
                start = gt
                totals = dict.fromkeys(fields, 0)
                totals.update(max_changes_per_gt=0, until_last_change_gt=-1)
                segments.append(totals)
            require(index == len(segments) - 1 and index >= 0
                    and row["mode"] == "oscillator" and int(row["chunks"]) == run["chunks"],
                    "wrong RUN segment or loaded chunks")
            for key in fields:
                value = int(row[key])
                require(value >= 0, "negative per-GT activity")
                totals[key] += value
            changes = int(row["changes"])
            if changes:
                totals["until_last_change_gt"] = gt - start
            totals["max_changes_per_gt"] = max(totals["max_changes_per_gt"], changes)
            ticks += 1
    require(len(segments) == 2 and ticks == run["ticks"] + 2, "incomplete RUN activity")
    with summary.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream, strict=True)
        require(len(set(rows.fieldnames)) == len(rows.fieldnames), "ambiguous activity summary")
        for i, (record, totals) in enumerate(zip(rows, segments, strict=True)):
            require(int(record["vector"]) == i
                    and all(int(v) >= 0 for k, v in record.items() if k != "until_last_change_gt")
                    and all(int(record[k]) == v for k, v in totals.items()),
                    "activity summary differs from per-GT counters")
    counts = dict(changes=sum(r["changes"] for r in segments),
                  neighbor_calls=sum(r["neighbor_calls"] for r in segments),
                  peak=max(r["max_changes_per_gt"] for r in segments),
                  activity_sha256=hashlib.sha256(summary.read_bytes()).hexdigest())
    require(all(run.get(k, v) == v for k, v in counts.items()), "changed RUN activity")
    return counts


def _attempt(args, boards, folder):
    folder.mkdir(parents=True)
    results = []
    for i, name in enumerate("ABBA"):
        clean, spec = boards[name]
        key = f"sustained_{i}_{name}_" + uuid.uuid4().hex[:8]
        host = QuietHost()
        log = folder / f"host-{i}-{name}.json"
        try:
            with host:
                place = qualify.run_lab(args.out / name, key, reload=clean, osc=True)
                host.record["take"] = place.name
        finally:
            dump(log, host.record)
        status = read(place, "status.json")
        period = spec["period_gt"]
        require(
            status["status"] == "PASS"
            and status["fast"]
            and status["errors"] == 0
            and status["max_pair_skew_gt"] == status["max_lock_spread_gt"] == 0
            and status["paused_hold_gt"] >= period
            and status["qualified_edges"] == args.edges
            and status["max_period_gt"] == status["min_period_gt"] == period,
            "incomplete RUN",
        )
        measured = _sprint(place / "wallclock.csv", limit=spec.get("sprintLimit", 250_000))
        require(
            measured["mode"] == "oscillator"
            and measured["segments"] == 2
            and measured["ticks"] >= (args.edges - 2) * period,
            "incomplete RUN segments",
        )
        result = dict(
            take=place.name,
            order=i,
            board=name,
            chunks=status["chunks"],
            period_gt=period,
            edges=args.edges,
            measured_hz=measured["measured_tps"] / period,
            host_sha256=hashlib.sha256(log.read_bytes()).hexdigest(),
            **measured,
        )
        result.update(check_activity(place, result))
        if spec.get("mode") == "mixed" or (place / "program-rom.json").exists():
            from rededa.verify.mixed_clock import sustained

            source = args.a if name == "A" else args.b
            audit = sustained(source, place, expected=spec)
            require(audit["skew_gt"] == 0 and audit["pause_gt"] >= period,
                    "sustained clock audit failed")
            dump(folder / f"clock-{i}-{name}.json", audit)
            result["clock_evidence_sha256"] = audit["evidence_sha256"]
        results.append(result)
        print(json.dumps(result), flush=True)
        dump(folder / "measurements.json", results)
    return stability(results, folder)


def main(argv=None):
    p = ArgumentParser(description=__doc__)
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--edges", default=240, type=int)
    p.add_argument("--attempts", default=8, type=int, help="maximum number of complete ABBA sets")
    args = p.parse_args(argv)
    if args.attempts < 1:
        p.error("--attempts must be positive")
    args.out.mkdir(parents=True, exist_ok=False)
    boards = {
        name: setup(folder, args.out / name, args.edges)
        for name, folder in (("A", args.a), ("B", args.b))
    }
    require(boards["A"][1]["expected"] == boards["B"][1]["expected"], "different stimuli")
    attempts = []
    for serial in range(1, args.attempts + 1):
        folder = args.out / "attempts" / str(serial)
        outcome = _attempt(args, boards, folder)
        attempts.append(outcome)
        dump(args.out / "attempts.json", attempts)
        print(f"ABBA {serial} | {outcome}", flush=True)
        if outcome["valid"]:
            for path in sorted(folder.glob("*.json")):
                shutil.copyfile(path, args.out / path.name)
            return
    p.exit(1, "no clean, stable ABBA set; all attempts preserved\n")


if __name__ == "__main__":
    main()
