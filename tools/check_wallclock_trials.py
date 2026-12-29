"""Replay the timing arithmetic for all held-out trials without a game install."""

from __future__ import annotations

import argparse
from pathlib import Path
import json
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_DEFLATED

from rededa.synth import wallclock
from .verify_expansion import PAIRS
from .verify_improvements import require


ROOT = Path(__file__).resolve().parents[1]
TRIALS = ROOT / "benchmarks" / "wallclock"
SHORT = ROOT / "benchmarks" / "improvements" / "wallclock-trials.json"


def read(path):
    return json.loads(path.read_bytes())


def archive(root, dest):
    """Store only non-executable timing/status records, no worlds or commands."""
    measurements = read(root / "ppa/sustained/measurements.json")
    require(len(measurements) == 4, "missing sustained trial")
    with ZipFile(dest, "x", compression=ZIP_DEFLATED, compresslevel=9) as z:
        for index, (a, b) in enumerate(PAIRS):
            for i, rel in enumerate((a, b)):
                prefix = "osc-" if index else "reloaded_"
                for suffix in ("wallclock.csv", "status.json"):
                    z.write(root / rel / (prefix + suffix), f"short-{index}-{i}/{suffix}")
        for i, item in enumerate(measurements):
            name = item["take"]
            require(re.fullmatch(r"sustained_[0-3]_[AB]_[0-9a-f]{8}", name), "invalid local run ID")
            for suffix in ("wallclock.csv", "status.json"):
                z.write(ROOT / "build/lab" / name / suffix, f"long-{i}/{suffix}")
    return measurements


def verify(source=TRIALS):
    model = wallclock.load()
    short = read(SHORT)
    require(short["model"] == model["samples_sha256"], "different cost calibration")
    sustained = read(source / "sustained.json")
    require([m["board"] for m in sustained] == list("ABBA"), "wrong run order")
    with ZipFile(source / "trials.zip") as z, TemporaryDirectory() as tmp:
        require(
            len(z.infolist()) == 16 and z.testzip() is None, "missing or corrupt timing evidence"
        )

        def check(name, entry):
            status = json.loads(z.read(name + "/status.json"))
            require(
                status["status"] == "PASS"
                and status["fast"]
                and not status["build_only"]
                and status["errors"] == 0,
                "unsuccessful or unaccelerated Java run",
            )
            path = Path(tmp) / "measurement.csv"
            path.write_bytes(z.read(name + "/wallclock.csv"))
            observed = wallclock._sprint(path)
            require(all(observed[k] == entry[k] for k in observed), "timestamp mismatch")
            if observed["mode"] == "oscillator":
                require(
                    status["min_period_gt"] == entry["period_gt"] == status["max_period_gt"]
                    and status["qualified_edges"] == entry.get("edges", 24)
                    and observed["segments"] == 2,
                    "wrong edge count or oscillator period",
                )
            else:
                require(
                    status["total_vectors"] == entry["vectors"] == observed["segments"],
                    "incomplete vector capture",
                )
            require(
                observed["measured_tps"] / entry["period_gt"] == entry["measured_hz"],
                "measured rate differs",
            )

        for index, names in enumerate(PAIRS):
            pair = short["pairs"][index]
            a, b = (pair["boards"][k] for k in names)
            require(a["rtl_sha256"] == b["rtl_sha256"], "different original sources")
            for i, trial in enumerate((a, b)):
                check(f"short-{index}-{i}", trial)
                events = {
                    **trial["preview"],
                    **{k: trial[k] for k in ("peak_per_gt", "chunks", "block_entities")},
                }
                predicted = wallclock.estimate(events, trial["period_gt"], model)
                require(
                    all(
                        trial[k] == predicted[k]
                        for k in ("estimated_hz", "nominal_hz", "relative_cost")
                    ),
                    "forecast differs",
                )
            same = (a["estimated_hz"] < b["estimated_hz"]) == (a["measured_hz"] < b["measured_hz"])
            require(same == pair["same_order"], "inconsistent short-run ordering")
        for i, trial in enumerate(sustained):
            check(f"long-{i}", trial)
            require(
                trial["order"] == i
                and trial["edges"] == 240
                and trial["period_gt"] == (a if trial["board"] == "A" else b)["period_gt"],
                "wrong extended trial",
            )

        def pooled(side):
            values = [m for m in sustained if m["board"] == side]
            return (
                sum(m["ticks"] for m in values)
                * 1e9
                / sum(m["elapsed_ns"] for m in values)
                / values[0]["period_gt"]
            )

        return dict(
            short_order=[p["same_order"] for p in short["pairs"]],
            pads_hz=pooled("A"),
            rail_hz=pooled("B"),
            long_order=(pooled("A") < pooled("B")) == (a["estimated_hz"] < b["estimated_hz"]),
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path, help="root of verified expansion projects")
    p.add_argument("--out", type=Path, default=TRIALS)
    args = p.parse_args()
    if args.archive:
        args.out.mkdir(parents=True, exist_ok=True)
        items = archive(args.archive, args.out / "trials.zip")
        (args.out / "sustained.json").write_text(
            json.dumps(items, sort_keys=True, indent=2) + "\n", encoding="utf8", newline="\n"
        )
    print(json.dumps(verify(args.out), indent=2))


if __name__ == "__main__":
    main()
