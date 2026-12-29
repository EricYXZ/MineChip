"""Collect and fit relative Java 26.4 redstone work costs from genuine sprint trials.

A run must finish with native PASS. Activity totals must reconcile exactly with
the independent per-vector counters before any samples are used.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import statistics
import uuid


def fixture(folder, lanes):
    """A reproducible bank of strongly driven, isolated real vanilla components."""
    if lanes not in (1, 8, 32):
        raise ValueError("use the 1, 8 or 32 lane fixture")
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    blocks = []
    inputs = []
    outputs = []
    tech = (
        "repeater[facing=west]",
        "comparator[facing=west]",
        "powered_rail[shape=east_west]",
        "redstone_wire[east=side,west=side]",
    )

    def place(x, y, z, kind):
        blocks.append(f"setblock {x} {y} {z} minecraft:{kind}")

    for i in range(4 * lanes):
        z = 4 * i
        inputs.append(f"in 0 70 {z}")
        outputs.append(f"out 1 70 {z + 1}")
        place(1, 70, z, "stone")
        for x in range(2, 11):
            place(x, 69, z, "stone")
        place(0, 70, z, "lever[face=wall,facing=west]")
        place(1, 70, z + 1, "redstone_lamp")
        # Vary entity density independently of the number of occupied chunks.
        width = {1: 9, 8: 3, 32: 7}[lanes] if i % 4 == 1 else 9
        for x in range(2, 2 + width):
            place(x, 70, z, tech[i % 4])
    tests = ["wait 48", *inputs, *outputs]
    patterns = [0, 15, 0, 1, 0, 2, 0, 4, 0, 8, 0, 3, 5, 10, 12, 15, 0]
    for _ in range(6):
        for pattern in patterns:
            bits = "".join(str((pattern >> i) & 1) for i in range(4)) * lanes
            tests.append(f"test {bits} {bits}")
    config = dict(
        fast=True,
        dynamic=False,
        forceChunks=True,
        keepChunks=False,
        requireZero=True,
        maxTicks=48,
        settleTicks=512,
        quietTicks=14,
        minTicks=16,
        failFast=True,
        heapMB=2200,
        timeoutSeconds=900,
    )
    for file, lines in (("place.mcfunction", blocks), ("test.txt", tests)):
        (folder / file).write_bytes(("\n".join(lines) + "\n").encode())
    (folder / "lab.json").write_bytes((json.dumps(config, indent=2) + "\n").encode())
    layout = dict(top=f"calibration_{lanes}", low=[0, 69, 0], spawn=[-4, 71, 0], yaw=-90)
    (folder / "layout.json").write_bytes((json.dumps(layout, indent=2) + "\n").encode())
    return folder


def capture(lanes):
    """Explicitly requested isolated calibration worlds, separate from all player saves."""
    from minechip.paths import ROOT
    from rededa.verify import qualify

    for scale in lanes:
        take = f"wallclock_{scale}_" + uuid.uuid4().hex[:8]
        folder = fixture(ROOT / "build" / "calibration" / take, scale)
        destination = qualify.run_lab(folder, take)
        print(destination / "wallclock.csv", flush=True)


COUNTS = (
    "changes",
    "neighbor_calls",
    "rail_changes",
    "dust_changes",
    "dust_neighbor_calls",
    "block_entity_changes",
)
WEIGHTS = (
    "change_ns",
    "neighbor_ns",
    "rail_ns",
    "dust_ns",
    "dust_neighbor_ns",
    "block_entity_change_ns",
)
BASE = ("base_ns_per_gt", "chunk_ns_per_gt", "block_entity_ns_per_gt")
MODEL = "java26.4-lab-v1"
ROWS = ("gt", "segment", "mode", "start_ns", "tick_ns", "chunks", "block_entities", *COUNTS)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def table(folder, name):
    with (folder / name).open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def collect(folder):
    """Read a signed-off sprint, keeping a reproducible compact set of sufficient statistics."""
    from collections import defaultdict

    folder = Path(folder)
    status = json.loads((folder / "status.json").read_bytes())
    require(
        status["status"] == "PASS"
        and status["phase"] == "FINISHED"
        and not status["build_only"]
        and not status["errors"],
        "calibration requires a completed PASS trial",
    )
    activity = table(folder, "activity.csv")
    mode = "oscillator" if status.get("osc") else "vectors"
    timing = table(folder, "timing.csv")
    require(
        activity and [int(r["vector"]) for r in activity] == list(range(len(activity))),
        "missing or duplicated activity segments",
    )
    if mode == "vectors":
        require(len(activity) == len(timing) == status["total_vectors"], "incomplete vector trace")
    else:
        require(
            status["root_rises"] == status["qualified_edges"] and len(activity) == 2,
            "oscillator segments incomplete",
        )
    sums = [[0] * len(COUNTS) for _ in activity]
    bounds = [[] for _ in activity]
    peak = [0] * len(activity)
    previous = -1
    prev_time = -1
    prev_segment = -1
    entities = None
    groups = defaultdict(list)
    with (folder / "wallclock.csv").open(encoding="utf8", newline="") as f:
        reader = csv.DictReader(f)
        require(tuple(reader.fieldnames or ()) == ROWS, "unknown clock probe version")
        for index, r in enumerate(reader):
            segment = int(r["segment"])
            gt, t, ns = map(int, (r["gt"], r["start_ns"], r["tick_ns"]))
            be = int(r["block_entities"])
            if entities is None:
                entities = be
            require(
                r["mode"] == mode
                and int(r["chunks"]) == status["chunks"]
                and entities == be >= 0
                and 0 <= segment < len(activity)
                and 0 <= segment - prev_segment <= 1,
                "inconsistent probe mode, segment or geometry",
            )
            require(
                t > prev_time
                and ns > 0
                and gt > previous
                and (
                    index == 0
                    or (segment != prev_segment and mode == "oscillator")
                    or gt == previous + 1
                ),
                "clock trace gap or non-monotone time",
            )
            previous, prev_time, prev_segment = gt, t, segment
            if not bounds[segment]:
                bounds[segment] = [gt, t, gt, t]
            else:
                bounds[segment][2:] = [gt, t]
            values = tuple(int(r[k]) for k in COUNTS)
            require(
                min(values) >= 0
                and values[0] >= values[2] + values[3] + values[5]
                and values[1] >= values[4],
                "invalid GT counts",
            )
            for j, v in enumerate(values):
                sums[segment][j] += v
            peak[segment] = max(peak[segment], values[0])
            # Exclude the first warm-up interval from the regression only.
            # Sustained sprint measurements retain all GT, including stalls.
            if index >= 256:
                groups[values].append(ns)
    for i, (a, b) in enumerate(zip(activity, bounds, strict=True)):
        require(b and b[0] < b[2], "empty or truncated segment")
        for j, k in enumerate(COUNTS[:-1]):
            require(sums[i][j] == int(a[k]), f"segment {i}: {k} differ from independent counters")
        if mode == "vectors":
            require(
                peak[i] == int(a["max_changes_per_gt"])
                and (b[0], b[2]) == (int(timing[i]["start_tick"]), int(timing[i]["sample_tick"]))
                and timing[i]["status"] == "PASS"
                and int(timing[i]["pending_ticks"]) == 0,
                f"segment {i}: mismatched active window",
            )
    # A paused interval is not part of either free-running clock segment.
    ranges = bounds if mode == "oscillator" else [[*bounds[0][:2], *bounds[-1][2:]]]
    elapsed = sum(b[3] - b[1] for b in ranges)
    ticks = sum(b[2] - b[0] for b in ranges)
    require(ticks >= 512 and groups.get((0,) * len(COUNTS)), "insufficient sprint or idle coverage")
    files = (
        "wallclock.csv",
        "activity.csv",
        "status.json",
        "timing.csv",
        "test.txt",
        "inspect.mcfunction",
    )
    summary = dict(
        take=folder.name,
        mode=mode,
        blocks=status["inspected_positions"],
        chunks=status["chunks"],
        block_entities=entities,
        segments=len(activity),
        ranges=ranges,
        elapsed_ns=elapsed,
        elapsed_gt=ticks,
        r_max_gt_s=round(ticks * 1e9 / elapsed, 6),
        measured_mspt=round(elapsed / ticks / 1e6, 9),
        peak_per_gt=max(peak),
        totals=dict(zip(COUNTS, map(sum, zip(*sums, strict=True)), strict=True)),
        sha256={name: digest(folder / name) for name in files},
    )
    if mode == "oscillator":
        summary.update(
            period_gt=status["max_period_gt"],
            measured_hz=round(ticks * 1e9 / elapsed / status["max_period_gt"], 6),
        )
    # One row per exact event-count tuple. Capping weight, rather than
    # truncating measured GT times, keeps a single repeated fixture from dominating.
    summary["groups"] = [
        [*key, len(times), statistics.median(times)] for key, times in sorted(groups.items())
    ]
    return summary


def check_run(r):
    """Verify the compact table without trusting any derived throughput figures."""
    ticks = sum(b[2] - b[0] for b in r["ranges"])
    elapsed = sum(b[3] - b[1] for b in r["ranges"])
    require(
        elapsed == r["elapsed_ns"]
        and ticks == r["elapsed_gt"]
        and ticks >= 512
        and round(ticks * 1e9 / elapsed, 6) == r["r_max_gt_s"]
        and round(elapsed / ticks / 1e6, 9) == r["measured_mspt"],
        "invalid sprint measurement",
    )
    require(
        sum(row[-2] for row in r["groups"]) + 256 == ticks + len(r["ranges"]),
        "incomplete GT medians",
    )
    for row in r["groups"]:
        require(
            len(row) == len(COUNTS) + 2 and min(row) >= 0 and row[-1] > 0 and row[-2] > 0,
            "invalid cost observation",
        )
    require(
        r["chunks"] > 0 and r["block_entities"] >= 0 and r["blocks"] >= r["block_entities"],
        "invalid circuit size",
    )


def _nonnegative(rows, features):
    """Solve the small nonnegative regression by enumerating active constraints."""
    import numpy as np

    x = np.array([v for v, y, w in rows], dtype=float)
    y = np.array([y for v, y, w in rows], dtype=float)
    weights = np.sqrt([w for v, y, w in rows])
    require(np.linalg.matrix_rank(x) == features, "missing independent feature coverage")
    # Normalization removes dependence of regularization on the choice of units.
    a = x * weights[:, None]
    norm = np.linalg.norm(a, axis=0)
    a = a / norm
    b = y * weights
    gram = a.T @ a
    gram += np.eye(features) * 0.015
    target = a.T @ b
    best = np.zeros(features)
    cost = 0
    for mask in range(1, 1 << features):
        cols = [i for i in range(features) if (mask >> i) & 1]
        value = np.linalg.solve(gram[np.ix_(cols, cols)], target[cols])
        if min(value) < 0:
            continue
        score = -float(value @ target[cols])
        if score < cost:
            best[:] = 0
            best[cols] = value
            cost = score
    return [round(float(v), 6) for v in best / norm]


def fit(runs):
    require(
        len(runs) >= 3 and len({r["blocks"] for r in runs}) >= 3,
        "measure at least three distinct circuit sizes",
    )
    require(len({r["sha256"]["wallclock.csv"] for r in runs}) == len(runs), "duplicate run")
    baseline = []
    active = []
    for r in runs:
        check_run(r)
        idle = next(row[-1] for row in r["groups"] if not any(row[:-2]))
        baseline.append(([1, r["chunks"], r["block_entities"]], idle, 1))
        for row in r["groups"]:
            features = row[:-2]
            count, median = row[-2:]
            if any(features) and count >= 3:
                active.append((features, max(0, median - idle), min(20, count)))
    static = _nonnegative(baseline, 3)
    dynamic = _nonnegative(active, len(COUNTS))
    require(static[0] > 0 and sum(dynamic) > 0, "invalid measured workload")
    return dict(
        model=MODEL, version=1, **dict(zip((*BASE, *WEIGHTS), [*static, *dynamic], strict=True))
    )


def encoded(value):
    return (
        json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()


def raw_capture(path, runs, folders=None):
    """Store CSV/JSON measurements. Regenerate the fixture separately during replay."""
    import re
    import tempfile
    import zipfile

    allowed = {
        "wallclock.csv",
        "activity.csv",
        "timing.csv",
        "status.json",
    }
    for record in runs:
        require(
            re.fullmatch(r"[a-zA-Z0-9_-]+", record["take"])
            and set(record["sha256"]) == allowed | {"inspect.mcfunction", "test.txt"},
            "invalid archive member",
        )
    if folders is not None:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for r, folder in zip(runs, folders, strict=True):
                for name in sorted(allowed):
                    data = (Path(folder) / name).read_bytes()
                    require(
                        hashlib.sha256(data).hexdigest() == r["sha256"][name],
                        "changed capture input",
                    )
                    z.writestr(
                        zipfile.ZipInfo(r["take"] + "/" + name),
                        data,
                        compress_type=zipfile.ZIP_DEFLATED,
                        compresslevel=9,
                    )
    with zipfile.ZipFile(path) as z, tempfile.TemporaryDirectory(prefix="minechip-clock-") as temp:
        require(
            len(z.namelist()) == len(allowed) * len(runs)
            and len(set(z.namelist())) == len(z.namelist())
            and sum(i.file_size for i in z.infolist()) <= 64 * 1024**2,
            "invalid capture archive",
        )
        for r in runs:
            folder = Path(temp) / r["take"]
            fixture(folder, r["chunks"])
            (folder / "place.mcfunction").rename(folder / "inspect.mcfunction")
            for name in allowed:
                data = z.read(r["take"] + "/" + name)
                require(
                    hashlib.sha256(data).hexdigest() == r["sha256"][name], "capture hash mismatch"
                )
                (folder / name).write_bytes(data)
            require(collect(folder) == r, "capture summary differs from raw trace")


def write(folders, out, *, evidence=None, archive=None):
    out = Path(out)
    evidence = Path(evidence) if evidence else out.with_suffix(".samples.json")
    runs = [collect(p) for p in folders]
    model = fit(runs)
    compact = dict(
        format="minechip/wallclock-samples-1",
        engine="Java 26.4",
        warmup_gt=256,
        groups=[*COUNTS, "samples", "median_tick_ns"],
        runs=runs,
    )
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_bytes(
        (
            json.dumps(
                compact, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            + "\n"
        ).encode()
    )
    if archive:
        raw_capture(archive, runs, folders)
    out.parent.mkdir(parents=True, exist_ok=True)
    model["samples_sha256"] = digest(evidence)
    out.write_bytes(encoded(model))
    print(json.dumps(model, indent=2))
    for r in runs:
        print(r["take"], r["blocks"], "blocks", r["r_max_gt_s"], "GT/s")
    return model


def verify(path, *, evidence=None, lab=None, archive=None):
    path = Path(path)
    evidence = Path(evidence) if evidence else path.with_suffix(".samples.json")
    model = json.loads(path.read_bytes())
    require(digest(evidence) == model.get("samples_sha256"), "changed calibration capture")
    source = json.loads(evidence.read_bytes())
    require(
        source["format"] == "minechip/wallclock-samples-1"
        and source["engine"] == "Java 26.4"
        and source["groups"] == [*COUNTS, "samples", "median_tick_ns"]
        and source["warmup_gt"] == 256,
        "unrecognized calibration schema",
    )
    runs = source["runs"]
    if archive:
        raw_capture(archive, runs)
    if lab:
        for row in runs:
            name = row["take"]
            require(name == Path(name).name and name not in (".", ".."), "invalid capture name")
            require(collect(Path(lab) / name) == row, "run differs from collected samples")
    require(
        model == dict(fit(runs), samples_sha256=digest(evidence)), "cost model differs from fit"
    )
    print(f"PASS | {len(runs)} Java sprint captures | {MODEL}")
    return model


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--capture", type=int, nargs="+", choices=[1, 8, 32])
    p.add_argument("runs", type=Path, nargs="*")
    p.add_argument("--out", type=Path)
    p.add_argument("--verify", type=Path)
    p.add_argument("--evidence", type=Path)
    p.add_argument(
        "--archive",
        type=Path,
        help="write or verify portable CSV/JSON measurements for the reproducible fixtures",
    )
    p.add_argument("--lab", type=Path, help="also verify raw lab directories during replay")
    options = p.parse_args(argv)
    if options.capture:
        capture(options.capture)
        return 0
    if options.verify:
        verify(options.verify, evidence=options.evidence, lab=options.lab, archive=options.archive)
        return 0
    if not options.runs or not options.out:
        p.error("provide PASS take directories and --out, or use --capture 1 8 32")
    write(options.runs, options.out, evidence=options.evidence, archive=options.archive)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
