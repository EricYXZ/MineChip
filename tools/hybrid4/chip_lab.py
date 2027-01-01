"""Production release, sustained matched clocks, and portable offline replay.

Use release(project, receipt) on an offline default build, then run(out,
a=reference, b=project). The first project must match the published CLOSED
receipt, including the exact signed clean world. The separate packaging
experiment uses a naked core as A and its public package as B.

Only the top-level capture entry points can start a game. Replay reads
archived text and replays physical proofs, manual and sustained samples,
all groups (including noisy ones), measured costs and every decision.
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

from . import chip_lab_board as boards, chip_lab_raw as raw, lab_io as io
from .chip_lab_release import failed, release, verify_failure

__all__ = ["run", "release", "verify_failure"]
ORDERS = ("ABBA", "BAAB")
CROSSOVER = "minechip/hybrid-chip-crossover-2"
STABLE = ("period_gt", "edges", "chunks", "changes", "neighbor_calls", "peak", "ticks")


def _rate(row):
    require(
        all(
            type(row[k]) is int and row[k] > 0
            for k in ("ticks", "elapsed_ns", "period_gt", "edges", "chunks")
        ),
        "invalid raw sprint counters",
    )
    return Fraction(row["ticks"] * 10**9, row["elapsed_ns"] * row["period_gt"])


def group(order, rows):
    """Only contamination and same-board jitter can veto a complete crossover.

    Losses and repeatability failures are included in the first clean group.
    Relabeling BAAB as ABBA would invalidate the host and placement bindings.
    """
    require(
        order in ORDERS
        and len(rows) == 4
        and [r["board"] for r in rows] == list(order)
        and [r["order"] for r in rows] == list(range(4))
        and len({r["take"] for r in rows}) == 4
        and len({r["edges"] for r in rows}) == 1,
        "incorrect order, exposure or reused JVM",
    )
    jitter = {}
    repeatable = True
    for label in "AB":
        a, b = (r for r in rows if r["board"] == label)
        rates = (_rate(a), _rate(b))
        jitter[label] = max(rates) / min(rates) - 1
        repeatable &= all(a[k] == b[k] for k in STABLE)
    gains = []
    for pair in (rows[:2], rows[2:]):
        a, b = sorted(pair, key=lambda row: row["board"])
        gains.append(float(_rate(b) / _rate(a) - 1))
    return dict(
        order=order,
        runs=rows,
        valid=all(r["clean"] for r in rows) and max(jitter.values()) <= Fraction(1, 10),
        jitter={k: float(v) for k, v in jitter.items()},
        repeatable=repeatable,
        adjacent_hz_gains=gains,
    )


def _pair(a, b, sa, sb):
    require(
        all(
            a[k] == b[k] for k in ("top", "rtl_sha256", "checked_bits", "state_bits", "output_bits")
        )
        and (not a.get("image_sha256") or a["image_sha256"] == b.get("image_sha256"))
        and (
            not a.get("socket_bits")
            or (
                a["socket_bits"] == b.get("socket_bits")
                and type(a.get("free_instruction_bits")) is int
                and a["free_instruction_bits"] == b.get("free_instruction_bits")
            )
        )
        and sa["inputs"] == sb["inputs"]
        and sa["expected"] == sb["expected"]
        and [r["name"] for r in sa["registers"]] == [r["name"] for r in sb["registers"]],
        "not the same source, image, state ordering and physical workload",
    )


def launch_policy(project):
    """Bind all JVM and loader controls except the board's two timing budgets."""
    config = io.read(project / "lab.json")
    require(
        all(config.get(k) is True for k in ("fast", "dynamic", "forceChunks", "keepChunks"))
        and type(config.get("heapMB")) is int
        and config["heapMB"] > 0
        and type(config.get("lowImpact", False)) is bool
        and all(
            type(config[k]) is int and config[k] > 0
            for k in ("chunksPerTick", "blocksPerTick")
            if k in config
        ),
        "incomplete or invalid JVM launch policy",
    )
    # These limits bound the *manual* settling programme, never the timed RUN.
    # Preserve omission vs. explicit overrides in all host-sensitive controls.
    return {k: v for k, v in config.items() if k not in ("maxTicks", "settleTicks")}


def _launch_match(a, b):
    first, second = launch_policy(a), launch_policy(b)
    different = sorted(
        k
        for k in first.keys() | second.keys()
        if k not in first
        or k not in second
        or type(first[k]) is not type(second[k])
        or first[k] != second[k]
    )
    require(not different, f"unequal JVM launch policy: {different}")
    return first


