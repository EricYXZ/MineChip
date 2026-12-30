"""Wall time, activity efficiency and nominal speed have distinct units.

Only an uninterrupted, accelerated Java server trace supplies measured_tps.
The route search uses a calibrated linear cost model over real GT events.
"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import shutil

from minechip.paths import PDK
from ..export import dump

MODEL = PDK / "wallclock.json"
WEIGHTS = {
    "neighbor_calls": "neighbor_ns",
    "state_changes": "change_ns",
    "rail_updates": "rail_ns",
    "dust_updates": "dust_ns",
    "dust_neighbor_calls": "dust_neighbor_ns",
    "block_entity_updates": "block_entity_change_ns",
}
BASE = ("base_ns_per_gt", "chunk_ns_per_gt", "block_entity_ns_per_gt")


def _require(ok, why):
    if not ok:
        raise ValueError("wallclock: " + why)


def _number(x):
    return type(x) in (int, float) and math.isfinite(x) and x >= 0


def load(path=None):
    """Keep the numerical reference in the project, independent of future fits."""
    data = json.loads(Path(path or MODEL).read_bytes())
    _require(
        isinstance(data, dict) and data.get("version") == 1 and isinstance(data.get("model"), str),
        "unknown calibration",
    )
    _require(
        all(_number(data.get(k)) for k in (*BASE, *WEIGHTS.values()))
        and data["base_ns_per_gt"] > 0
        and data["neighbor_ns"] > 0,
        "invalid or missing calibration coefficient",
    )
    return data


def estimate(events, period_gt, profile, *, source="gt_preview"):
    """One cost per complete sample. Do not add per-tick and per-cycle rates."""
    _require(_number(period_gt) and period_gt > 0, "invalid period")
    _require(
        all(_number(events.get(k)) for k in (*WEIGHTS, "peak_per_gt", "chunks", "block_entities")),
        "missing or invalid activity count",
    )
    baseline = (
        profile["base_ns_per_gt"]
        + events["chunks"] * profile["chunk_ns_per_gt"]
        + events["block_entities"] * profile["block_entity_ns_per_gt"]
    )
    work = math.fsum(events[key] * profile[value] for key, value in WEIGHTS.items())
    static = baseline * period_gt
    cost = static + work
    _require(math.isfinite(cost) and cost > 0, "invalid cycle cost")
    return dict(
        format="minechip/wallclock-1",
        model=profile["model"],
        source=source,
        period_gt=period_gt,
        nominal_hz=20 / period_gt,
        peak_per_gt=events["peak_per_gt"],
        chunks=events["chunks"],
        block_entities=events["block_entities"],
        updates_per_cycle=events["neighbor_calls"],
        relative_cost=work / profile["neighbor_ns"],
        baseline_mspt=baseline / 1e6,
        work_ms=work / 1e6,
        cycle_ms=cost / 1e6,
        estimated_hz=1e9 / cost,
        estimated_tps=1e9 * period_gt / cost,
        bottleneck="static" if static >= work else "dynamic",
        measured_hz=None,
        measured_tps=None,
        events={key: events[key] for key in WEIGHTS},
    )


def requested(options):
    return options.objective == "wallclock" or getattr(options, "max_peak_per_gt", None) is not None


def period(row, process, *, memory=False):
    if "period_gt" in row:
        return row["period_gt"]
    gt = 2 * row["delay_rt"] + process["clock_guard_gt"] + 4
    return gt if memory else max(64, gt)


def forecast(events, window, profile):
    _require(_number(events.get("cycles")) and events["cycles"] > 0, "no complete GT cycle")
    n = events["cycles"]
    length = events.get("profile_gt", window * n)
    _require(length > 0 and length % n == 0, "incomplete profile period")
    result = estimate(events, int(length // n), profile)
    result.update(sample_count=n, window_gt=window)
    return result


def measured_choice(before, after, max_peak_per_gt):
    """Admit a fast trunk only on complete matched, measured ABBA records.

    Both candidates have already passed static closure. A smaller period
    alone never wins. On a frequency tie keep the incumbent. Check each
    take's maximum, independent of any average or activity prediction.
    """
    _require(type(max_peak_per_gt) is int and max_peak_per_gt > 0, "positive peak cap required")
    rows = []
    for label, summary, order in (("A", before, [0, 3]), ("B", after, [1, 2])):
        takes = summary["takes"]
        _require(
            [t["order"] for t in takes] == order
            and all(t["board"] == label and t["edges"] == 240 and t["mode"] == "oscillator"
                    and t["segments"] == 2 and t["ticks"] >= 238 * t["period_gt"]
                    and t["elapsed_ns"] > 0 and t["period_gt"] == takes[0]["period_gt"]
                    and type(t["peak"]) is int and t["peak"] >= 0 for t in takes),
            "incomplete matched 240-edge measurements",
        )
        hz = (sum(t["ticks"] for t in takes) * 1e9
              / sum(t["elapsed_ns"] for t in takes) / takes[0]["period_gt"])
        peak = max(t["peak"] for t in takes)
        _require(summary["hz"] == hz and summary["peak_changes_per_gt"] == peak,
                 "changed pooled wallclock or peak")
        rows.append(dict(board=label, hz=hz, peak=peak, eligible=peak <= max_peak_per_gt))
    legal = [r for r in rows if r["eligible"]]
    winner = max(legal, key=lambda r: r["hz"])["board"] if legal else None
    return dict(
        objective="wallclock", max_peak_per_gt=max_peak_per_gt, measurements=rows,
        winner=winner, faster_within_budget=winner == "B" and rows[1]["hz"] > rows[0]["hz"],
    )


def candidate(row, chip, physical, options, process, *, memory=False):
    if not requested(options):
        return
    from ..verify.cycle_activity import predict

    window = period(row, process, memory=memory)
    events = predict(chip, physical, window, edges=8)
    row["wallclock"] = forecast(events, window, load())
    row["peak_per_gt"] = row["wallclock"]["peak_per_gt"]


def _period(report):
    ring = (report.get("cts", {}).get("source") or {}).get("period_gt")
    return ring or (report.get("autonomous") or {}).get("period_gt") or report.get("period_gt")


def bind(out, report, options):
    """Freeze both the measured weights and the GT prediction for replay."""
    if not requested(options):
        return
    expected = report.get("core", {}).get("wallclock")
    if expected is None:
        from ..verify import lvs
        from ..verify.cycle_activity import predict_layout

        layout = json.loads((out / "layout.json").read_bytes())
        window = _period(report)
        expected = forecast(
            predict_layout(layout, lvs.extract(layout), window, edges=8), window, load()
        )
    report["wallclock"] = expected
    report["peak_per_gt"] = expected["peak_per_gt"]
    dump(out / "wallclock-model.json", load())
    print(
        f"Wall clock | {expected['nominal_hz']:.5g} Hz at 20 TPS | "
        f"{expected['relative_cost']:.4g} weighted updates/cycle | "
        f"{expected['estimated_hz']:.5g} Hz estimated | {expected['bottleneck']} dominated",
        flush=True,
    )


def replay(out, layout, physical, recipe, report):
    """Recompute the selected cost from the signed layout and original profile."""
    model_path = out / "wallclock-model.json"
    opts = recipe.get("physical", {})
    enabled = opts.get("objective") == "wallclock" or opts.get("max_peak_per_gt") is not None
    if not (
        enabled or model_path.exists() or report.get("wallclock", {}).get("source") == "gt_preview"
    ):
        return None
    from ..verify.cycle_activity import predict_layout

    _require(model_path.is_file() and not model_path.is_symlink(), "missing calibration")
    window = _period(report)
    result = forecast(predict_layout(layout, physical, window, edges=8), window, load(model_path))
    expected = observe(out, report, result)
    _require(
        expected == report.get("wallclock") and result["peak_per_gt"] == report.get("peak_per_gt"),
        "forecast differs from extracted activity",
    )
    if report.get("core", {}).get("wallclock") is not None:
        _require(report["core"]["wallclock"] == result, "winner cost differs from forecast")
        if opts.get("objective") == "wallclock":
            _require(report["core"].get("score") == result["cycle_ms"], "winner score differs")
    return result


def _sprint(path, *, limit=250000):
    """Account for the complete monotonic interval, including GC and idle GTs."""
    _require(type(limit) is int and 250000 <= limit <= 1000000, "invalid trace limit")
    prev = mode = None
    elapsed = ticks = 0
    segment = -1
    with path.open(encoding="utf-8-sig", newline="") as fh:
        for i, row in enumerate(csv.DictReader(fh)):
            gt, t = int(row["gt"]), int(row["start_ns"])
            part = int(row["segment"])
            _require(
                i < limit and gt >= 0 and t >= 0 and int(row["tick_ns"]) > 0,
                "invalid sprint sample",
            )
            if prev is None:
                mode = row["mode"]
                _require(part == 0, "missing leading sprint segment")
            else:
                _require(
                    gt > prev[0] and t > prev[1] and row["mode"] == mode,
                    "unordered sprint timestamps",
                )
                _require(part in (segment, segment + 1), "missing sprint segment")
                # Adjacent test vectors are consecutive server ticks. Only
                # the two RUN segments deliberately pause the oscillator.
                if part == segment or mode == "vectors":
                    _require(gt == prev[0] + 1, "discontinuous sprint")
                    elapsed += t - prev[1]
                    ticks += 1
            prev = (gt, t)
            segment = part
    _require(
        ticks >= 20 and mode in ("vectors", "oscillator") and i + 1 < limit,
        "insufficient or truncated sprint interval",
    )
    return dict(
        measured_tps=ticks * 1e9 / elapsed,
        ticks=ticks,
        elapsed_ns=elapsed,
        mode=mode,
        segments=segment + 1,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
    )


def preserve(folder, dest):
    """Telemetry is optional. A partial capture never becomes a frequency."""
    path = folder / "wallclock.csv"
    if not path.is_file():
        return
    status = json.loads((folder / "status.json").read_bytes())
    if status.get("status") != "PASS" or not status.get("fast") or status.get("build_only"):
        return
    try:
        _sprint(path)
    except (ValueError, KeyError, TypeError, csv.Error):
        return
    shutil.copyfile(path, dest)


def measured(out, report):
    """Use only the last independent load or the matching oscillator take."""
    game = report.get("game", {})
    if game.get("status") != "PASS":
        return None
    lab = report.get("autonomous") or {}
    if lab.get("status") == "PASS":
        name = "osc-wallclock.csv"
    elif isinstance(game.get("runs"), list) and game["runs"][:1] == ["load0"]:
        name = f"load{len(game['runs']) - 1}_wallclock.csv"
    else:
        name = "reloaded_wallclock.csv"
    path = Path(out) / name
    if not path.is_file() or path.is_symlink():
        return None
    sample = _sprint(path)
    _require((name.startswith("osc-")) == (sample["mode"] == "oscillator"), "wrong sprint stimulus")
    return sample


def _counts(activity, cycles, chunks, entities):
    values = dict(
        neighbor_calls="neighbor_calls",
        state_changes="changes",
        rail_updates="rail_changes",
        dust_updates="dust_changes",
        dust_neighbor_calls="dust_neighbor_calls",
        block_entity_updates="comparator_changes",
    )
    return {
        **{k: activity.get(v, 0) / cycles for k, v in values.items()},
        "chunks": chunks,
        "block_entities": entities,
        "peak_per_gt": activity.get("peak", 0),
    }


def summary(out, report):
    """Display prediction and observation side by side, never substitute one for another."""
    if len(report.get("clocks") or ()) > 1:
        return None
    out = Path(out)
    window = _period(report)
    if not window:
        return None
    saved = report.get("wallclock")
    if saved:
        info = dict(saved)
    elif not MODEL.exists():
        return None
    else:
        activity = report.get("activity") or {}
        lab = report.get("autonomous") or {}
        running = lab.get("status") == "PASS"
        if running and (out / "osc-activity.csv").is_file():
            from ..verify.qualify import measure

            activity = measure(out / "osc-activity.csv")
        if not activity.get("tests"):
            return None
        cycles = (lab.get("edges") if running else report.get("clock_edges")) or activity["tests"]
        layout = json.loads((out / "layout.json").read_bytes())
        blocks = layout["blocks"]
        chunks = len({(x // 16, z // 16) for x, _, z, *_ in blocks})
        entities = sum(
            b.split("[", 1)[0] in ("comparator", "barrel", "chest", "hopper", "lectern")
            for _, _, _, b, *_ in blocks
        )
        events = _counts(activity, cycles, chunks, entities)
        cycle_gt = window * (
            3 if report.get("clock") and not running and report.get("format") in ("weave/2", "weave/3") else 1
        )
        info = estimate(events, cycle_gt, load(), source="java_activity")
        info["window_gt"] = window
        info["sample_count"] = cycles
    return observe(out, report, info)


def observe(out, report, forecast):
    """Measure server rate separately, then apply the declared board period."""
    info = {**forecast, "measured_tps": None, "measured_hz": None}
    info.pop("measurement", None)
    sample = measured(out, report)
    if sample:
        info.update(
            measured_tps=sample["measured_tps"],
            measured_hz=sample["measured_tps"] / info["period_gt"],
            measurement=sample,
        )
    return info


def record(out, report):
    """Add machine readings only after a completed, successful lab run."""
    info = summary(out, report)
    if info is not None:
        report["wallclock"] = info
        if info["measured_hz"] is not None:
            print(
                f"Measured | {info['measured_tps']:.2f} GT/s | "
                f"{info['measured_hz']:.5g} equivalent Hz on this host",
                flush=True,
            )
