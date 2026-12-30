"""Regenerate, run and audit independent Java vector trials."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path
import re
import uuid

from rededa.export import anvil
from rededa.export.emission import layer
from rededa.verify import qualify
from tools.quiet_host import QuietHost


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def _xyz(point):
    return " ".join(map(str, point))


def source(board):
    """Use the production support order, including an unpowered startup barrier."""
    late = set(board.late)
    blocks = board.blocks

    def order(q):
        raw = blocks[q]
        rank = layer(raw)
        if raw.startswith("redstone_wire"):
            rank = 3
        return rank, -q[1] if raw.startswith("observer") else q[1], q

    first, last = [], []
    for q in sorted(blocks, key=order):
        raw = blocks[q]
        batch = last if q in late or layer(raw) == 6 else first
        batch.append(f"setblock {_xyz(q)} minecraft:{raw}")
    if last:
        first.extend(["# @settle", *last])
    test = [f"wait {board.period_gt}"]
    watch = list(dict.fromkeys([*board.outputs, *board.watches]))
    for kind, points in (("in", board.inputs), ("out", board.outputs), ("watch", watch)):
        test += [f"{kind} {_xyz(q)}" for q in points]
    test += [f"test {a} {b}" for a, b in board.vectors]
    return "\n".join(first) + "\n", "\n".join(test) + "\n"


def prepare(path, board):
    path.mkdir(parents=True, exist_ok=False)
    placement, tests = source(board)
    for name, data in (("place.mcfunction", placement), ("test.txt", tests)):
        (path / name).write_text(data, encoding="ascii", newline="\n")
    low, high = board.bounds
    save(path / "layout.json", dict(top="link_trial", spawn=[-8, 59, -8], low=low, high=high))
    save(path / "lab.json", dict(
        dynamic=True, fast=True, forceChunks=True, quietTicks=14, minTicks=16,
        maxTicks=max(48, 2 * board.period_gt), settleTicks=max(256, 4 * board.period_gt),
        heapMB=1536, lowImpact=True, timeoutSeconds=600, failFast=True,
    ))
    save(path / "fixture.json", dict(**board.geometry, details=board.details, group=board.group,
                                     vectors=len(board.vectors)))


def _csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        yield from csv.DictReader(f)


_READBACK = re.compile(r"(-?\d+), (-?\d+), (-?\d+) Block\{minecraft:([\w]+)\}(\[.+\])?")


def _readback(path, board):
    seen = set()
    for line in path.read_text(encoding="ascii").splitlines():
        hit = _READBACK.fullmatch(line)
        require(hit, "malformed block readback")
        q = tuple(map(int, hit.groups()[:3]))
        require(q in board.blocks and q not in seen, f"extra readback at {q}")
        seen.add(q)
        name, fields = anvil._parse(board.blocks[q])
        kind, actual = anvil._parse(hit[4] + (hit[5] or ""))
        require(name == kind, f"material at {q}: {name} became {kind}")
        # Orientation, reader mode and support are immutable. Installed walls
        # derive their arms/up state from neighbors and change during transport.
        fixed = {"facing", "delay", "half", "mode", "shape", "face", "level", "waterlogged"}
        expected = {**anvil._defaults(name), **fields}
        require(all(expected[k] == actual.get(k) for k in fixed & expected.keys()),
                f"misdirected or altered receiver at {q}: {expected}, {actual}")
    require(seen == board.blocks.keys(), "incomplete physical readback")


def _edges(path, board, timing, first, initial):
    """Measure lamp transitions at their own coordinates and retain any extra edges."""
    last = list(initial)
    edges, extra, max_delay = 0, 0, -1
    counts = [0] * len(last)
    index = 0
    tick = -1
    for event in _csv(path / "events.csv"):
        kind, i = event["kind"], int(event["vector"])
        if i < 0 or not kind.startswith("W") or not kind[1:].isdigit():
            continue
        require(index <= i < len(timing) and tick <= int(event["tick"]),
                "reordered lamp transitions")
        tick = int(event["tick"])
        while index < i:
            require("".join(last) == board.vectors[index][1], f"lost edge at vector {index}")
            index += 1
        j = int(kind[1:])
        if j >= len(last):
            continue
        hit = _READBACK.fullmatch(event["detail"])
        require(hit and tuple(map(int, hit.groups()[:3])) == board.outputs[j]
                and hit[4] == "redstone_lamp", "lamp watch detached from output")
        lit = anvil._parse(hit[4] + hit[5])[1]["lit"]
        bit = str(int(lit == "true"))
        delay = int(event["tick"]) - int(timing[i]["start_tick"])
        require(0 <= delay <= int(timing[i]["elapsed_gt"]), "output outside its vector")
        if bit != last[j]:
            if first <= i < len(board.vectors) - board.group:
                edges += 1
                # Lamps dim four game ticks after losing power.
                max_delay = max(max_delay, delay - (4 if bit == "0" else 0))
                counts[j] += 1
                if bit != board.vectors[i][1][j]:
                    extra += 1
            last[j] = bit
    while index < len(timing):
        require("".join(last) == board.vectors[index][1], f"lost edge at vector {index}")
        index += 1
    expected = sum(a != b for k in range(first, len(board.vectors) - board.group)
                   for a, b in zip(board.vectors[k - 1][1] if k else initial,
                                   board.vectors[k][1], strict=True))
    require("".join(last) == board.vectors[-1][1] and edges == expected + 2 * extra,
            "missing lamp transitions or corrupted watch stream")
    require(edges and min(counts) > 0, "at least one output never switched")
    return dict(output_edges=edges, extra_edge_pairs=extra, observed_delay_rt=max_delay / 2)


def audit(path, board, warmup, *, verify_sources=True):
    """Recover wall time from contiguous drive-to-drive timestamps, including GC.

    A final sentinel cycle allows the last real vector to include its complete
    server tick and harness overhead. Neither the sentinel nor warmup is scored.
    """
    if verify_sources:
        placement, tests = source(board)
        for name, wanted in (("place.mcfunction", placement), ("inspect.mcfunction", placement),
                             ("test.txt", tests)):
            require((path / name).read_text(encoding="ascii") == wanted, f"changed {name}")
    status = qualify.read(path / "status.json")
    n = len(board.vectors)
    first = warmup * board.group
    stop = n - board.group
    cycles = (stop - first) // board.group
    require(cycles > 0 and first >= 0, "empty measurement window")
    require(status["status"] == "PASS" and status["phase"] == "FINISHED"
            and status["errors"] == 0 and status["total_vectors"] == n
            and status["commands_placed"] == status["inspected_positions"] == len(board.blocks)
            and status["chunks"] == board.geometry["chunks"] and status["dynamic"]
            and not status["reload"] and not (path / "failure.txt").exists(),
            "incomplete or non-isolated Java trial")
    _readback(path / "readback.txt", board)
    timing = list(_csv(path / "timing.csv"))
    activity = list(_csv(path / "activity.csv"))
    initial, = _csv(path / "initial.csv")
    require(initial["status"] == "PASS" and initial["inputs"] == "0" * len(board.inputs)
            and initial["observed"] == "0" * len(board.outputs), "wrong startup phase")
    samples = _csv(path / "samples.csv")
    for i, ((drive, expected), sample, t, a) in enumerate(zip(
            board.vectors, samples, timing, activity, strict=True)):
        require(sample["status"] == t["status"] == "PASS"
                and (sample["inputs"], sample["expected"], sample["observed"]) == (
                    drive, expected, expected)
                and int(sample["tick"]) == int(t["sample_tick"])
                and int(t["pending_ticks"]) == 0 and int(t["quiet_gt"]) >= 14
                and int(a["vector"]) == int(t["vector"]) == i
                and int(t["sample_tick"]) - int(t["start_tick"]) == int(t["elapsed_gt"])
                and int(t["changes"]) == int(a["changes"]), f"invalid sample {i}")
    edges = _edges(path, board, timing, first, initial["observed"])
    # The vector activity file counts synchronous lever operations as well as
    # scheduled block ticks. Match both against the raw per-GT meter.
    start_ns = end_ns = last_ns = None
    current = 0
    total, peak, peak_neighbors = 0, 0, 0
    prev_gt = int(timing[0]["start_tick"]) - 1
    counters = [0, 0, 0]
    for row in _csv(path / "wallclock.csv"):
        i, gt, ns = (int(row[key]) for key in ("segment", "gt", "start_ns"))
        require(gt == prev_gt + 1 and i == current and row["mode"] == "vectors"
                and (last_ns is None or ns > last_ns) and int(row["chunks"]) == status["chunks"],
                "truncated, reordered or mixed wallclock trace")
        prev_gt, last_ns = gt, ns
        changes, calls = int(row["changes"]), int(row["neighbor_calls"])
        require(min(changes, calls, int(row["tick_ns"])) >= 0, "negative telemetry")
        counters[0] += changes
        counters[1] += calls
        counters[2] = max(counters[2], changes)
        if first <= i < stop:
            if start_ns is None:
                start_ns = ns
            total += calls
            peak = max(peak, changes)
            peak_neighbors = max(peak_neighbors, calls)
        elif i == stop and end_ns is None:
            end_ns = ns
        if gt == int(timing[i]["sample_tick"]):
            require(counters == [int(activity[i][key]) for key in
                    ("changes", "neighbor_calls", "max_changes_per_gt")],
                    f"counter mismatch at vector {i}")
            current += 1
            counters = [0, 0, 0]
    require(current == n and end_ns and start_ns and end_ns > start_ns, "incomplete wallclock")
    ticks = int(timing[stop]["start_tick"]) - int(timing[first]["start_tick"])
    elapsed = end_ns - start_ns
    return dict(**edges, cycles=cycles, warmup=warmup, ticks=ticks, elapsed_ns=elapsed,
                neighbor_calls=total, calls_per_cycle=total / cycles, peak_per_gt=peak,
                peak_neighbors_per_gt=peak_neighbors, gt_per_s=ticks * 1e9 / elapsed,
                hz=cycles * 1e9 / elapsed, gt_per_cycle=ticks / cycles,
                hashes={name: digest(path / name) for name in (
                    "lab.json", "status.json", "inspect.mcfunction", "test.txt", "initial.csv",
                    "samples.csv", "timing.csv", "events.csv", "activity.csv", "wallclock.csv",
                    "readback.txt",
                )})


def measure(folder: Path, board, label, warmup):
    name = f"w3_{folder.parent.name}_{label}_{uuid.uuid4().hex[:10]}"
    with QuietHost() as host:
        path = qualify.run_lab(folder, name)
    save(folder.parent / f"{path.name}.host.json", host)
    record = audit(path, board, warmup)
    record.update(take=path.name, host=host, label=label, board=label[-1])
    save(folder.parent / f"{path.name}.json", record)
    return record
