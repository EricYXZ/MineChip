"""Replay Java's real lever times, then compare lamps and every SRAM lock and Q transition."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import re
from collections import Counter

from minechip.circuit_sim import Circuit
from rededa import redproof


def require(ok, message):
    if not ok:
        raise ValueError(f"GT evidence: {message}")


def read_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def compare(project, run="reloaded"):
    project = Path(project)
    require(re.fullmatch(r"placed|reloaded|repeat_[0-9]+", run), "unrecognized lab run")
    layout = redproof._read(project / "layout.json")
    require(layout.get("sram") or layout.get("memories"), "expected an SRAM circuit")
    reported = redproof._read(project / "report.json")["game"]
    require(reported["status"] == "PASS" and run in reported["runs"], "missing Java trial")
    circuit = Circuit.load(project)
    events = read_rows(project / (run + "_events.csv"))
    inputs = list(layout["inputs"])
    drive = []
    active = {}
    for row in events:
        if row["kind"] != "DRIVE":
            continue
        word = row["detail"]
        require(int(row["vector"]) == len(drive) and set(word) <= set("01"), "unordered trace")
        levels = dict(zip(inputs, map(int, word), strict=True))
        drive.append(
            dict(
                gt=int(row["tick"]),
                inputs={k: v for k, v in levels.items() if active.get(k, 0) != v},
            )
        )
        active = levels
    require(
        len(drive) == reported["vectors_per_run"] and events[-1]["kind"] == "COMPLETE",
        "incomplete drive sequence",
    )
    final = int(events[-1]["tick"])
    # Only lever edges and the time horizon enter the simulation. The game
    # measurements are read and matched separately after the final tick.
    trace = circuit.ticks(stimulus=drive, until=final, trace_limit=32768, watch_state=[])
    require(not trace["pending"] and not trace["memory"]["active"], "pending writes")
    for name in ("TRACE_TRUNCATED", "RAM_TRACE_TRUNCATED"):
        require(not trace["warning_counts"].get(name), "truncated prediction")
    planned = Counter()
    for window in trace["memory"]["windows"]:
        if window["phase"] == "capture":
            continue
        q = tuple(window["q"])
        planned[window["open_gt"], q, False, window["before"]] += 1
        require(window["writes"] <= 1, "multiple Q transitions in one window")
        if window["writes"]:
            planned[window["first_write_gt"], q, False, window["after"]] += 1
        planned[window["close_gt"], q, True, window["after"]] += 1
    states = {tuple(r["q"]): k for k, r in layout["registers"].items()}
    expected = Counter()
    q_events = []
    for row in events:
        if not re.fullmatch(r"Q\d+", row["kind"]):
            continue
        coords, raw = row["detail"].split(" Block{minecraft:repeater}[", 1)
        point = tuple(map(int, coords.split(", ")))
        require(
            point in states and list(states)[int(row["kind"][1:])] == point, "Q position mismatch"
        )
        fields = dict(token.split("=", 1) for token in raw.removesuffix("]").split(","))
        tick = int(row["tick"])
        require(
            all(fields[k] in ("true", "false") for k in ("powered", "locked")), "non-binary storage"
        )
        bit = int(fields["powered"] == "true")
        expected[tick, point, fields["locked"] == "true", bit] += 1
        q_events.append((tick, point, bit))
    require(
        planned == expected,
        f"storage events differ at {next(iter((planned - expected) or (expected - planned)), None)}",
    )
    frames = trace["samples"]
    observed = read_rows(project / (run + ".csv"))
    registers = read_rows(project / (run + "_states.csv"))
    require(len(observed) == len(drive), "missing lamp records")
    current = dict.fromkeys(states, 0)
    i = j = 0
    for row, state in zip(observed, registers, strict=True):
        tick = int(row["tick"])
        require(
            row["status"] == state["status"] == "PASS" and state["tick"] == row["tick"],
            "sampling failure",
        )
        while i + 1 < len(frames) and frames[i + 1]["gt"] <= tick:
            i += 1
        while j < len(q_events) and q_events[j][0] <= tick:
            _, point, bit = q_events[j]
            current[point] = bit
            j += 1
        values = frames[i]["signals"]
        lamps = "".join(str(int(values[k] > 0)) for k in layout["outputs"])
        require(lamps == row["observed"], f"lamp mismatch at {tick} GT")
        require(
            "".join(map(str, current.values())) == state["observed_q"],
            f"state mismatch at {tick} GT",
        )
    return dict(
        top=layout["top"],
        run=run,
        status="PASS",
        samples=len(observed),
        storage_events=expected.total(),
        windows=sum(w["phase"] == "commit" for w in trace["memory"]["windows"]),
        captures=sum(w["phase"] == "capture" for w in trace["memory"]["windows"]),
        final_gt=final,
        offline_warnings=trace["warning_counts"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", nargs="+", type=Path)
    parser.add_argument("--run", default="reloaded")
    options = parser.parse_args()
    for folder in options.projects:
        print(json.dumps(compare(folder, options.run), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
