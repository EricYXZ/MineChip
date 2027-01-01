"""Archive and independently replay PicoRV32 ABBA telemetry, without game saves.

The packer consumes a comparison already checked against both CLOSED builds.
The portable checker starts from the native RTL and the archived raw CSVs.
No Java installation, local lab directory or route database is needed to replay.
"""

from __future__ import annotations

import argparse
import json
import mmap
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from examples.picorv32 import simulate
from examples.picorv32.compare_compact import (
    architecture_record, check_architecture, digest, observations, placement_digest,
    read, require, sha, summarize,
)
from minechip.paths import ROOT
from rededa import clockaudit, qualify
from rededa.synth.wallclock import _sprint

DEFAULT = ROOT / "benchmarks/wallclock/picorv32/compact"
PART = 24 * 1024**2
RAW = (
    "status.json",
    "osc.json",
    "run-trace.csv",
    "clock-skew.csv",
    "clock-hold.csv",
    "wallclock.csv",
    "activity.csv",
)
MIXED = ("bank-pulses.csv", "gated-windows.csv", "rom-reads.csv", "program-rom.json")
BOARD = ("physical.json", "lab.json", "firmware/program.hex", "firmware/socket/binding.json")
DIE = ("route.json", "pin-map.json")
ARCHITECTURE = (
    "signoff.json", "closure.json", "recipe.json", "clock-audit.json", "fab_status.json",
    "input.sv", "constraints.json", "wallclock-model.json", "formal/redproof.json",
    "firmware/socket/redproof.json", "formal/equivalence.json",
    "states.json", "vectors.json", "trace.csv", "process.json",
    *(name + ext for name in ("placed", "reloaded")
      for ext in (".csv", "_states.csv", "_timing.csv")),
)
# A default cold compile generates vectors from the RTL. Its stimulus
# contract has no user-specified trace.csv. Keep the rest of the physical
# evidence, including both independent manual reloads and the raw masks.
WEAVE3 = tuple(name for name in ARCHITECTURE if name != "trace.csv")


def _evidence(report):
    require(not (report.get("architecture") and report.get("weave3")),
            "incompatible trial archive schemas")
    if report.get("weave3"):
        return WEAVE3
    return ARCHITECTURE if report.get("architecture") else ()


def _write(z, name, data):
    item = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
    z.writestr(item, data, compress_type=ZIP_DEFLATED, compresslevel=6)


def _contacts(path):
    """Read the layout header without materializing the final block array."""
    with path.open("rb") as source, mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as buf:
        offset = buf.find(b'\n  "blocks": [')
        # Each supported signed weave layout writes blocks last. Accept older
        # layouts with other whitespace by falling back to the JSON reader.
        if offset >= 0:
            return json.loads(buf[:offset] + b'"blocks":[]}', object_pairs_hook=clockaudit._unique)
    return read(path)


def _archive(lab, target, report, project=None):
    """Split only at byte boundaries and retain exact BOMs and line endings."""
    with ZipFile(target, "x") as z:
        _write(z, "paths.json", json.dumps(report, separators=(",", ":")).encode())
        mixed = "bank_pulses" in report.get("cts", {})
        if mixed:
            # Retain the physical proof target and just the contacts required
            # by the clock replay. Never include the decoration or world.
            layout = _contacts(project / "layout.json")
            probes = {k: layout[k] for k in (
                "clock", "top", "inputs", "outputs", "registers", "oscillator",
                "near_banks", "bank_clock", "events", "idle_state", "distributed_io",
            ) if k in layout}
            _write(z, "contacts.json", json.dumps(probes, separators=(",", ":")).encode())
            lines = (project / "test.txt").read_bytes().splitlines(keepends=True)
            _write(z, "probes.txt", b"".join(
                line for line in lines if _evidence(report) or
                line.startswith((b"state ", b"in ", b"out ", b"clock "))
            ))
        files = BOARD + (DIE if mixed and probes.get("distributed_io") else ())
        if extra := _evidence(report):
            require(mixed and probes.get("distributed_io"), "expected two mixed, bare dies")
            files += extra
        for name in RAW + (MIXED + files if mixed else ()):
            root = project if name in files else lab
            with (root / name).open("rb") as f:
                part = 0
                while data := f.read(PART):
                    _write(z, f"{name}.{part:03}", data)
                    part += 1
                require(part, f"empty {name}")


