"""Pack or replay the Weave 3 bench without Minecraft, a JVM or a game save.

Packing always starts with live acceptance. A portable replay verifies
the signed receipts, the extracted circuits, every raw timed edge, the
idle-host observations, the blind firmware test and the comparison images.
Only the live gate opens the worlds and checks the complete layout files.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path, PureWindowsPath
import shutil
from tempfile import TemporaryDirectory

from examples.picorv32 import qualify as firmware_checks, simulate
from examples.picorv32.compare_compact import digest, read, require, sha
from minechip.paths import ROOT
from . import pico_trials, weave3_acceptance as acceptance, weave3_cold
from .quiet_host import clean_record

DEFAULT = ROOT / "benchmarks/wallclock/picorv32/weave3"
FLASH = ("changes.json", "flash.json", "initial-rom.csv", "play-status.json",
         "program-rom.json", "raw-trace.csv", "readback.json", "rom-reads.csv")
VIEWS = ("die-pair.json", "die-plan.png", "die-elevation.png", "die-oblique.png")
COLD = ("closure.json", "signoff.json", "recipe.json", "formal/equivalence.json")


def _runs(data):
    a, b = (data["boards"][key] for key in "AB")
    return pico_trials._takes(dict(before=a, after=b))


def _copy(source, target, names):
    target.mkdir(parents=True, exist_ok=False)
    for name in names:
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target / name)


def check_hosts(records, cold, campaign, repeat):
    """Recheck all release and flash preflights, including their order vs. ABBA."""
    expected = {row["top"] for row in cold}
    require(all(row.get("release", {}).get("status") == "CLOSED" for row in cold),
            "incomplete release collection")
    pico = cold[-1]["top"]
    runs = {}
    for record in records:
        module, action, project, *tail = record["command"]
        top = PureWindowsPath(project).name
        require(module == "minechip" and top in expected and clean_record(record),
                "unknown board or competing load")
        if action == "release":
            require(tail == ["--no-install", "--runs", "2"], "wrong release command")
            key = top
        else:
            require(action == "flash" and top == pico and len(tail) == 6
                    and PureWindowsPath(tail[0]).name == "ram.S" and tail[1] == "--out"
                    and tail[3:] == ["--world", "--check", "40"], "wrong flash command")
            key = "flash"
        require(key not in runs, "duplicate monitored command")
        runs[key] = record
    require(runs.keys() == expected | {"flash"}, "missing monitored command")
    require(clean_record(repeat["host"]), "unmonitored cold repeat")
    runs["cold repeat"] = repeat["host"]
    for i, board in enumerate("ABBA"):
        runs[str(i)] = read(campaign / f"host-{i}-{board}.json")
    intervals = sorted((datetime.fromisoformat(r["start_utc"]), datetime.fromisoformat(r["end_utc"]),
                        key) for key, r in runs.items())
    require(all(a[1] < b[0] for a, b in zip(intervals, intervals[1:])),
            "publication and measurements overlapped")
    order = [r[2] for r in intervals]
    require(order.index(pico) < order.index("0") and order.index(pico) < order.index("flash"),
            "measurement predates publication")


def pack(out, before, after, abba, burn, views, *, repeat, hosts):
    data = acceptance.audit(before, after, abba, burn, views)
    confirmation = read(repeat)
    weave3_cold.check_repeat(after.parent, confirmation)
    records = [read(path) for path in sorted(hosts.glob("*.host.json"))]
    check_hosts(records, data["common"]["cold"], abba, confirmation)
    out.mkdir(parents=True, exist_ok=False)
    _copy(after.parent, out / "cold", ("cold.json",))
    for row in data["common"]["cold"]:
        _copy(after.parent / row["top"], out / "cold" / row["top"], COLD)
    shutil.copyfile(repeat, out / "cold/repeat.json")
    data["common"]["repeat_sha256"] = sha(repeat)
    _copy(burn, out / "flash", FLASH)
    _copy(views, out / "views", VIEWS)
    _copy(abba, out / "campaign", ("attempts.json", *acceptance.TAKE_FILES))
    log = out / "campaign/publication.json"
    log.write_text(json.dumps(records, indent=2) + "\n", encoding="utf8")
    data["common"]["publication_sha256"] = sha(log)
    for i in range(1, data["common"]["campaign"]["attempts"] + 1):
        sub = Path("attempts") / str(i)
        _copy(abba / sub, out / "campaign" / sub, acceptance.TAKE_FILES)
    telemetry = {}
    for row in _runs(data):
        board = before if row["board"] == "A" else after
        report = read(board / "report.json")
        bundle = {k: report[k] for k in ("cts", "clock", "top", "formal", "clock_paths")}
        bundle["weave3"] = True
        key = f"take-{row['order']}.zip"
        pico_trials._archive(ROOT / "build/lab" / row["take"], out / key, bundle, board)
        telemetry[key] = sha(out / key)
    data["telemetry"] = telemetry
    (out / "comparison.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf8")


def _check_take(archive, row, stats, expected, state):
    with TemporaryDirectory(prefix="weave3-replay-") as temp:
        path = Path(temp)
        report = pico_trials._unpack(archive, path)
        require(report.get("weave3") is True
                and report["formal"] == read(path / "formal/equivalence.json"),
                "changed trial schema or RedProof receipt")
        require(acceptance.receipt(path) == {k: v for k, v in stats.items() if k != "sustained"},
                "trial differs from the signed release")
        if row["board"] == "B":
            acceptance.cold_recipe(path)
        require(row["mixed"]["pulse_sources"] == stats["pulse_sources"],
                "mismatched clock source count")
        acceptance.check_activity(path, row)
        return pico_trials._check(path, row, report, expected, state)


def replay(out):
    data = read(out / "comparison.json")
    require(data["format"] == "minechip/weave3-benchmark-2", "unexpected comparison schema")
    campaign = out / "campaign"
    require(data["common"]["campaign"] == acceptance.check_campaign(campaign),
            "different host or jitter decision")
    graph = simulate.graph()
    boot = simulate.run([0] * 240, graph)
    firmware_checks.check_boot(boot)
    expected = [dict(q=r.state, out=r.lamps) for r in boot]
    require(data["common"]["edges_per_take"] == len(expected)
            and digest(expected) == data["common"]["expected_sha256"]
            and [list(s) for s in firmware_checks.led_writes(boot)] == data["common"]["led_writes"],
            "boot RTL changed")
    stats = data["boards"]
    acceptance.check_reference(stats)
    require(weave3_cold.check(out / "cold", stats["B"], portable=True) == data["common"]["cold"],
            "changed cold compilation or qualification")
    repeat = out / "cold/repeat.json"
    require(sha(repeat) == data["common"]["repeat_sha256"], "changed cold repeat")
    confirmation = read(repeat)
    weave3_cold.check_repeat(out / "cold", confirmation)
    log = campaign / "publication.json"
    require(sha(log) == data["common"]["publication_sha256"], "changed publication load")
    check_hosts(read(log), data["common"]["cold"], campaign, confirmation)
    rows = _runs(data)
    for row, original in zip(rows, read(campaign / "measurements.json"), strict=True):
        key = f"take-{row['order']}.zip"
        require(all(row[k] == value for k, value in original.items())
                and sha(out / key) == data["telemetry"][key], "changed raw take")
        audit = read(campaign / f"clock-{row['order']}-{row['board']}.json")
        require(audit["evidence_sha256"] == row["clock_evidence_sha256"]
                and audit["skew_gt"] == audit["max_gate_skew_gt"] == 0,
                "clock record does not match the archived take")
        wave = _check_take(out / key, row, stats[row["board"]], expected, list(graph.state_bits))
        require(wave == audit, "clock report differs from physical replay")
    stores, images = acceptance.check_outputs(stats, out / "flash", out / "views")
    require([list(s) for s in stores] == data["blind_stores"] and images == data["views"],
            "changed firmware or camera evidence")
    checks = acceptance.limits(stats["B"], stats["A"])
    require(all(data[k] == v for k, v in acceptance.changes(stats).items())
            and checks == data["numeric_targets"]
            and [k for k, v in checks.items() if not v] == data["failed_targets"],
            "changed benchmark decision")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT)
    parser.add_argument("--repeat", type=Path, help="include the second cold-run receipt")
    parser.add_argument("--hosts", type=Path, help="directory of release/flash *.host.json logs")
    parser.add_argument("--pack", nargs=5, type=Path, metavar=("A", "B", "ABBA", "FLASH", "VIEWS"))
    args = parser.parse_args(argv)
    if not args.pack and not (args.out / "take-0.zip").is_file():
        parser.error("missing raw telemetry, see benchmarks/wallclock/README.md")
    if args.pack:
        if not args.repeat or not args.hosts:
            parser.error("packing a complete campaign requires --repeat and --hosts")
        pack(args.out, *args.pack, repeat=args.repeat, hosts=args.hosts)
    elif args.repeat or args.hosts:
        parser.error("--repeat and --hosts require --pack")
    data = replay(args.out)
    if data["failed_targets"]:
        parser.exit(1, "FAIL | " + ", ".join(data["failed_targets"]) + "\n")
    print("PASS | Weave 3 | four 240-edge takes | blind flash | three views")


if __name__ == "__main__":
    main()
