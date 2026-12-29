"""Reprove the expansion projects and compare held-out PPA trials.

Run against local build directories. Only measurements and digests are exported.
No install, external service or Java launch is needed for verification.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rededa.synth import wallclock
from rededa.verify import cycle_activity, lvs
from .verify_improvements import read, require, row, table


BOARDS = (
    "gt/mem",
    "gt/dual",
    "gt/three",
    "gt/sweep",
    "gt/mixed",
    "clock/bulb_bank-standard",
    "clock/bulb_bank-bulb",
    "clock/soc-ring",
    "clock/mailbox",
    "link/wide-linked",
    "link/cpu1",
    "link/cpu2",
    "link/parallel",
    "link/three",
    "cc/add4auto",
    "cc/vector_paritybase",
    "cc/vector_parityauto",
    "rt/back",
    "rt/dual_port_ram1",
    "hex/trial1/fade",
    "hex/trial1/wrap",
    "hex/trial1/join",
    "hex/trial1/parallel",
    "clock/guard-69-r2",
    "ppa/pads1",
    "ppa/trunk1",
)
PAIRS = (("cc/vector_paritybase", "cc/vector_parityauto"), ("ppa/pads1", "ppa/trunk1"))


def performance(folder):
    report = read(folder, "report.json")
    layout = read(folder, "layout.json")
    reference = wallclock.load()
    physical = lvs.extract(layout)
    clock = (physical.stats["cts"].get("source") or {}).get("period_gt")
    window = clock or report["period_gt"]
    predicted = wallclock.forecast(
        cycle_activity.predict_layout(layout, physical, window, edges=8), window, reference
    )
    measurement = wallclock.measured(folder, report)
    require(measurement is not None, f"{folder}: missing accelerated trial")
    if report.get("objective") == "wallclock":
        require(
            report["wallclock"] == wallclock.observe(folder, report, predicted),
            f"{folder}: archived prediction or measured time changed",
        )
    return dict(
        rtl_sha256=report["formal"]["rtl_sha256"],
        graph_sha256=report["formal"]["physical_graph_sha256"],
        vectors=report["game"]["vectors_per_run"],
        period_gt=predicted["period_gt"],
        nominal_hz=predicted["nominal_hz"],
        preview=predicted["events"],
        peak_per_gt=predicted["peak_per_gt"],
        chunks=predicted["chunks"],
        block_entities=predicted["block_entities"],
        relative_cost=predicted["relative_cost"],
        estimated_hz=predicted["estimated_hz"],
        measured_hz=measurement["measured_tps"] / predicted["period_gt"],
        **measurement,
    )


def check_pair(root, a, b):
    rows = {name: performance(root / name) for name in (a, b)}
    before, after = rows.values()
    require(before["rtl_sha256"] == after["rtl_sha256"], "different sources")
    for file in ("vectors.json", "process.json"):
        require(read(root / a, file) == read(root / b, file), f"different {file}")
    return dict(
        boards=rows,
        same_order=(before["estimated_hz"] < after["estimated_hz"])
        == (before["measured_hz"] < after["measured_hz"]),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    records = []
    for name in BOARDS:
        result = row(name, args.root / name)
        require(result["status"] == "CLOSED", f"{name}: missing Java qualification")
        records.append(result)
        print(f"PASS | {name}", flush=True)
    pairs = [check_pair(args.root, *names) for names in PAIRS]
    if args.output:
        args.output.mkdir(exist_ok=True, parents=True)
        (args.output / "expansion.csv").write_text(table(records), encoding="utf8", newline="\n")
        (args.output / "wallclock-trials.json").write_text(
            json.dumps(
                dict(model=wallclock.load()["samples_sha256"], pairs=pairs),
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf8",
            newline="\n",
        )
    print(
        f"{len(records)} CLOSED | {sum(p['same_order'] for p in pairs)}/{len(pairs)} matched rankings"
    )


if __name__ == "__main__":
    main()
