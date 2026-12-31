"""Recompute conditional M1/M2 prices from the original clean activity files.

Never sum projected whole test boards to predict the speed of a chip.
Activity stratification indicates where the chosen transaction mix does
or does not resemble the source benchmark.
"""

from __future__ import annotations

from collections import defaultdict
import csv
import gzip
from hashlib import sha256
from io import StringIO
from pathlib import Path
import re

from tools.weave3_micro.meter import require

from . import lab_io as io

KEYS = ("memory", "dual", "add8", "add32")


def _takes(timing):
    for trial in timing["groups"]:
        if not trial["valid"]:
            continue
        require(
            re.fullmatch(r"(?:ABBA|BAAB)-[0-9]{3}", trial["id"])
            and trial["id"].startswith(trial["order"] + "-")
            and [r["board"] for r in trial["runs"]] == list(trial["order"]),
            "invalid stage activity selection",
        )
        for i, row in enumerate(trial["runs"]):
            require(row["clean"], "unmonitored component run")
            yield Path(trial["id"]) / f"{i}{row['board']}", row


def _key(digest):
    require(re.fullmatch("[a-f0-9]{64}", digest), "invalid measured file hash")
    return "samples/" + digest + ".csv.gz"


def snapshot(stage1, sub, dest):
    """Store each distinct signed phase stream once, without client or save files."""
    root = stage1 / sub / "timing"
    for path, trial in _takes(io.read(root / "result.json")):
        for k in ("states.csv", "activity.csv"):
            content = (root / path / k).read_bytes()
            match = sha256(content).hexdigest()
            require(match == trial["hashes"][k], "changed measured stage phase file")
            saved = dest / _key(match)
            if not saved.exists():
                saved.parent.mkdir(parents=True, exist_ok=True)
                with saved.open("xb") as f:
                    f.write(gzip.compress(content, compresslevel=4, mtime=0))


def _rows(folder, path, trial, k):
    digest = trial["hashes"][k]
    zipped = folder / _key(digest)
    data = (
        gzip.decompress(zipped.read_bytes())
        if zipped.exists()
        else (folder / path / k).read_bytes()
    )
    require(sha256(data).hexdigest() == digest, "modified original Stage 1 counters")
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig")), strict=True)
    require(len(set(reader.fieldnames)) == len(reader.fieldnames), "duplicate activity column")
    return list(reader)


def measured(folder, key, timed):
    """Sum all phases of each transaction, excluding startup and sentinel."""
    rows = defaultdict(lambda: defaultdict(list))
    controls = None
    header = io.read(folder / "header.json")
    for path, trial in _takes(timed):
        side = trial["board"]
        activity = _rows(folder, path, trial, "activity.csv")
        states = _rows(folder, path, trial, "states.csv")
        n = header["boards"][side]["group"]
        warm = trial["warmup"]
        count = trial["cycles"]
        require(
            len(activity) == len(states) == trial["phases"] == n * (count + warm + 1) and warm > 0,
            "incomplete original phase trace",
        )
        require(
            all(
                int(a["vector"]) == int(s["vector"]) == i and s["status"] == "PASS"
                for i, (a, s) in enumerate(zip(activity, states, strict=True))
            ),
            "invalid stage sample",
        )
        inputs = [s["inputs"] for s in states]
        require(controls is None or controls == inputs, "different Stage 1 input sequence")
        controls = inputs
        seen = 0
        for i in range(n * warm, n * (count + warm), n):
            drive = inputs[i]
            if key in ("memory", "dual"):
                kind = ("read", "write")[int(drive[-3])]
            else:
                kind = ("add", "subtract")[int(drive[-3])]
                kind += ("-cin0", "-cin1")[int(drive[-2])]
            counters = [int(a["neighbor_calls"]) for a in activity[i : i + n]]
            require(min(counters) >= 0 and len(counters) == n, "negative or incomplete phase price")
            rows[side][kind].append(counters)
            seen += sum(counters)
        require(seen == trial["neighbor_calls"], "raw calls differ from signed measurement")
    result = {}
    for side, modes in rows.items():
        total = sum(len(samples) for samples in modes.values())
        require(total == timed["metrics"][side]["cycles"], "wrong number of Stage 1 samples")
        result[side] = {}
        for kind, samples in sorted(modes.items()):
            n = len(samples)
            phases = [sum(column) / n for column in zip(*samples, strict=True)]
            result[side][kind] = dict(
                cycles=n,
                calls=sum(phases),
                setup=phases[0],
                write_permission=sum(phases[1:-2]),
                sample_open=phases[-2],
                sample_close=phases[-1],
            )
    require(
        result["A"].keys() == result["B"].keys()
        and all(v["cycles"] == result["B"][kind]["cycles"] for kind, v in result["A"].items()),
        "unmatched controller mode coverage",
    )
    return result