def _parent_receipt(before, after):
    """The package must be the child of the actual separately closed die.

    Its nested bare snapshot can legitimately predate Java qualification.
    Bind the immutable proofs and placement, not a copy of the later results.
    """
    parent = io.read(before / "signoff.json")
    child = io.read(after / "signoff.json")["io_package"]
    frozen = after / "bare"
    bindings = parent["bindings"]
    require(
        child["parent_signoff_sha256"]
        == digest(before / "signoff.json")
        == digest(frozen / "signoff.json")
        and child["parent_layout_sha256"]
        == bindings["layout.json"]
        == digest(before / "layout.json")
        == digest(frozen / "layout.json")
        and child["parent_graph_sha256"] == parent["physical_graph_sha256"]
        and child["parent_route_sha256"] == bindings.get("route.json")
        and all(
            digest(boards.safe(frozen, key)) == digest(boards.safe(before, key)) == bindings[key]
            for key in (
                "route.json",
                "physical.json",
                "formal/equivalence.json",
                "program-rom.json",
                "firmware/socket/binding.json",
            )
            if key in bindings
        ),
        "package and measured bare signoff differ",
    )
    return child


def _package(before, after):
    from rededa.verify import hybrid_package

    child = _parent_receipt(before, after)
    bare = io.read(before / "layout.json")
    packed = io.read(after / "layout.json")
    result = hybrid_package.audit(bare, packed)
    require(
        result["status"] == "PASS"
        and result == child["audit"]
        and result["frame_blocks"] > 0
        and result["bare_blocks"] == len(bare["blocks"])
        and result["packaged_blocks"] == len(packed["blocks"]),
        "unverified packaging or changed functional core",
    )
    return result


def _prepare(stack, folder, source, packaging, attempts, replay):
    path = folder / "header.json"
    frozen = io.read(path) if replay else None
    workspace = Path(stack.enter_context(TemporaryDirectory(prefix="chip-run-")))
    picked = {}
    projects, programs, worlds, stamps, plans, files = {}, {}, {}, {}, {}, {}
    for label in "AB":
        receipt = folder / label
        if not replay:
            boards.copy_board(source[label], receipt)
        projects[label] = stack.enter_context(boards.materialize(receipt))
        files[label] = io.sha(boards.inventory(receipt))
        picked[label] = boards.certificate(projects[label], anchor=not packaging and label == "A")
    a, b = picked.values()
    launch = _launch_match(*projects.values())
    # The public reference fixes duration even when both sides are newly
    # qualified for a package-only comparison.
    anchor = boards.safe(boards.PUBLISHED / "cold", a["top"])
    edges, calls = boards.verify_anchor(anchor)
    require(
        io.read(anchor / "formal/equivalence.json")["rtl_sha256"] == a["rtl_sha256"],
        "wrong published source for this timing protocol",
    )
    package = _package(projects["A"], projects["B"]) if packaging else None
    if package:
        require(
            b["pin_y"] == [package["pad_y"]] and b["io_contacts"] == package["contacts"],
            "not all external contacts are coplanar",
        )
    for label in "AB":
        programs[label] = workspace / f"program-{label}"
        plans[label] = raw.sustained_plan(projects[label], programs[label], edges)
        worlds[label] = workspace / f"world-{label}"
        if replay:
            stamps[label] = frozen["world_sha256"][label]
            require(re.fullmatch("[0-9a-f]{64}", stamps[label]), "invalid source image digest")
        else:
            stamps[label] = boards.world(source[label], worlds[label], picked[label])
        io.freeze(folder / f"run-{label}.json", plans[label], replay)
    _pair(a, b, *plans.values())
    header = dict(
        format=CROSSOVER,
        game="Java 26.4",
        base=io.BASE,
        mode="packaging" if packaging else "baseline",
        launch_policy=launch,
        package=package,
        selected_utc=frozen["selected_utc"] if replay else datetime.now(timezone.utc).isoformat(),
        orders=list(ORDERS),
        max_attempts=attempts,
        max_jitter="1/10",
        edges=edges,
        split=edges // 2,
        denominator_calls=None if packaging else calls,
        boards=picked,
        files_sha256=files,
        world_sha256=stamps,
        plans_sha256={k: digest(folder / f"run-{k}.json") for k in "AB"},
    )
    return io.freeze(path, header, replay), projects, programs, worlds, plans


