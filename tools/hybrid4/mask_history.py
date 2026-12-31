"""Reopen earlier apparent successes using their original per-gate recordings.

The admission protocol changed after the first single-read and dual-read
experiments. Preserve the historical decision and independently derive the
new result, without editing the cold chain, exposure or selection.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import lab_io as io, m2, rf_trace


def classify(old, control):
    require(old in ("PASS", "REDESIGN") and control["status"] in ("PASS", "FAIL")
            and len(control["stages"]) == 4
            and [x["stage"] for x in control["stages"]] == list(range(4)), "incomplete mask trial")
    bad = False
    for row in control["stages"]:
        expected, observed, extra, missing = (row[k] for k in
            ("expected", "observed", "unexpected", "missing"))
        require(expected > 0 and observed >= extra >= 0 and 0 <= missing <= expected
                and expected - missing == observed - extra, "inconsistent mask event totals")
        bad |= bool(extra or missing)
    require(bad == (control["status"] == "FAIL"), "inconsistent read-edge decision")
    return "REDESIGN" if bad else old


def run(folder, source, *, replay=False):
    folder, source = Path(folder), Path(source)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    selected = io.read(source / "selection.json")
    require(selected["format"] == m2.PROTOCOL and selected["base"] == io.BASE
            and "read_control_proof" not in selected, "not a pre-mask admission")
    pair = m2._plan(source, selected["dimensions"], replay=True, reprove=True)
    original = m2._measure(source, pair, True)
    archived = source / original["releases"]["B"]["name"]
    result = rf_trace.check(pair["B"][1], archived)
    old = original["classification"]
    report = dict(
        format="minechip/retrospective-read-1", status=classify(old, result),
        historical=old, material=digest(source / "selection.json"),
        original_result=digest(source / "result.json"), cold=digest(archived / "result.json"),
        dimensions=selected["dimensions"], read_controls=result,
    )
    return io.freeze(folder / "result.json", report, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    result = run(args.folder, args.source, replay=args.replay)
    print(result["dimensions"], result["historical"], "->", result["status"])
    for row in result["read_controls"]["stages"]:
        print(row["stage"], row["expected"], row["observed"], row["unexpected"], row["missing"])


if __name__ == "__main__":
    main()