def read_take(folder):
    """Bind the original raw Q relation without any use of a local installed world."""
    spec = io.read(folder / "osc.json")
    status = io.read(folder / "status.json")
    count = len(spec["expected"])
    require(
        status["status"] == "PASS"
        and status["errors"] == status["commands_placed"] == 0
        and status["reload"]
        and status["qualified_edges"] == status["root_rises"] == count
        and count == status["total_vectors"]
        and status["osc"],
        "invalid long-trace launch",
    )
    with (folder / "run-trace.csv").open(encoding="utf-8-sig", newline="") as f:
        trace = list(csv.DictReader(f, strict=True))
    require(len(trace) == count, "truncated physical Q readout")
    previous = None
    for i, (raw, expected) in enumerate(zip(trace, spec["expected"], strict=True)):
        gt = int(raw["rise_gt"])
        require(
            int(raw["edge"]) == i
            and raw["status"] == "PASS"
            and raw["segment"] == ("run" if i < spec["pauseAfter"] else "resume")
            and raw["observed_q"] == raw["expected_q"] == expected["q"]
            and raw["observed"] == raw["expected"] == expected["out"]
            and raw["inputs"] == spec["inputs"]
            and (previous is None or gt > previous)
            and (i in (0, spec["pauseAfter"]) or gt - previous == spec["period_gt"]),
            "unbound or skipped physical Q exposure",
        )
        previous = gt
    return spec


def mix(usage, details, book):
    """Reweight reference prices by observed writes, without inferring a physical win."""
    if not usage.get("edges"):
        return []
    results = []
    for row in usage["observed"]:
        entry = details[row["anchor"]]
        if entry["kind"] != "array" or len(entry["read_ports"]) not in (1, 2):
            continue
        writes = row["row_write_events"]
        edges = usage["edges"]
        key = "memory" if len(entry["read_ports"]) == 1 else "dual"
        require(0 <= writes <= edges, "array does not have a unique write word")
        rates = book["modes"][key]
        projected = {}
        for side in ("A", "B"):
            projected[side] = {
                k: sum(
                    rates[side][arm][k] * n
                    for arm, n in (("write", writes), ("read", edges - writes))
                )
                / edges
                for k in ("calls", "setup", "write_permission", "sample_open", "sample_close")
            }
        results.append(
            dict(
                anchor=row["anchor"],
                edges=edges,
                write_count=writes,
                read_only_count=edges - writes,
                rate=writes / edges,
                complete_reference=key,
                calibration=projected,
                q_monitor_count=entry["physical_q_bits"] // 4,
                q_changes_per_edge=row["q_nibble_changes"] / edges,
                adc_high_switching_sensitivity=entry["physical_q_bits"]
                // 4
                * book["local"]["adc"]["calls"],
                adc_settled_activity_sensitivity=row["q_nibble_changes"]
                / edges
                * book["local"]["adc"]["setup_calls_per_changed_word"],
                monitor_scope="no route or transient cost. Passive Q never earns a timing credit",
                differential_calls=projected["A"]["calls"] - projected["B"]["calls"],
                scope="full 16 x 32 board reweighted only by write mode, no capacity extrapolation",
            )
        )
    return results