def _metrics(meta, selected, key):
    rows = [r for g in selected for r in g["runs"] if r["board"] == key]
    require(
        len(rows) == 4
        and all(
            r["chunks"] == meta["chunks"] and r["period_gt"] == meta["period_gt"] for r in rows
        ),
        "wrong physical configuration or partial exposure",
    )
    ticks = sum(r["ticks"] for r in rows)
    duration = sum(r["elapsed_ns"] for r in rows)
    edges = sum(r["edges"] for r in rows)
    gtps = ticks * 1e9 / duration
    return dict(
        blocks=meta["blocks"],
        volume=meta["volume"],
        chunks=meta["chunks"],
        period_gt=meta["period_gt"],
        edges=edges,
        ticks=ticks,
        elapsed_ns=duration,
        gt_per_s=gtps,
        hz=gtps / meta["period_gt"],
        calls_per_cycle=sum(r["neighbor_calls"] for r in rows) / edges,
        changes_per_cycle=sum(r["changes"] for r in rows) / edges,
        peak_per_gt=max(r["peak"] for r in rows),
        worst_jitter=max(g["jitter"][key] for g in selected),
        repeatable=all(all(r[attr] == rows[0][attr] for attr in STABLE) for r in rows),
    )


def aggregate(header, groups):
    valid = [g for g in groups if g["valid"]]
    require([g["order"] for g in valid] == list(ORDERS), "both complete clean orders are required")
    rows = [r for g in groups for r in g["runs"]]
    require(len({r["take"] for r in rows}) == len({r["files"]["raw.json"] for r in rows})
            == len({r["sha256"] for r in rows}) == len(rows),
            "reused JVM, raw capture or wallclock across groups")
    previous = raw.utc(header["selected_utc"])
    for row in rows:
        require(
            previous < raw.utc(row["start_utc"]) < raw.utc(row["end_utc"])
            and row["edges"] == header["edges"],
            "overlapping, reordered or shortened RUN",
        )
        previous = raw.utc(row["end_utc"])
    metrics = {k: _metrics(header["boards"][k], valid, k) for k in "AB"}
    a, b = metrics.values()
    gains = [v for g in valid for v in g["adjacent_hz_gains"]]
    gain = b["hz"] / a["hz"] - 1
    gates = dict(
        repeatable=a["repeatable"] and b["repeatable"],
        skew_free=all(r["skew_gt"] == 0 for r in header["boards"].values()),
    )
    if header["mode"] == "packaging":
        gates.update(
            package_verified=header["package"]["status"] == "PASS",
            same_clock=a["period_gt"] == b["period_gt"],
            gt_per_s_not_slower=b["gt_per_s"] >= a["gt_per_s"],
        )
    else:
        require(
            all(
                r["neighbor_calls"] == header["denominator_calls"]
                for r in rows
                if r["board"] == "A"
            ),
            "baseline activity differs from 0b6a9e0",
        )
        gates.update(
            all_pairs_faster=min(gains) > 0,
            gain_above_observed_jitter=gain > max(m["worst_jitter"] for m in metrics.values()),
            fewer_blocks=b["blocks"] < a["blocks"],
            fewer_calls=b["calls_per_cycle"] < a["calls_per_cycle"],
            period_nonincreasing=b["period_gt"] <= a["period_gt"],
        )
        if header["boards"]["A"].get("socket_bits") == 1809:
            chip = header["boards"]["B"]
            physical = chip["census"]["physical"]
            require(
                header["format"] == CROSSOVER
                and physical["nodes"] > 0
                and physical["forwarding"] / physical["nodes"]
                == physical["fraction"]
                == chip["forwarding_fraction"],
                "the production target requires the electrical census",
            )
            gates.update(
                chunk_target=b["chunks"] <= 100,
                block_target=b["blocks"] <= 350000 and b["blocks"] * 100 <= 65 * a["blocks"],
                volume_target=b["volume"] <= 7_500_000,
                period_target=b["period_gt"] <= 700,
                calls_target=b["calls_per_cycle"] <= 320000
                and b["calls_per_cycle"] * 100 <= 62 * a["calls_per_cycle"],
                hz_target=b["hz"] >= 7.5,
                forwarding_target=100 * physical["forwarding"] <= 85 * physical["nodes"],
                balanced=chip["balance"] is not None
                and chip["balance"] >= 0.85
                and chip["protrusion"] == 0,
            )
    return dict(
        base=io.BASE,
        mode=header["mode"],
        status="PASS" if all(gates.values()) else "REDESIGN",
        gates=gates,
        groups=groups,
        metrics=metrics,
        adjacent_hz_gains=gains,
        hz_gain=gain,
        calls_gain=b["calls_per_cycle"] / a["calls_per_cycle"] - 1,
        first_utc=rows[0]["start_utc"],
        last_utc=rows[-1]["end_utc"],
    )


