"""Compare two Ember Well releases using the same CPU workload and meters.

Only real Java records can contribute measured activity. The optional
rail-transition estimate in the placement report is reported separately.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re


def read(path):
    return json.loads(path.read_bytes())


def load_csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def measured(rows):
    check(rows and [int(r["vector"]) for r in rows] == list(range(len(rows))), "activity row order")
    result = {}
    for k in (
        "changes",
        "neighbor_calls",
        "max_changes_per_gt",
        "dust_changes",
        "observer_changes",
        "repeater_changes",
        "torch_changes",
        "bulb_changes",
        "comparator_changes",
        "rail_changes",
    ):
        values = [int(row[k]) for row in rows]
        check(min(values) >= 0, "negative activity count")
        result[k] = max(values) if k == "max_changes_per_gt" else sum(values)
    for row in rows:
        check(int(row["max_changes_per_gt"]) <= int(row["changes"]), "peak exceeds total")
        check(
            sum(int(row[k]) for k in row if k.endswith("_changes")) <= int(row["changes"]),
            "component counts exceed total",
        )
    return result


def observations(path, lab):
    c = read(path / "closure.json")
    report = read(path / "report.json")
    key = report["game"]["lab"]
    check(bool(re.fullmatch("[0-9a-f]{10}", key)), "invalid lab key")
    check(c["status"] == "CLOSED" and report["game"]["status"] == "PASS", "requires a closed world")
    shape, edges = {
        "serv_falling_compact": ([4, 6], 413),
        "serv_well8": ([8, 16], 667),
        "vex_well8": ([8, 16], 94),
        "vex_rom8": ([8, 16], 94),
        "vex_flash8": ([8, 16], 94),
    }[c["top"]]
    check(c["lamp_panel"]["size"] == shape and c["lamp_panel"]["status"] == "PASS", "wrong panel")
    check(c["archive_sha256"] == digest(path / (c["top"] + ".zip")), "world changed")
    spec = read(path / "osc.json")
    trace = load_csv(path / "run-trace.csv")
    check(
        c["clock"]["status"] == "PASS"
        and c["clock"]["edges"] == len(spec["expected"]) == len(trace) == edges,
        "incomplete workload",
    )
    words = []
    for i, (v, r) in enumerate(zip(spec["expected"], trace, strict=True)):
        check(
            r["status"] == "PASS"
            and int(r["edge"]) == i
            and r["observed"] == v["out"]
            and r["observed_q"] == v["q"],
            "wrong CPU trace",
        )
        words.append([r["inputs"], r["observed_q"], r["observed"]])
    capture = lab / ("osc_" + key)
    check(
        digest(capture / "run-trace.csv") == digest(path / "run-trace.csv"),
        "wrong oscillator trace",
    )
    check(read(capture / "status.json") == read(path / "osc-status.json"), "incorrect lab status")
    if (path / "osc-activity.csv").is_file():
        check(
            digest(path / "osc-activity.csv") == digest(capture / "activity.csv"),
            "archived activity counts differ from the isolated oscillator run",
        )
    automatic = load_csv(capture / "activity.csv")
    check(len(automatic) == 2, "missing pause boundary")
    manual = load_csv(path / "reloaded_activity.csv")
    check(len(manual) == c["samples_per_load"], "missing manual sample")
    check(
        read(path / "fab_status.json")["chunks"] == report["core"]["chunk_fit"]["after"],
        "chunk mismatch",
    )
    summary = dict(
        top=c["top"],
        panel=shape,
        active_walls=report["core"].get("activity_walls"),
        return_counts=report["core"].get("wallgrid"),
        size=c["size"],
        area=c["area"],
        volume=c["volume"],
        blocks=c["blocks"],
        chunks=report["core"]["chunk_fit"]["after"],
        delay_rt=report["delay_rt"],
        period_gt=c["clock"]["period_gt"],
        manual_sample_gt=c["timing"]["sample_gt"],
        pause_gt=c["clock"]["pause_gt"],
        static_skew_gt=c["timing"]["static_sink_skew_gt"],
        max_lock_spread_gt=c["clock"]["max_lock_spread_gt"],
        edges=len(words),
        setup_slack_rt=c["timing"]["feedback_setup_slack_rt"],
        hold_rt=c["timing"]["min_feedback_hold_rt"],
        automatic=measured(automatic),
        manual=measured(manual),
        manual_count=len(manual),
        loads=c["loads"],
        clock_activity_sha256=digest(capture / "activity.csv"),
        meter_sha256={
            f: digest(capture / "classes" / "eda" / f)
            for f in ("Meter.class", "meter/CountChanges.class", "meter/CountNeighbors.class")
        },
        archive_sha256=c["archive_sha256"],
        rtl_sha256=c["formal"]["rtl_sha256"],
        switched_rail_estimate=report["core"].get("activity"),
    )
    identity = [
        summary["rtl_sha256"],
        read(path / "netlist.json"),
        read(path / "vectors.json"),
        read(path / "states.json"),
        read(path / "route.json")["binding"],
        spec["pauseAfter"],
        spec["inputs"],
        words,
        summary["meter_sha256"],
    ]
    return summary, identity


def compare(base, target, lab):
    a, first = observations(base, lab)
    b, second = observations(target, lab)
    check(
        first == second, "different firmware, netlist, test sequence, meter or observed transitions"
    )
    changes = {}
    for category in ("physical", "automatic", "manual"):
        old, new = (a, b) if category == "physical" else (a[category], b[category])
        changes[category] = {
            k: round(100 * (new[k] - x) / x, 4) for k, x in old.items() if type(x) is int and x
        }
    return dict(
        format="minechip/ember-measurement-1",
        status="PASS",
        baseline=a,
        optimized=b,
        change_percent=changes,
        scope=f"{a['edges']} autonomous edges and one reloaded manual run per board. Counts are not watts, TPS or FPS.",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("optimized", type=Path)
    parser.add_argument("--lab", type=Path, default=Path("build/lab"))
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    data = compare(args.baseline, args.optimized, args.lab)
    raw = json.dumps(data, indent=2, ensure_ascii=False)
    if args.out:
        with args.out.open("x", encoding="utf-8") as out:
            out.write(raw + "\n")
    print(raw)