def _unpack(archive, dest):
    """Allow only the named byte streams. Never extract archive-supplied paths."""
    with ZipFile(archive) as z:
        keys = set(z.namelist())
        require(
            len(keys) == len(z.infolist())
            and sum(i.file_size for i in z.infolist()) <= 256 * 1024**2
            and all(0 < i.file_size <= PART for i in z.infolist()),
            "ambiguous or oversized trial",
        )
        report = json.loads(z.read("paths.json"), object_pairs_hook=clockaudit._unique)
        keys.remove("paths.json")
        mixed = "bank_pulses" in report.get("cts", {})
        if mixed:
            (dest / "firmware/socket").mkdir(parents=True)
            for key, name in [("contacts.json", "layout.json"), ("probes.txt", "test.txt")]:
                (dest / name).write_bytes(z.read(key))
                keys.remove(key)
            (dest / "report.json").write_text(json.dumps(report), encoding="utf8")
        die = mixed and read(dest / "layout.json").get("distributed_io")
        files = BOARD + (DIE if die else ())
        if extra := _evidence(report):
            require(die, "architecture replay needs physical probes")
            (dest / "formal").mkdir()
            files += extra
        for name in RAW + (MIXED + files if mixed else ()):
            with (dest / name).open("xb") as f:
                part = 0
                while (key := f"{name}.{part:03}") in keys:
                    block = z.read(key)
                    require(f.tell() == PART * part, f"short intermediate block in {name}")
                    f.write(block)
                    keys.remove(key)
                    part += 1
                require(part, f"missing {name}")
        require(not keys, "unexpected trial member or discontinuous stream")
        return report


def _takes(data):
    rows = {}
    for name, variant in zip("AB", ("before", "after"), strict=True):
        stats = data[variant]
        runs = stats["sustained"]["takes"]
        require(summarize(runs) == stats["sustained"], "inconsistent pooled result")
        for run in runs:
            order = run["order"]
            require(
                order not in rows
                and run["board"] == name
                and run["period_gt"] == stats["period_gt"]
                and run["chunks"] == stats["chunks"]
                and run["edges"] == 240
                and re.fullmatch(f"sustained_{order}_{name}_[0-9a-f]{{8}}(?:_retry)?", run["take"]),
                "wrong board, order or duration",
            )
            rows[order] = run
    require(
        set(rows) == set(range(4)) and "".join(rows[i]["board"] for i in range(4)) == "ABBA",
        "missing or reordered ABBA trial",
    )
    return [rows[i] for i in range(4)]


def pack(out, comparison, before, after):
    data = read(comparison)
    runs = _takes(data)
    architecture = data.get("experiment") == "architecture"
    if architecture:
        check_architecture(data)
    reports = {}
    for name, path, key in (("A", before, "before"), ("B", after, "after")):
        report = read(path / "report.json")
        require(
            sha(path / "signoff.json") == data[key]["signoff_sha256"]
            and read(path / "closure.json")["status"] == "CLOSED"
            and report["game"]["game"] == "Java 26.4",
            "mismatched CLOSED board",
        )
        if report["cts"].get("bank_pulses"):
            reports[name] = {k: report[k] for k in ("cts", "clock", "top", "formal", "clock_paths")}
            if architecture:
                bindings = read(path / "signoff.json")["bindings"]
                require(
                    architecture_record(path, data[key], data["common"]) == data[key]["architecture"]
                    and sha(path / "pico_board.zip") == data[key]["archive_sha256"]
                    and sha(path / "layout.json") == bindings["layout.json"],
                    "unmatched architecture evidence",
                )
                reports[name]["architecture"] = True
            continue
        reports[name] = dict(
            cts={k: report["cts"][k] for k in ("insertion_rt", "skew_rt")},
            clock_paths={
                n: {k: path[k] for k in ("master_rt", "slave_rt")}
                for n, path in report["clock_paths"].items()
            },
        )
    out.mkdir(parents=True, exist_ok=False)
    archives = {}
    for row in runs:
        key = f"take-{row['order']}.zip"
        project = before if row["board"] == "A" else after
        _archive(ROOT / "build/lab" / row["take"], out / key, reports[row["board"]], project)
        archives[key] = sha(out / key)
    data["telemetry"] = archives
    (out / "comparison.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf8")


