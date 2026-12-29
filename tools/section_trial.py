"""Rigid-Y hot-section placement trial, Java 26.4. Replay without a game install."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from minechip.verify import verify
from rededa import clockaudit, formal, lvs, qualify
from rededa.pnr.section_locality import profile
from rededa.synth.wallclock import _sprint
from rededa.verify.clockline import audit_oscillator
from tools.verify_improvements import require


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "benchmarks/wallclock/section"
SOURCE = ROOT / "examples/clocked/bcd_counter.sv"
SAMPLE = ("placed", "reloaded")
PROJECT = (
    "fab_status.json",
    "closure.json",
    "signoff.json",
    "layout.json",
    "physical.json",
    "report.json",
    "recipe.json",
    "audit.json",
    "route.json",
    "test.txt",
    "vectors.json",
    "osc.json",
    "process.json",
    *(
        name + suffix
        for name in SAMPLE
        for suffix in (".csv", "_timing.csv", "_states.csv", "_status.json")
    ),
)
RAW = (
    "status.json",
    "osc.json",
    "run-trace.csv",
    "clock-skew.csv",
    "clock-hold.csv",
    "wallclock.csv",
    "activity.csv",
    "events.csv",
)
ORDER = "ABBABAAB"


def read(path):
    return json.loads(path.read_bytes(), object_pairs_hook=clockaudit._unique)


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def package(a, b, abba, baab, dest):
    """Keep the proof targets and original readings. Omit all executable content and worlds."""
    for folder in (a, b):
        require(verify(folder, rtl=True, reprove=True)["status"] == "PASS", "unsigned source board")
    # The existing acquisition driver labels its command-line arguments A and B.
    # Reverse them on rep 2; checked physical coordinates identify the real board.
    batches = [read(source / "measurements.json") for source in (abba, baab)]
    for batch in batches:
        require(
            [x["board"] for x in batch] == list("ABBA")
            and [x["order"] for x in batch] == list(range(4)),
            "need both interleaved orders",
        )
    results = batches[0] + batches[1]
    require(len({x["take"] for x in results}) == len(ORDER), "duplicate JVM take")
    dest.mkdir(parents=True, exist_ok=True)

    def put(z, src, label, files):
        for key in files:
            item = ZipInfo(f"{label}/{key}", date_time=(1980, 1, 1, 0, 0, 0))
            z.writestr(item, (src / key).read_bytes(), compress_type=ZIP_DEFLATED, compresslevel=6)

    with ZipFile(dest / "evidence.zip", "x") as z:
        put(z, a, "A", PROJECT)
        put(z, b, "B", PROJECT)
        for i, r in enumerate(results):
            require(
                re.fullmatch(f"sustained_{i % 4}_{r['board']}_[0-9a-f]{{8}}", r["take"]),
                "wrong lab key",
            )
            lab = ROOT / "build/lab" / r["take"]
            require(digest(lab / "wallclock.csv") == r["sha256"], "different original take")
            put(z, lab, str(i), RAW)
    summary = replay(dest / "evidence.zip")
    (dest / "trial.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf8", newline="\n"
    )
    return summary


def _board(folder):
    layout = read(folder / "layout.json")
    report = read(folder / "report.json")
    receipt = read(folder / "closure.json")
    signature = read(folder / "signoff.json")
    audit = read(folder / "audit.json")
    fab = read(folder / "fab_status.json")
    require(
        fab["status"] == "PASS"
        and fab["build_only"]
        and not fab["errors"]
        and read(folder / "recipe.json")["display"] is False
        and fab["commands_placed"] == fab["inspected_positions"] == len(layout["blocks"]),
        "the measured board must be bare",
    )
    require(
        len({tuple(row[:3]) for row in layout["blocks"]}) == len(layout["blocks"])
        and layout["size"]
        == [hi - lo + 1 for hi, lo in zip(layout["high"], layout["low"], strict=True)]
        and len(layout["inputs"]) == 2,
        "invalid geometry or interface",
    )
    require(
        receipt["status"] == "CLOSED"
        and receipt["game"] == "PASS"
        and receipt["loads"] == 2
        and receipt["signoff_sha256"] == digest(folder / "signoff.json"),
        "missing two independently loaded saves",
    )
    for name, sha in signature["bindings"].items():
        if name in PROJECT:
            require(digest(folder / name) == sha, f"changed circuit artifact {name}")
    require(
        audit["status"] == "PASS"
        and audit["netlist_match"]
        and audit["physical_graph_sha256"] == signature["physical_graph_sha256"],
        "readback graph differs",
    )
    phy = lvs.extract(layout)
    require(
        json.loads(json.dumps(phy.graph)) == read(folder / "physical.json")
        and phy.stats["materials"].get("redstone_wire", 0) == 0,
        "wrong physical extraction",
    )
    proof = formal.prove(
        SOURCE, "bcd_counter", phy.graph, folder / "reproof", proof_engine="redproof-native"
    )
    require(
        proof["status"] == "PROVED"
        and proof["checked_bits"] == 8
        and all(proof[k] == report["formal"][k] for k in ("rtl_sha256", "physical_graph_sha256"))
        and proof["physical_graph_sha256"] == signature["physical_graph_sha256"],
        "source-to-layout proof mismatch",
    )
    total = 0
    chunks = set()
    for name in SAMPLE:
        status = read(folder / (name + "_status.json"))
        count = qualify.verify_trace(folder, name)
        require(
            status["status"] == "PASS"
            and not status["errors"]
            and status["reload"]
            and status["inspected_positions"] == fab["inspected_positions"]
            and status["chunks"] == fab["chunks"]
            and count == status["total_vectors"] == signature["samples_per_load"],
            "wrong manual capture",
        )
        total += count
        chunks.add(status["chunks"])
    require(total == receipt["sampled_vectors"] and len(chunks) == 1, "inconsistent loads")
    return dict(
        rtl_sha256=proof["rtl_sha256"],
        physical_graph_sha256=proof["physical_graph_sha256"],
        archive_sha256=receipt["archive_sha256"],
        y=layout["low"][1],
        blocks=len(layout["blocks"]),
        period_gt=layout["oscillator"]["period_gt"],
        chunks=chunks.pop(),
        size=layout["size"],
        readbacks=total,
        checked_bits=proof["checked_bits"],
        status=receipt["status"],
    )


def _trial(folder, board, letter):
    spec = read(folder / "osc.json")
    report = read(board / "report.json")
    status = read(folder / "status.json")
    require(
        status["status"] == "PASS"
        and status["fast"]
        and status["reload"]
        and not status["errors"]
        and status["inspected_positions"] == report["blocks"]
        and status["qualified_edges"] == status["root_rises"] == 240
        and status["max_pair_skew_gt"] == status["max_lock_spread_gt"] == 0,
        "incomplete, unaccelerated or skewed RUN",
    )
    period = spec["period_gt"]
    original = read(board / "osc.json")
    require(
        status["max_period_gt"] == status["min_period_gt"] == period
        and spec["pauseAfter"] == 120
        and len(spec["expected"]) == 240
        and all(spec[k] == v for k, v in original.items() if k not in ("expected", "pauseAfter")),
        "oscillator or reset changed",
    )
    names = [r["name"] for r in spec["registers"]]
    require(clockaudit._reference(board, spec, report, names, 4), "no physical state replay")
    ev = clockaudit._Evidence(folder)
    cycles, _ = clockaudit._cycles(ev, spec, status, 4, period, 120)
    wave = clockaudit._locks(ev, spec, report, cycles, 120, period)
    hold = clockaudit._hold(ev, spec, status, cycles, 120, period, wave["insertion_gt"])
    require(wave["skew_gt"] == 0 and hold["pause_gt"] >= period, "lock or hold failed")
    trunk = audit_oscillator(read(board / "layout.json"), spec, cycles, ev.lines("events.csv"))
    measured = _sprint(folder / "wallclock.csv")
    require(
        measured["mode"] == "oscillator"
        and measured["segments"] == 2
        and measured["ticks"] >= 238 * period,
        "missing sustained interval",
    )
    activity = qualify.measure(folder / "activity.csv")
    counts = {k: 0 for k in ("changes", "neighbor_calls", "dust_changes", "rail_changes")}
    peak = 0
    ticks = set()
    for row in rows(folder / "wallclock.csv"):
        ticks.add(int(row["gt"]))
        require(int(row["chunks"]) == status["chunks"], "chunk tickets changed")
        for k in counts:
            counts[k] += int(row[k])
        peak = max(peak, int(row["changes"]))
    require(
        peak == activity["peak"]
        and counts["dust_changes"] == 0
        and all(counts[k] == activity[k] for k in counts),
        "inconsistent activity counters",
    )
    # Only Java's monitored points carry coordinates. Count those separately
    # from the full-circuit predicted electrical signal transitions.
    observed = Counter()
    controls = 0
    for row in rows(folder / "events.csv"):
        if int(row["tick"]) not in ticks:
            continue
        coords, marker, _ = row["detail"].partition(" Block{minecraft:")
        if marker:
            x, y, z = map(int, coords.split(", "))
            observed[x // 16, y // 16, z // 16] += 1
            controls += int(row["kind"] == "RUN")
    require(observed and controls == 4, "missing observed control events")
    return dict(
        observed_sections=len(observed),
        observed_transitions=observed.total(),
        observed_effective=observed.total() ** 2 / sum(n * n for n in observed.values()),
        observed_run_events=controls,
        board=letter,
        period_gt=period,
        edges=240,
        chunks=status["chunks"],
        peak_per_gt=peak,
        **counts,
        skew_gt=wave["skew_gt"],
        lock_pairs=wave["lock_pairs"],
        pulses=trunk["observer_pulses"],
        observed_hz=measured["measured_tps"] / period,
        mean_mspt=measured["elapsed_ns"] / 1e6 / measured["ticks"],
        **measured,
    )


def _pool(items, letter):
    subset = [x for x in items if x["board"] == letter]
    ticks = sum(x["ticks"] for x in subset)
    ns = sum(x["elapsed_ns"] for x in subset)
    return dict(
        hz=1e9 * ticks / ns / subset[0]["period_gt"],
        mspt=ns / 1e6 / ticks,
        peak=max(x["peak_per_gt"] for x in subset),
    )


def replay(archive):
    expected = {f"{label}/{file}" for label in "AB" for file in PROJECT}
    expected.update(f"{i}/{f}" for i in range(len(ORDER)) for f in RAW)
    with TemporaryDirectory(prefix="minechip-sections-") as scratch:
        work = Path(scratch)
        with ZipFile(archive) as z:
            require(
                set(z.namelist()) == expected
                and len(z.namelist()) == len(expected)
                and sum(i.file_size for i in z.infolist()) < 64 * 1024 * 1024,
                "wrong evidence files",
            )
            for name in sorted(expected):
                path = work / name
                path.parent.mkdir(exist_ok=True)
                path.write_bytes(z.read(name))
        a, b = (_board(work / name) for name in "AB")
        require(
            all(
                a[k] == b[k]
                for k in (
                    "rtl_sha256",
                    "physical_graph_sha256",
                    "blocks",
                    "size",
                    "period_gt",
                    "chunks",
                    "readbacks",
                )
            ),
            "different source, board or budget",
        )
        for file in ("process.json", "vectors.json", "route.json"):
            require(read(work / "A" / file) == read(work / "B" / file), f"changed {file}")
        left, right = [read(work / k / "layout.json") for k in "AB"]
        dy = b["y"] - a["y"]
        translated = sorted((x, y + dy, z, v) for x, y, z, v, *_ in left["blocks"])
        require(
            translated == sorted((x, y, z, v) for x, y, z, v, *_ in right["blocks"]),
            "not a pure translation",
        )
        for mapping in ("inputs", "outputs"):
            contacts = {k: [x, y + dy, z] for k, (x, y, z) in left[mapping].items()}
            require(contacts == right[mapping], "changed interface order or position")
        recipes = [read(work / k / "recipe.json") for k in "AB"]
        for recipe in recipes:
            recipe["physical"].pop("base")
        require(recipes[0] == recipes[1], "different placement settings")
        candidates = profile(left)
        require(dy == candidates[0]["dy"] and dy > 0, "wrong phase")
        selected = profile(right)[0]
        require(
            selected["dy"] == 0
            and selected["sum_sq"] == candidates[0]["sum_sq"]
            and selected["signals"] == candidates[0]["signals"],
            "hot-section census changed",
        )
        traces = [_trial(work / str(i), work / letter, letter) for i, letter in enumerate(ORDER)]
        require(all(t["chunks"] == a["chunks"] for t in traces), "different chunk workload")
        require(
            all(
                len({t[k] for t in traces}) == 1
                for k in (
                    "changes",
                    "neighbor_calls",
                    "rail_changes",
                    "peak_per_gt",
                    "observed_transitions",
                )
            ),
            "different switching workload",
        )
        require(len({t["sha256"] for t in traces}) == len(ORDER), "duplicate sprint evidence")
        first, second = _pool(traces, "A"), _pool(traces, "B")
        paired = []
        for i in range(0, len(ORDER), 2):
            pair = {r["board"]: r["observed_hz"] for r in traces[i : i + 2]}
            paired.append(pair["B"] / pair["A"])
        orders = [
            dict(
                order=ORDER[i : i + 4],
                A=_pool(traces[i : i + 4], "A"),
                B=_pool(traces[i : i + 4], "B"),
            )
            for i in (0, 4)
        ]
        return dict(
            format="minechip/section-locality-1",
            java="26.4",
            archive_sha256=digest(archive),
            stimulus=dict(edges=240, resume_after=120, order=ORDER, profile_cycles=40),
            A=a,
            B=b,
            phases=candidates,
            runs=traces,
            before=first,
            after=second,
            pooled_ratio=second["hz"] / first["hz"],
            pair_ratios=paired,
            orders=orders,
            consistent_gain=all(ratio > 1 for ratio in paired),
        )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, default=DEFAULT)
    p.add_argument("--pack", nargs=4, type=Path, metavar=("A", "B", "ABBA", "BAAB"))
    p.add_argument("--plan", type=Path, help="score a powered layout's legal vertical phases")
    args = p.parse_args(argv)
    if args.plan:
        print(json.dumps(profile(read(args.plan / "layout.json")), indent=2))
        return
    if args.pack:
        value = package(*args.pack, args.out)
    else:
        value = replay(args.out / "evidence.zip")
        require(value == read(args.out / "trial.json"), "changed section summary")
    print(
        f"PASS | 2 CLOSED | 8 x 240 edges | {value['before']['hz']:.6f} -> "
        f"{value['after']['hz']:.6f} Hz | consistent gain {value['consistent_gain']}"
    )


if __name__ == "__main__":
    main()
