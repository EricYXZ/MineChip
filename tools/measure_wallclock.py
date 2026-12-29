"""Interleave long, isolated RUN measurements for an already qualified pair."""

from __future__ import annotations

from argparse import ArgumentParser
import json
from pathlib import Path
from types import SimpleNamespace
import shutil
import uuid

from minechip.paths import ROOT
from rededa import patterns, qualify, weave
from rededa.synth.wallclock import _sprint
from rededa.export import dump
from .verify_improvements import read, require


def setup(folder, dest, edges):
    report = read(folder, "report.json")
    receipt = read(folder, "closure.json")
    require(
        receipt["status"] == "CLOSED" and report["game"]["status"] == "PASS",
        "use a qualified board",
    )
    spec = read(folder, "osc.json")
    require(spec.get("mode", "locks") in ("locks", "mixed"), "expected a single clock")
    power_on = "reset" not in spec and read(folder, "recipe.json").get("power_on", False)
    require(power_on or "reset" in spec, "expected power-on or resettable single clock")
    key = report["game"]["lab"]
    require(len(key) == 10 and all(c in "0123456789abcdef" for c in key), "unexpected lab key")
    clean = ROOT / "build" / "lab" / ("fab_" + key) / "release"
    require(clean.is_dir(), "the matching local clean lab save is required")
    layout = read(folder, "layout.json")
    oracle = patterns.Oracle(folder, report["top"], SimpleNamespace(**read(folder, "netlist.json")))
    dest.mkdir()
    for name in ("lab.json", "layout.json", "test.txt", "place.mcfunction"):
        shutil.copyfile(folder / name, dest / name)
    if (folder / "program-rom.json").is_file():
        shutil.copyfile(folder / "program-rom.json", dest / "program-rom.json")
    weave.generate_clock_test(dest, layout, oracle, edges, spec["inputs"][:-1], power_on=power_on)
    longer = read(dest, "osc.json")
    require(longer["expected"][: len(spec["expected"])] == spec["expected"], "oracle changed")
    require(
        all(longer[k] == v for k, v in spec.items() if k not in ("expected", "pauseAfter")),
        "probe changed more than the duration",
    )
    # Keep the old capture cap for short trials. Make room for the
    # complete RUN segments on slow boards, including startup and drain.
    required = (edges + 4) * longer["period_gt"]
    require(required < 1_000_000, "reduce --edges to fit the sustained trace")
    if required >= 250_000:
        longer["sprintLimit"] = 1_000_000
        dump(dest / "osc.json", longer)
    return clean, longer


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("a", type=Path)
    p.add_argument("b", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--edges", default=240, type=int)
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    boards = {
        name: setup(folder, args.out / name, args.edges)
        for name, folder in (("A", args.a), ("B", args.b))
    }
    require(boards["A"][1]["expected"] == boards["B"][1]["expected"], "different stimuli")
    results = []
    for i, name in enumerate("ABBA"):
        clean, spec = boards[name]
        key = f"sustained_{i}_{name}_" + uuid.uuid4().hex[:8]
        place = qualify.run_lab(args.out / name, key, reload=clean, osc=True)
        status = read(place, "status.json")
        period = spec["period_gt"]
        require(
            status["status"] == "PASS"
            and status["fast"]
            and status["errors"] == 0
            and status["max_pair_skew_gt"] == status["max_lock_spread_gt"] == 0
            and status["paused_hold_gt"] >= period
            and status["qualified_edges"] == args.edges
            and status["max_period_gt"] == status["min_period_gt"] == period,
            "incomplete RUN",
        )
        measured = _sprint(place / "wallclock.csv", limit=spec.get("sprintLimit", 250_000))
        require(
            measured["mode"] == "oscillator"
            and measured["segments"] == 2
            and measured["ticks"] >= (args.edges - 2) * period,
            "incomplete RUN segments",
        )
        result = dict(
            take=place.name,
            order=i,
            board=name,
            chunks=status["chunks"],
            period_gt=period,
            edges=args.edges,
            measured_hz=measured["measured_tps"] / period,
            **measured,
        )
        if spec.get("mode") == "mixed" or (place / "program-rom.json").exists():
            from rededa.verify.mixed_clock import sustained

            source = args.a if name == "A" else args.b
            audit = sustained(source, place, expected=spec)
            require(audit["skew_gt"] == 0 and audit["pause_gt"] >= period,
                    "sustained clock audit failed")
            dump(args.out / f"clock-{i}-{name}.json", audit)
            result["clock_evidence_sha256"] = audit["evidence_sha256"]
        results.append(result)
        print(json.dumps(result), flush=True)
        dump(args.out / "measurements.json", results)


if __name__ == "__main__":
    main()