def _check(source, run, report, expected, names):
    ev = clockaudit._Evidence(source)
    status = ev.json("status.json")
    spec = ev.json("osc.json")
    period = spec["period_gt"]
    require(
        status["status"] == "PASS"
        and status["fast"] and status["reload"] and status["errors"] == 0
        and status["qualified_edges"] == len(expected)
        and status["max_pair_skew_gt"] == status["max_lock_spread_gt"] == 0
        and status["chunks"] == run["chunks"]
        and spec["expected"] == expected
        and spec["inputs"] == "0" * 9
        and [r["name"] for r in spec["registers"]] == names
        and period == run["period_gt"] and spec["pauseAfter"] == 120,
        "wrong trace, inputs, clock, register order or qualification",
    )
    if spec.get("mode") == "mixed":
        from rededa.verify import mixed_clock

        wave = pause = mixed_clock.sustained(source, source, expected=spec)
        clock_sha = wave["evidence_sha256"]
        require(wave["max_gate_skew_gt"] == 0 and wave["program_rom"]["samples"] == 240
                and all(wave[k] == v for k, v in run["mixed"].items()), "wrong write aperture")
    else:
        cycles, _ = clockaudit._cycles(ev, spec, status, 24, period, 120)
        wave = clockaudit._locks(ev, spec, report, cycles, 120, period)
        pause = clockaudit._hold(ev, spec, status, cycles, 120, period, wave["insertion_gt"])
        clock_sha = ev.sha.hexdigest()
    require(
        wave["skew_gt"] == 0 and wave["lock_pairs"] == run["lock_pairs"]
        and pause["pause_gt"] >= period and clock_sha == run["clock_evidence_sha256"],
        "clock evidence changed",
    )
    measured = _sprint(source / "wallclock.csv", limit=spec.get("sprintLimit", 250000))
    require(
        all(measured[k] == run[k] for k in measured)
        and measured["segments"] == 2 and measured["mode"] == "oscillator"
        and measured["ticks"] >= 238 * period
        and run["measured_hz"] == measured["measured_tps"] / period,
        "changed or incomplete wallclock trace",
    )
    activity = qualify.measure(source / "activity.csv")
    require(
        activity["tests"] == 2 and activity["dust_changes"] == 0
        and sha(source / "activity.csv") == run["activity_sha256"]
        and all(activity[k] == run[k] for k in ("changes", "neighbor_calls", "peak")),
        "activity mismatch",
    )
    return wave


