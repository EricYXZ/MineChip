"""Reconcile the three chip crossovers with the original Java RUN counters.

Every recorded GT contributes activity, including the last one in each
segment. Only adjacent start timestamps within a segment define elapsed
intervals. A second distribution over every tick_ns is labelled separately.
The arithmetic target is a sensitivity calculation. It predicts no speedup
and never changes a decision made by the archived measurement protocol.
"""

from __future__ import annotations

import argparse
from collections import Counter
import csv
from heapq import heappush, heapreplace
from pathlib import Path

from tools.quiet_host import clean_record
from tools.weave3_micro.meter import digest, require
from . import chip_lab, joint_receipt, lab_io as io


FORMAT = "minechip/hybrid-run-budget-1"
TARGET_HZ = 7.5
WALL = ("gt,segment,mode,start_ns,tick_ns,chunks,block_entities,changes,neighbor_calls,"
        "rail_changes,dust_changes,dust_neighbor_calls,block_entity_changes").split(",")
ACTIVITY = ("vector,until_last_change_gt,changes,dust_changes,repeater_changes,"
            "comparator_changes,torch_changes,rail_changes,observer_changes,bulb_changes,"
            "neighbor_calls,dust_neighbor_calls,max_changes_per_gt,server_cpu_ns").split(",")
TRACE = ("edge,segment,rise_gt,fall_gt,period_gt,high_gt,low_gt,sample_gt,run,clock,root,"
         "inputs,expected_q,observed_q,expected,observed,status").split(",")
COUNTERS = ("changes", "neighbor_calls", "rail_changes", "dust_changes", "dust_neighbor_calls")
DATA = ("wallclock.csv", "activity.csv", "run-trace.csv", "status.json", "osc.json")


def _records(path, columns):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        require(next(rows, []) == columns, f"ambiguous or changed {path.name} schema")
        for row in rows:
            require(len(row) == len(columns), f"incomplete {path.name} row")
            yield row


class _Distribution:
    """A streaming exact top ceil(n/100) by calls, oldest interval wins ties."""

    def __init__(self, expected):
        require(type(expected) is int and expected > 0, "invalid distribution size")
        self.expected = expected
        self.limit = (expected + 99) // 100
        self.gt = self.time = self.calls = self.changes = self.peak = self.peak_calls = 0
        self.zero_gt = self.zero_ns = self.zero_calls = 0
        self.quiet_gt = self.quiet_ns = 0
        self.top = []

    def add(self, ns, changes, calls, tail=False):
        self.gt += 1
        self.time += ns
        self.calls += calls
        self.changes += changes
        if changes > self.peak:
            self.peak = changes
        if calls > self.peak_calls:
            self.peak_calls = calls
        if changes == 0:
            self.zero_gt += 1
            self.zero_ns += ns
            self.zero_calls += calls
            if calls == 0:
                self.quiet_gt += 1
                self.quiet_ns += ns
        if len(self.top) < self.limit:
            heappush(self.top, (calls, -self.gt, ns, changes, tail))
        elif calls > self.top[0][0]:
            heapreplace(self.top, (calls, -self.gt, ns, changes, tail))

    def finish(self, field):
        require(self.gt == self.expected and self.time > 0, "missing or surplus GT in distribution")

        def band(gt, ns, calls):
            return dict(gt=gt, gt_fraction=gt / self.gt, **{field: ns}, time_fraction=ns / self.time,
                        neighbor_calls=calls, calls_fraction=calls / self.calls if self.calls else None)

        high = band(self.limit, sum(x[2] for x in self.top), sum(x[0] for x in self.top))
        high.update(min_calls=self.top[0][0], changes=sum(x[3] for x in self.top),
                    terminal_rows=sum(x[4] for x in self.top))
        return dict(gt=self.gt, **{field: self.time}, neighbor_calls=self.calls, changes=self.changes,
                    peak_changes=self.peak, peak_calls=self.peak_calls,
                    zero_changes=band(self.zero_gt, self.zero_ns, self.zero_calls),
                    zero_changes_and_calls=band(self.quiet_gt, self.quiet_ns, 0),
                    top_one_percent_by_calls=high)


