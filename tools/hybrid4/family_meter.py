"""Matched package comparison for a CLOSED die and its CLOSED physical child.

This tool reads two existing release receipts by content. It never republishes
the boards, consults a mutable game save, or substitutes a vector rate for
oscillator frequency. Replay needs the two receipts but no source ZIP or JVM.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from rededa.export import runtime
from tools.weave3_micro.meter import digest, require

from . import chip_lab as chip, chip_lab_board as boards, chip_lab_raw as raw
from . import chip_lab_release as production, family_meter_plan as workloads
from . import family_meter_raw as capture, lab_io as io

FORMAT = "minechip/family-package-crossover-1"
ORDERS = ("ABBA", "BAAB")
STABLE = ("chunks", "ticks", "units", "neighbor_calls", "changes", "peak", "peak_calls")


def _load(stack, folder):
    folder = Path(folder)
    receipt = production.release(None, folder, replay=True)
    require(
        io.read(folder / "header.json")["format"] == boards.RECEIPT
        and receipt["status"] == "CLOSED"
        and receipt["clean"]
        and receipt["board"]["loads"] == 2,
        "need a fresh, clean double-load production release",
    )
    ref = {
        name: digest(folder / name)
        for name in ("header.json", "host.json", "launches.json", "result.json")
    }
    ref["board_inventory"] = receipt["board_files_sha256"]
    return stack.enter_context(boards.materialize(folder / "board")), receipt, ref


def _pair(first, second, plans):
    require(
        all(
            first.get(k) == second.get(k)
            for k in (
                "top",
                "rtl_sha256",
                "checked_bits",
                "state_bits",
                "output_bits",
                "socket_bits",
                "free_instruction_bits",
                "image_sha256",
                "cpu_sha256",
            )
        )
        and first["signoff_sha256"] != second["signoff_sha256"],
        "different RTL, state or program",
    )
    a, b = plans.values()
    require(
        a.identity == b.identity and a.settings["probes"] == b.settings["probes"],
        "not the same family controls, probe load or expected waveform",
    )
    require(
        a.identity["units"] > 0
        and a.identity["mode"] == ("oscillator" if "period_gt" in first else "vectors")
        and first.get("period_gt") == second.get("period_gt"),
        "missing or changed autonomous clock contract",
    )


def _prepare(stack, receipts, target, warmup):
    workloads.budgets(target, warmup)
    projects, closures, refs, plans = {}, {}, {}, {}
    root = Path(stack.enter_context(TemporaryDirectory(prefix="family-workload-")))
    for key in "AB":
        projects[key], closures[key], refs[key] = _load(stack, receipts[key])
    launch = chip._launch_match(projects["A"], projects["B"])
    packed = chip._package(projects["A"], projects["B"])
    selected = {key: row["board"] for key, row in closures.items()}
    require(
        selected["B"]["pin_y"] == [packed["pad_y"]]
        and selected["B"]["io_contacts"] == packed["contacts"],
        "incomplete coplanar package",
    )
    calibration = workloads.calibration(projects)
    for key in "AB":
        plans[key] = workloads.build(
            projects[key],
            root / key,
            target=target,
            warmup=warmup,
            calibration_gt=calibration["planned_gt"] if calibration else None,
        )
    _pair(selected["A"], selected["B"], plans)
    return (
        dict(
            format=FORMAT,
            game="Java 26.4",
            mode="family-packaging",
            orders=list(ORDERS),
            max_jitter="1/10",
            boards=selected,
            release_bindings=refs,
            closed_utc={key: r["end_utc"] for key, r in closures.items()},
            package=packed,
            launch_policy=launch,
            workload=plans["A"].identity,
            calibration=calibration,
            plans={key: plan.receipt() for key, plan in plans.items()},
        ),
        plans,
        root,
    )


def preview(
    release_a, release_b, *, target=workloads.DEFAULT_TARGET, warmup=workloads.DEFAULT_WARMUP
):
    """Only replay proofs and synthesize the two decks. No world or game needed."""
    with ExitStack() as stack:
        request, _, _ = _prepare(stack, dict(A=release_a, B=release_b), target, warmup)
        return request


def _rate(row, field):
    require(
        all(type(row[k]) is int and row[k] > 0 for k in (field, "elapsed_ns")),
        "nonpositive or malformed timing",
    )
    return Fraction(row[field] * 10**9, row["elapsed_ns"])


def group(order, rows):
    require(
        order in ORDERS
        and len(rows) == 4
        and [r["board"] for r in rows] == list(order)
        and [r["order"] for r in rows] == list(range(4))
        and len({r["take"] for r in rows}) == 4
        and len({r["units"] for r in rows}) == 1,
        "wrong order, exposure or duplicate launch",
    )
    jitter = {}
    repeatable = True
    for key in "AB":
        a, b = (r for r in rows if r["board"] == key)
        rates = (_rate(a, "ticks"), _rate(b, "ticks"))
        jitter[key] = max(rates) / min(rates) - 1
        repeatable &= all(a[k] == b[k] for k in STABLE)
    adjacent = []
    for pair in (rows[:2], rows[2:]):
        a, b = sorted(pair, key=lambda row: row["board"])
        adjacent.append(
            dict(
                gt_per_s_gain=float(_rate(b, "ticks") / _rate(a, "ticks") - 1),
                throughput_gain=float(_rate(b, "units") / _rate(a, "units") - 1),
            )
        )
    return dict(
        order=order,
        runs=rows,
        valid=all(r["clean"] for r in rows) and max(jitter.values()) <= Fraction(1, 10),
        repeatable=repeatable,
        jitter={k: float(v) for k, v in jitter.items()},
        adjacent=adjacent,
    )


def _totals(head, accepted, key):
    chosen = [r for g in accepted for r in g["runs"] if r["board"] == key]
    meta = head["boards"][key]
    require(
        len(chosen) == 4
        and all(
            r["chunks"] == meta["chunks"] and r["units"] == head["workload"]["units"]
            for r in chosen
        ),
        "different exposure or loaded region",
    )
    sums = {
        k: sum(r[k] for r in chosen)
        for k in ("ticks", "elapsed_ns", "units", "changes", "neighbor_calls")
    }
    unit = head["workload"]["unit"]
    result = dict(
        **sums,
        unit=unit,
        blocks=meta["blocks"],
        volume=meta["volume"],
        chunks=meta["chunks"],
        gt_per_s=float(_rate(sums, "ticks")),
        units_per_s=float(_rate(sums, "units")),
        calls_per_unit=sums["neighbor_calls"] / sums["units"],
        ticks_per_unit=sums["ticks"] / sums["units"],
        changes_per_unit=sums["changes"] / sums["units"],
        peak_changes_per_gt=max(r["peak"] for r in chosen),
        peak_calls_per_gt=max(r["peak_calls"] for r in chosen),
        worst_jitter=max(g["jitter"][key] for g in accepted),
        repeatable=all(all(r[k] == chosen[0][k] for k in STABLE) for r in chosen),
    )
    if unit == "ring-cycle":
        result.update(period_gt=meta["period_gt"], hz=result["units_per_s"])
    else:
        result.update(
            vectors=4 * head["workload"]["vectors"], clock_edges=4 * head["workload"]["edges"]
        )
        result["vectors_per_s"] = float(_rate(result, "vectors"))
    return result


def _independent_captures(rows):
    """Count a JVM once, even if its launch label or raw inventory was rewritten."""
    manifests, timings = set(), set()
    for row in rows:
        files = row.get("files")
        manifest = files.get("raw.json") if isinstance(files, dict) else None
        timing = row.get("wallclock_sha256")
        require(
            all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                for v in (manifest, timing)),
            "missing or invalid family capture fingerprint",
        )
        require(
            manifest not in manifests and timing not in timings,
            "reused family raw capture or wallclock recording",
        )
        manifests.add(manifest)
        timings.add(timing)


def aggregate(head, groups):
    accepted = [g for g in groups if g["valid"]]
    require([g["order"] for g in accepted] == list(ORDERS), "incomplete clean family crossover")
    rows = [r for g in groups for r in g["runs"]]
    require(len({r["take"] for r in rows}) == len(rows), "reused family launch")
    _independent_captures(rows)
    previous = raw.utc(head["selected_utc"])
    require(
        all(raw.utc(moment) < previous for moment in head["closed_utc"].values()),
        "family timing predates release",
    )
    for r in rows:
        start, end = raw.utc(r["start_utc"]), raw.utc(r["end_utc"])
        require(
            previous < start < end and r["units"] == head["workload"]["units"],
            "overlapping, reordered or short family trial",
        )
        previous = end
    metrics = {k: _totals(head, accepted, k) for k in "AB"}
    a, b = metrics.values()
    gts = _rate(b, "ticks") / _rate(a, "ticks")
    work = _rate(b, "units") / _rate(a, "units")
    gates = dict(
        same_core=head["package"]["status"] == "PASS",
        repeatable=a["repeatable"] and b["repeatable"],
        same_clock=a.get("period_gt") == b.get("period_gt"),
        gt_per_s_not_slower=gts >= 1,
    )
    return dict(
        format=FORMAT,
        status="PASS" if all(gates.values()) else "REDESIGN",
        gates=gates,
        metrics=metrics,
        groups=groups,
        adjacent=[pair for g in accepted for pair in g["adjacent"]],
        gt_per_s_gain=float(gts - 1),
        throughput_gain=float(work - 1),
        first_utc=rows[0]["start_utc"],
        last_utc=rows[-1]["end_utc"],
    )


def _measure(folder, head, plans, worlds, replay):
    groups = []
    for order in ORDERS:
        for attempt in range(1, head["max_attempts"] + 1):
            name = f"{order}-{attempt:03d}"
            path = folder / name
            if not replay:
                path.mkdir()
            rows = []
            for i, key in enumerate(order):
                dest = path / f"{i}{key}"
                label = f"{name}_{i}"
                stamp = head["world_sha256"][key]
                if not replay:
                    capture.capture(dest, plans[key], worlds[key], key, label, stamp)
                row = capture.check(dest, plans[key], key, label, i, stamp)
                rows.append(row)
                print(
                    row["take"],
                    f"{float(_rate(row, 'ticks')):.2f} GT/s",
                    f"{float(_rate(row, 'units')):.4f} {head['workload']['unit']}/s",
                    "clean",
                    row["clean"],
                    flush=True,
                )
            require(
                {p.name for p in path.iterdir() if p.is_dir()}
                == {f"{i}{key}" for i, key in enumerate(order)},
                "missing or extra launch",
            )
            saved = io.freeze(path / "result.json", dict(id=name, **group(order, rows)), replay)
            groups.append(saved)
            if saved["valid"]:
                break
        else:
            raise ValueError(f"no valid {order} within the declared family attempt limit")
    require(
        {p.name for p in folder.iterdir() if p.is_dir()} == {g["id"] for g in groups},
        "unaccounted family groups",
    )
    return groups


def run(
    folder,
    *,
    release_a,
    release_b,
    a=None,
    b=None,
    attempts=12,
    target=workloads.DEFAULT_TARGET,
    warmup=workloads.DEFAULT_WARMUP,
    replay=False,
):
    """Use a and b only as ZIP sources. Both releases must be replayable offline."""
    folder = Path(folder)
    if replay and (folder / "failed.json").exists():
        return production.verify_failure(folder)
    frozen = io.read(folder / "header.json") if replay else None
    if frozen:
        attempts = frozen["max_attempts"]
        target, warmup = (frozen["workload"][k] for k in ("target_gt", "warmup_gt"))
    else:
        require(a is not None and b is not None, "provide the two qualified project roots")
        folder.mkdir(parents=True, exist_ok=False)
    try:
        require(type(attempts) is int and 1 <= attempts <= 999, "invalid family attempt limit")
        with ExitStack() as stack:
            head, plans, workspace = _prepare(stack, dict(A=release_a, B=release_b), target, warmup)
            worlds = {k: workspace / ("world-" + k) for k in "AB"}
            stamps = {}
            if not replay:
                require(runtime.load()["version"] == "26.4", "family comparison requires Java 26.4")
            for key, project in (("A", a), ("B", b)):
                meta = head["boards"][key]
                if replay:
                    stamps[key] = frozen["world_sha256"][key]
                    require(re.fullmatch(r"[0-9a-f]{64}", stamps[key]), "invalid release snapshot")
                else:
                    project = Path(project)
                    require(
                        digest(project / "signoff.json") == meta["signoff_sha256"]
                        and digest(project / "closure.json") == meta["closure_sha256"],
                        "ZIP source differs from the CLOSED family project",
                    )
                    stamps[key] = boards.world(project, worlds[key], meta)
            selected = frozen["selected_utc"] if replay else datetime.now(timezone.utc).isoformat()
            head.update(selected_utc=selected, max_attempts=attempts, world_sha256=stamps)
            head = io.freeze(folder / "header.json", head, replay)
            groups = _measure(folder, head, plans, worlds, replay)
            result = aggregate(head, groups)
            result["header_sha256"] = digest(folder / "header.json")
            return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            production.failed(folder, exc)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--release-a", type=Path, required=True)
    parser.add_argument("--release-b", type=Path, required=True)
    parser.add_argument("--a", type=Path)
    parser.add_argument("--b", type=Path)
    parser.add_argument("--attempts", type=int, default=12)
    parser.add_argument("--target-gt", type=int, default=workloads.DEFAULT_TARGET)
    parser.add_argument("--warmup-gt", type=int, default=workloads.DEFAULT_WARMUP)
    args = parser.parse_args()
    common = dict(
        release_a=args.release_a,
        release_b=args.release_b,
        target=args.target_gt,
        warmup=args.warmup_gt,
    )
    if args.action == "prepare":
        report = preview(**common)
        io.freeze(args.folder, report, False)
        print(report["workload"]["mode"], report["workload"]["units"], "units")
    else:
        report = run(
            args.folder,
            **common,
            a=args.a,
            b=args.b,
            attempts=args.attempts,
            replay=args.action == "replay",
        )
        print(report["status"], report.get("gates", ""))
        if report["status"] != "PASS":
            raise SystemExit(1)


if __name__ == "__main__":
    main()
