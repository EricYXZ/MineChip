"""Replay Java input times and compare each forecast activity counter by vector."""

from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
import csv
import json
from pathlib import Path
import re

from rededa.verify import cycle_activity as activity, lvs, redproof
from rededa.verify.device_lab import local

_FIELDS = {
    "rail": "rail_changes",
    "repeater": "repeater_changes",
    "compare": "comparator_changes",
    "subtract": "comparator_changes",
    "torch": "torch_changes",
    "observer": "observer_changes",
    "bulb": "bulb_changes",
}
_COUNTERS = {
    "changes",
    "neighbor_calls",
    "dust_changes",
    "dust_neighbor_calls",
    "max_changes_per_gt",
    *_FIELDS.values(),
}


def require(ok, why):
    if not ok:
        raise ValueError("activity replay: " + why)


def _rows(root, name):
    with local(root, name).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


class _Vectors(activity._Meter):
    def __init__(self, e, devices, horizon, ticks):
        super().__init__(e, devices, 0, horizon)
        self.ticks = ticks
        self.vectors = [Counter() for _ in ticks]

    def _write(self, gt, k, n=1, extra=0):
        i = bisect_right(self.ticks, gt) - 1
        require(i >= 0, "event before first drive")
        row = self.vectors[i]
        before = self.calls
        super()._write(gt, k, n, extra)
        row["changes"] += n
        if k in _FIELDS:
            row[_FIELDS[k]] += n
        row["neighbor_calls"] += self.calls - before
        row["max_changes_per_gt"] = max(row["max_changes_per_gt"], self.by_gt[gt])


def compare(project, run="reloaded"):
    root = Path(project)
    require(re.fullmatch(r"placed|reloaded|repeat_[0-9]+", run), "unrecognized Java trial")
    layout = redproof._read(local(root, "layout.json"))
    require(layout.get("format") == "weave/2", "expected a Weave project")
    report = redproof._read(local(root, "report.json"))["game"]
    require(report["status"] == "PASS" and run in report["runs"], "missing Java trial")
    events = _rows(root, run + "_events.csv")
    ticks = []
    changes = []
    previous = {}
    for row in events:
        if row["kind"] != "DRIVE":
            continue
        word = row["detail"]
        gt = int(row["tick"])
        require(int(row["vector"]) == len(ticks) and set(word) <= set("01"), "invalid drive")
        require(not ticks or gt > ticks[-1], "unordered input events")
        ticks.append(gt)
        for (name, p), v in zip(layout["inputs"].items(), word, strict=True):
            if previous.get(name, "0") != v:
                changes.append((gt, tuple(p), 15 * int(v)))
                previous[name] = v
    require(
        events and events[-1]["kind"] == "COMPLETE" and len(ticks) == report["vectors_per_run"],
        "incomplete trace",
    )
    horizon = int(events[-1]["tick"]) + 1
    e = lvs.Extractor(layout)
    checked = e.extract()
    if layout.get("memories") or layout.get("sram"):
        from rededa.verify.memory_ticks import bind

        bind(e, checked.stats)
    idle = layout.get("idle_state") or layout.get("initial_state") or {}
    levels = activity.settled(e, {}, idle)
    activity.passive_levels(e, levels)
    devices = activity.devices_for(e, levels)
    meter = _Vectors(e, devices, horizon, ticks)
    net = activity.Network(devices, monitor=meter, trace_limit=2, event_limit=10_000_000)
    result = net.run(changes, horizon - 1)
    require(not result["pending"], "incomplete physical propagation")
    # Only after all offline events have run is the measured trace opened.
    actual = _rows(root, run + "_activity.csv")
    require(len(actual) == len(ticks), "missing Java counters")
    for i, (expected, found) in enumerate(zip(meter.vectors, actual, strict=True)):
        require(int(found["vector"]) == i, "unordered Java counters")
        for field in sorted(_COUNTERS):
            require(
                expected[field] == int(found[field]),
                f"{project} vector {i} {field}, forecast {expected[field]} vs Java {found[field]}",
            )
    return dict(
        top=layout["top"],
        run=run,
        status="PASS",
        vectors=len(ticks),
        fields=len(_COUNTERS),
        changes=meter.totals.total(),
        neighbor_calls=meter.calls,
        peak=max(meter.by_gt.values(), default=0),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("projects", nargs="+", type=Path)
    parser.add_argument("--run", default="reloaded")
    args = parser.parse_args()
    for path in args.projects:
        print(json.dumps(compare(path, args.run), ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