def _target(ticks, elapsed_ns, period):
    """The largest admissible integer period uses exact integer division."""
    require(min(ticks, elapsed_ns, period) > 0 and period % 4 == 0,
            "invalid RUN duration or ring period")
    observed = ticks * 1e9 / elapsed_ns
    numerator, denominator = TARGET_HZ.as_integer_ratio()
    ceiling = (denominator * 10**9 * ticks) // (numerator * elapsed_ns)
    return dict(observed_gt_per_s=observed, observed_hz=observed / period, period_gt=period,
                target_hz=TARGET_HZ, required_gt_per_s=TARGET_HZ * period,
                max_period_gt=ceiling, max_ring_period_gt=ceiling // 4 * 4)


def _activity(path):
    records = [dict(zip(ACTIVITY, map(int, record), strict=True))
               for record in _records(path, ACTIVITY)]
    require(len(records) == 2 and all(r["vector"] == i and all(
        v >= (-1 if k == "until_last_change_gt" else 0) for k, v in r.items())
        for i, r in enumerate(records)), "invalid segment activity table")
    return records


def _scan(folder, row, *, pool=None, limit=250_000):
    """Separate closed start-to-start intervals from every recorded server tick."""
    ticks = row["ticks"]
    require(20 <= ticks and ticks + 2 < limit <= 1_000_000, "truncated or invalid sprint")
    detail = _activity(folder / "activity.csv")
    timed, complete = _Distribution(ticks), _Distribution(ticks + 2)
    segments, prev = [], None
    elapsed = entity_changes = 0
    for fields in _records(folder / "wallclock.csv", WALL):
        gt, part = int(fields[0]), int(fields[1])
        start, ns, chunks, entities, changes, calls, rail, dust, dust_calls, be = map(int, fields[3:])
        require(fields[2] == "oscillator" and chunks == row["chunks"] and ns > 0
                and min(gt, start, entities, changes, calls, rail, dust, dust_calls, be) >= 0,
                "negative or mismatched Java counters")
        if prev is not None:
            require(gt > prev[0] and start > prev[1], "unordered sprint timestamps")
        if part == len(segments):
            require(part < 2, "extra RUN segment")
            seg = dict(first_gt=gt, first_start_ns=start, peak_changes=0,
                       until_last_change_gt=-1, **dict.fromkeys(COUNTERS, 0))
            segments.append(seg)
        else:
            require(part >= 0 and part == len(segments) - 1 and gt == prev[0] + 1,
                    "GT gap, repeated segment or missing first segment")
            # A change at GT t belongs to [start(t), start(t+1)). Neither
            # pause duration nor the tail's tick_ns may extend this window.
            delta = start - prev[1]
            elapsed += delta
            timed.add(delta, prev[3], prev[4])
            if pool:
                pool[0].add(delta, prev[3], prev[4])
        seg["changes"] += changes
        seg["neighbor_calls"] += calls
        seg["rail_changes"] += rail
        seg["dust_changes"] += dust
        seg["dust_neighbor_calls"] += dust_calls
        if changes:
            seg["until_last_change_gt"] = gt - seg["first_gt"]
        if changes > seg["peak_changes"]:
            seg["peak_changes"] = changes
        entity_changes += be
        # Only one row of lookahead is needed to mark both terminal GTs.
        if prev is not None:
            tail = part != prev[5]
            _complete_tick(complete, pool, segments[prev[5]], prev, tail)
        prev = gt, start, ns, changes, calls, part
    require(len(segments) == 2, "missing RUN segment")
    _complete_tick(complete, pool, segments[-1], prev, True)
    for i, (seg, record) in enumerate(zip(segments, detail, strict=True)):
        tail = seg["tail"]
        seg["ticks"] = tail["gt"] - seg["first_gt"]
        seg["elapsed_ns"] = tail["start_ns"] - seg["first_start_ns"]
        require(seg["ticks"] > 0 and all(seg[k] == record[k] for k in COUNTERS)
                and seg["peak_changes"] == record["max_changes_per_gt"]
                and seg["until_last_change_gt"] == record["until_last_change_gt"],
                f"activity disagrees with complete segment {i}")
        seg["device_changes"] = {k: v for k, v in record.items() if k.endswith("_changes")}
        seg["server_cpu_ns"] = record["server_cpu_ns"]
    require(sum(s["ticks"] for s in segments) == timed.gt == ticks
            and sum(s["elapsed_ns"] for s in segments) == elapsed == row["elapsed_ns"]
            and complete.calls == row["neighbor_calls"] and complete.changes == row["changes"]
            and complete.peak == row["peak"] and row["segments"] == 2 and row["mode"] == "oscillator"
            and all(sum(s["tail"][k] for s in segments) == n for k, n in (
                ("neighbor_calls", complete.calls - timed.calls), ("changes", complete.changes - timed.changes))),
            "RUN duration, totals, endpoints or peak differ from the archived receipt")
    return dict(segments=segments, timed=timed.finish("elapsed_ns"), complete=complete.finish("tick_ns"),
                block_entity_changes=entity_changes)


def _complete_tick(complete, pool, seg, point, tail):
    gt, start, ns, changes, calls, _ = point
    complete.add(ns, changes, calls, tail)
    if pool:
        pool[1].add(ns, changes, calls, tail)
    if tail:
        seg["tail"] = dict(gt=gt, start_ns=start, tick_ns=ns, changes=changes, neighbor_calls=calls)


def _edges(folder, spec, segments):
    """Read the qualified Q and output samples and recover both physical periods."""
    period, split, expected = spec["period_gt"], spec["pauseAfter"], spec["expected"]
    require(len(expected) == 2 * split and split >= 2 and period == 4 * spec["half_rt"]
            and 0 < spec["sampleDelay"] < period,
            "incorrect pause or ring period")
    previous = None
    exposure = []
    for i, values in enumerate(_records(folder / "run-trace.csv", TRACE)):
        require(i < len(expected), "extra sampled edge")
        data = dict(zip(TRACE, values, strict=True))
        rise, fall, sample = (int(data[k]) for k in ("rise_gt", "fall_gt", "sample_gt"))
        new = i in (0, split)
        seg = segments[int(i >= split)]
        require(int(data["edge"]) == i and data["status"] == "PASS"
                and data["segment"] == ("run" if i < split else "resume")
                and data["observed_q"] == data["expected_q"] == expected[i]["q"]
                and data["observed"] == data["expected"] == expected[i]["out"]
                and data["inputs"] == spec["inputs"]
                and data["clock"] == "0" and data["root"] == str(int(sample < fall))
                and data["run"] == str(int(sample < fall or i + 1 not in (split, len(expected))))
                and fall - rise == int(data["high_gt"]) == period // 2
                and sample - rise == spec["sampleDelay"]
                and (previous is None or rise > max(previous[1:]))
                and seg["first_gt"] <= rise <= seg["tail"]["gt"],
                "unexpected sampled edge, span, Q or output")
        if new:
            require(not data["period_gt"] and not data["low_gt"], "pause counted as a period")
            seg["first_rise_gt"] = rise
        else:
            require(rise - previous[0] == int(data["period_gt"]) == period
                    and rise - previous[1] == int(data["low_gt"]) == period // 2,
                    "observed RUN period changed")
        seg["last_rise_gt"] = rise
        previous = rise, fall, sample
        exposure.append((data["inputs"], data["observed_q"], data["observed"]))
    require(len(exposure) == len(expected), "missing sampled edge")
    return io.sha(exposure)


def _take(folder, row, head, pool):
    raw, label = folder / "raw", row["board"]
    for name in ("raw.json", "host.json", "launch.json"):
        require(digest(folder / name) == row["files"][name], f"changed {name}")
    listing, host, launch = (io.read(folder / n) for n in ("raw.json", "host.json", "launch.json"))
    require(launch == {k: row[k] for k in ("take", "board", "source_sha256")}
            and all(host[k] == row[k] for k in ("take", "start_utc", "end_utc"))
            and clean_record(host) is row["clean"]
            and row["source_sha256"] == head["world_sha256"][label], "launch, source or host mismatch")
    hashes = {name: digest(raw / name) for name in DATA}
    require(all(hashes[k] == listing["files"][k] == listing["source_sha256"][k] for k in DATA)
            and hashes["wallclock.csv"] == row["sha256"]
            and hashes["activity.csv"] == row["activity_sha256"], "changed raw telemetry")
    spec, status = io.read(raw / "osc.json"), io.read(raw / "status.json")
    require(io.read(folder.parent.parent / f"run-{label}.json") == spec
            and status["status"] == "PASS" and status["fast"] and status["errors"] == 0
            and status["qualified_edges"] == row["edges"] == len(spec["expected"]) == head["edges"]
            and status["chunks"] == row["chunks"] == head["boards"][label]["chunks"]
            and status["min_period_gt"] == status["max_period_gt"] == spec["period_gt"]
            == row["period_gt"] == head["boards"][label]["period_gt"]
            and spec["pauseAfter"] == head["split"] and status["paused_hold_gt"] >= row["period_gt"],
            "qualified Java exposure or readout plan changed")
    result = _scan(raw, row, pool=pool, limit=spec.get("sprintLimit", 250_000))
    workload = _edges(raw, spec, result["segments"])
    budget = _target(row["ticks"], row["elapsed_ns"], row["period_gt"])
    require(budget["observed_hz"] == row["measured_hz"]
            and budget["observed_gt_per_s"] == row["measured_tps"], "incorrect recorded rate")
    return dict(take=row["take"], board=label, clean=row["clean"], workload_sha256=workload,
                raw_sha256=row["files"]["raw.json"], files=hashes, edges=row["edges"],
                period_samples=row["edges"] - 2, target=budget, **result)


def _groups(folder, head, result):
    """Bind the complete first-valid order history, independently of the score."""
    require(head["game"] == "Java 26.4" and head["base"] == io.BASE
            and head["orders"] == list(chip_lab.ORDERS) and head["max_jitter"] == "1/10"
            and type(head["max_attempts"]) is int and 1 <= head["max_attempts"] <= 999
            and digest(folder / "header.json") == result["header_sha256"]
            and all(digest(folder / f"run-{k}.json") == head["plans_sha256"][k] for k in "AB"),
            "changed protocol, header or RUN plan")
    position, attempt = 0, 1
    groups = []
    for saved in result["groups"]:
        require(position < len(chip_lab.ORDERS) and attempt <= head["max_attempts"],
                "surplus group or attempts exhausted")
        order = chip_lab.ORDERS[position]
        name = f"{order}-{attempt:03d}"
        group = dict(id=name, **chip_lab.group(order, saved["runs"]))
        require(io.sha(group) == io.sha(saved) == io.sha(io.read(folder / name / "result.json"))
                and {p.name for p in (folder / name).iterdir() if p.is_dir()}
                == {f"{i}{key}" for i, key in enumerate(order)}, "different group or omitted JVM")
        groups.append(group)
        if group["valid"]:
            position, attempt = position + 1, 1
        else:
            attempt += 1
    require(position == 2 and {p.name for p in folder.iterdir() if p.is_dir()}
            == {"A", "B", *(g["id"] for g in groups)}, "missing or unreported attempt")
    rebuilt = chip_lab.aggregate(head, groups)
    require(all(result[k] == v for k, v in rebuilt.items()), "changed classification or summary")
    return groups


def _side(rows, pool, metrics):
    timed, complete = pool[0].finish("elapsed_ns"), pool[1].finish("tick_ns")
    counts = Counter()
    for r in rows:
        for seg in r["segments"]:
            counts.update(seg["device_changes"])
    edges = sum(r["edges"] for r in rows)
    target = _target(timed["gt"], timed["elapsed_ns"], metrics["period_gt"])
    require(len(rows) == 4 and edges == metrics["edges"]
            and timed["elapsed_ns"] == metrics["elapsed_ns"] and timed["gt"] == metrics["ticks"]
            and target["observed_gt_per_s"] == metrics["gt_per_s"]
            and target["observed_hz"] == metrics["hz"]
            and complete["neighbor_calls"] / edges == metrics["calls_per_cycle"]
            and complete["changes"] / edges == metrics["changes_per_cycle"]
            and complete["peak_changes"] == metrics["peak_per_gt"],
            "valid takes disagree with chip_lab totals")
    return dict(takes=[r["take"] for r in rows], edges=edges, period_samples=edges - 2 * len(rows),
                timed=timed, complete=complete, target=target,
                server_cpu_ns=sum(s["server_cpu_ns"] for r in rows for s in r["segments"]),
                terminal_rows=complete["gt"] - timed["gt"],
                terminal_neighbor_calls=complete["neighbor_calls"] - timed["neighbor_calls"],
                terminal_changes=complete["changes"] - timed["changes"],
                block_entity_changes=sum(r["block_entity_changes"] for r in rows),
                device_changes=dict(counts), device_changes_per_edge={k: v / edges for k, v in counts.items()})


def _inspect(folder, head, result):
    groups = _groups(folder, head, result)
    selected = [r for g in groups if g["valid"] for r in g["runs"]]
    require(len(selected) == 8, "missing scored launch")
    pools, clean = {}, {"A": [], "B": []}
    for key in clean:
        ticks = sum(r["ticks"] for r in selected if r["board"] == key)
        pools[key] = _Distribution(ticks), _Distribution(ticks + 8)
    details, workloads = [], set()
    for group in groups:
        runs = []
        for i, r in enumerate(group["runs"]):
            label = r["board"]
            path = folder / group["id"] / f"{i}{label}"
            run = _take(path, r, head, pools[label] if group["valid"] else None)
            workloads.add(run["workload_sha256"])
            if group["valid"]:
                clean[label].append(run)
            runs.append(run)
        details.append(dict(id=group["id"], valid=group["valid"], order=group["order"],
                            jitter=group["jitter"], runs=runs))
    require(len(workloads) == 1, "changed logical workload across JVMs")
    sides = {k: _side(clean[k], pools[k], result["metrics"][k]) for k in clean}
    before, after = (sides[k]["device_changes_per_edge"] for k in "AB")
    delta = {k: after[k] - before[k] for k in before}
    return dict(input_sha256=digest(folder / "result.json"), header_sha256=result["header_sha256"],
                classification=result["status"], mode=head["mode"], workload_sha256=workloads.pop(),
                scored_jvms=len(selected), invalid_jvms=4 * len(groups) - len(selected),
                groups=details, sides=sides, device_changes_per_edge_b_minus_a=delta)


def run(reference, packaging, finished):
    """Accept explicit directories. A revised package may share an earlier bare run."""
    paths = dict(reference=Path(reference), packaging=Path(packaging), finished=Path(finished))
    heads = {k: io.read(p / "header.json") for k, p in paths.items()}
    records = {k: io.read(p / "result.json") for k, p in paths.items()}
    joint_receipt._independent_runs(heads, records, full=False)
    comparisons = {k: _inspect(p, heads[k], records[k]) for k, p in paths.items()}
    require(len({v["workload_sha256"] for v in comparisons.values()}) == 1,
            "the three comparisons did not execute the same workload")
    return dict(format=FORMAT, base=io.BASE, scored=False, target_hz=TARGET_HZ,
                comparisons=comparisons, scored_jvms=sum(r["scored_jvms"] for r in comparisons.values()),
                invalid_jvms=sum(r["invalid_jvms"] for r in comparisons.values()),
                scope=[
                    "All invalid groups are replayed. Each pooled side uses its four valid JVMs only.",
                    "Timed intervals use differences of adjacent starts within one RUN segment.",
                    "Complete activity includes each segment tail. tick_ns is the recorded server work time.",
                    "The top 1% uses ceil(GT/100) by neighbor calls and breaks ties in recording order.",
                    "Zero changes can include neighbor calls. No interval is credited as removable work.",
                    "Per-device counts come from full activity segments. Calls have no per-device attribution.",
                    "The target holds either period or GT/s fixed. It is not a measured alternative design.",
                ])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("reference", "packaging", "finished"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    report = run(args.reference, args.packaging, args.finished)
    io.freeze(args.out, report, args.replay)
    for tag, trial in report["comparisons"].items():
        print(tag, trial["classification"], trial["invalid_jvms"], "invalid JVMs")
        for key, side in trial["sides"].items():
            t, window = side["target"], side["timed"]
            top = window["top_one_percent_by_calls"]
            print(key, f'{t["observed_hz"]:.5f} Hz', f'{t["observed_gt_per_s"]:.3f} GT/s',
                  f'zero-change time {window["zero_changes"]["time_fraction"]:.2%}',
                  f'top GTs {top["neighbor_calls"]} calls in {top["elapsed_ns"]} ns',
                  f'target {t["required_gt_per_s"]} GT/s or <= {t["max_ring_period_gt"]} GT/ring')


if __name__ == "__main__":
    main()