def _measure(head, folder, projects, programs, worlds, plans, replay, *, tag_prefix=""):
    """Capture or recheck a complete protocol, stopping at each first valid group."""
    attempts = head["max_attempts"]
    groups = []
    for order in ORDERS:
        for attempt in range(1, attempts + 1):
            name = f"{order}-{attempt:03d}"
            path = folder / name
            if not replay:
                path.mkdir()
            rows = []
            for i, k in enumerate(order):
                trial = path / f"{i}{k}"
                tag = f"{tag_prefix}{name}_{i}"
                if not replay:
                    raw.capture(trial, programs[k], worlds[k], k, tag, head["world_sha256"][k])
                row = raw.take(trial, projects[k], plans[k], k, tag, i, head["world_sha256"][k])
                rows.append(row)
                print(
                    f"{row['take']} | {row['measured_hz']:.6f} Hz | "
                    f"{row['neighbor_calls'] / row['edges']:.2f} calls/edge | clean={row['clean']}",
                    flush=True,
                )
            require(
                {p.name for p in path.iterdir() if p.is_dir()}
                == {f"{i}{k}" for i, k in enumerate(order)},
                "missing or surplus attempted JVM",
            )
            outcome = dict(id=name, **group(order, rows))
            groups.append(io.freeze(path / "result.json", outcome, replay))
            if outcome["valid"]:
                break
        else:
            raise ValueError(f"no clean {order} within the declared attempt budget")
    require(
        {p.name for p in folder.iterdir() if p.is_dir()} == {"A", "B", *(g["id"] for g in groups)},
        "unreported group or missing trial",
    )
    return groups


def run(folder, *, a=None, b=None, packaging=False, replay=False, attempts=12):
    """Measure freshly cloned clean images. Retry only complete invalid groups."""
    folder = Path(folder)
    if replay:
        saved = io.read(folder / "header.json")
        require(saved["format"] == CROSSOVER, "unknown crossover or historical census")
        attempts = saved["max_attempts"]
        packaging = saved["mode"] == "packaging"
        source = {}
    else:
        require(
            a is not None and b is not None and runtime.load()["version"] == "26.4",
            "two qualified chips and a 26.4 lab are required",
        )
        source = dict(A=Path(a), B=Path(b))
        folder.mkdir(parents=True, exist_ok=False)
    require(type(attempts) is int and 1 <= attempts <= 999, "invalid attempt limit")
    try:
        with ExitStack() as stack:
            head, projects, programs, worlds, plans = _prepare(
                stack, folder, source, packaging, attempts, replay
            )
            groups = _measure(head, folder, projects, programs, worlds, plans, replay)
            summary = aggregate(head, groups)
            summary["header_sha256"] = digest(folder / "header.json")
            return io.freeze(folder / "result.json", summary, replay)
    except Exception as exc:
        if not replay:
            failed(folder, exc)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("release", "run", "replay"))
    parser.add_argument("folder", type=Path)
    parser.add_argument("--a", type=Path)
    parser.add_argument("--b", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--packaging", action="store_true")
    parser.add_argument("--attempts", type=int, default=12)
    args = parser.parse_args(argv)
    if args.action == "release":
        if not args.project:
            parser.error("--project is required for release")
        row = release(args.project, args.folder)
    elif args.action == "run":
        row = run(args.folder, a=args.a, b=args.b, packaging=args.packaging, attempts=args.attempts)
    elif (args.folder / "failed.json").exists():
        row = verify_failure(args.folder)
    elif io.read(args.folder / "header.json")["format"] in (boards.LEGACY_RECEIPT, boards.RECEIPT):
        row = release(None, args.folder, replay=True)
    else:
        row = run(args.folder, replay=True)
    print(row["status"], row.get("gates", ""), flush=True)
    if row["status"] not in ("PASS", "CLOSED"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