def replay(out, *, selected_route=None):
    data = read(out / "comparison.json")
    candidate = None
    architecture = data.get("experiment") == "architecture"
    if architecture:
        check_architecture(data)
    elif data["before"]["schedule"] == "clustered":
        require(
            data["after"]["schedule"] == "clustered" and "decision" in data
            and not data["decision"].get("matched_architecture"),
            "clustered comparison requires an explicit decision",
        )
    graph = simulate.graph()
    expected = [dict(q=r.state, out=r.lamps) for r in simulate.run([0] * 240, graph)]
    require(digest(expected) == data["common"]["sustained_boot"]["expected_sha256"], "RTL drift")
    for run in _takes(data):
        key = f"take-{run['order']}.zip"
        require(sha(out / key) == data["telemetry"][key], f"{key} checksum mismatch")
        with TemporaryDirectory(prefix="pico-replay-") as tmp:
            report = _unpack(out / key, Path(tmp))
            require(report.get("architecture", False) is architecture,
                    "architecture marker differs from the archived test")
            if architecture:
                board = data["before" if run["board"] == "A" else "after"]
                require(
                    report["formal"] == read(Path(tmp) / "formal/equivalence.json")
                    and architecture_record(Path(tmp), board, data["common"]) == board["architecture"],
                    "architecture proof, configuration, or gate contract changed",
                )
                require(
                    observations(Path(tmp), ("placed", "reloaded"))
                    == data["common"]["manual_observations"],
                    "different manual program or observations",
                )
            if "mixed" in run:
                board = data["before" if run["board"] == "A" else "after"]
                require(report["formal"]["physical_graph_sha256"] == board["physical_graph_sha256"]
                        and report["formal"]["rtl_sha256"] == data["common"]["rtl_sha256"],
                        "wrong physical graph or RTL for gated take")
                if board.get("distributed_io"):
                    route = read(Path(tmp) / "route.json")
                    require(sha(Path(tmp) / "route.json") == board["route_sha256"]
                            and sha(Path(tmp) / "pin-map.json") == board["pin_map_sha256"]
                            and route["fast_trunk"] is board["fast_trunk"]
                            and route.get("distributed_io") is True
                            and placement_digest(route) == board["placement_sha256"],
                            "distributed die geometry changed")
                    if selected_route and data.get("decision", {}).get("winner") == run["board"]:
                        candidate = (Path(tmp) / "route.json").read_bytes()
            _check(Path(tmp), run, report, expected, list(graph.state_bits))
        print(f"PASS | {key} | {run['ticks']} GT | {run['measured_hz']:.6f} Hz", flush=True)
    a, b = (data[k]["sustained"]["hz"] for k in ("before", "after"))
    require(data["ratio"]["sustained_frequency"] == b / a, "incorrect speedup")
    if "decision" in data:
        from rededa.synth.wallclock import measured_choice

        observed = measured_choice(data["before"]["sustained"], data["after"]["sustained"],
                                   data["decision"]["max_peak_per_gt"])
        require(all(data["decision"][k] == v for k, v in observed.items()),
                "wallclock selection differs from measured traces")
        if data["before"]["schedule"] == "clustered" and not architecture:
            check_selection(data)
    if selected_route is not None:
        require(candidate and (data["decision"].get("matched_route") or architecture)
                and data["before"]["schedule"] == data["after"]["schedule"] == "clustered",
                "a measured architecture or matched interconnect with an eligible route is required")
        selected_route.parent.mkdir(parents=True, exist_ok=True)
        with selected_route.open("xb") as f:
            f.write(candidate)
    print(f"PASS | ABBA | {a:.6f} -> {b:.6f} Hz | {b / a:.4f}x")


def check_selection(data):
    a, b, pick = (data[k] for k in ("before", "after", "decision"))
    winner = {"A": a, "B": b}.get(pick["winner"])
    require(
        pick["matched_route"] and not a["fast_trunk"] and b["fast_trunk"]
        and not a["wall_returns"] and not a["rail_blocks"] and b["rail_blocks"]
        and all(a[k] == b[k] for k in ("placement_sha256", "pin_map_sha256", "chunks"))
        and pick["selected_route_sha256"] == (winner and winner["route_sha256"]),
        "different die, reordered interconnects or mismatched route selection",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT)
    parser.add_argument("--pack", type=Path, nargs=3, metavar=("COMPARISON", "A", "B"))
    parser.add_argument("--selected-route", type=Path, help="write the winning die route after replay")
    args = parser.parse_args()
    if not args.pack and not (args.out / "take-0.zip").is_file():
        parser.error("missing raw telemetry, see benchmarks/wallclock/README.md")
    if args.pack:
        pack(args.out, *args.pack)
    replay(args.out, selected_route=args.selected_route)


if __name__ == "__main__":
    main()
