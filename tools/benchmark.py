"""Compare two native mapping algorithms on the same Weave 3 fabric."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
from tempfile import mkdtemp

from rededa import closure, optimize, weave

ROOT = Path(__file__).resolve().parents[1]
DESIGNS = ("full_adder", "add2", "add4", "alu", "demo")


def run(root=None):
    """Keep every routed candidate and avoid overwriting signed historical data."""
    if root is None:
        base = ROOT / "build" / "benchmark"
        base.mkdir(parents=True, exist_ok=True)
        root = Path(mkdtemp(prefix="weave3-", dir=base))
    else:
        root = Path(root)
        root.mkdir(parents=True, exist_ok=False)
    rows = []
    for top in DESIGNS:
        reference = None
        for mapper in ("factor", "cut4d"):
            out = root / top / mapper
            report = weave.compile_chip(
                [ROOT / "examples" / f"{top}.sv"],
                top,
                out,
                optimize.Options(mapper=mapper),
                display=False,
            )
            vectors = json.loads((out / "vectors.json").read_bytes())
            if reference is not None and reference != vectors:
                raise ValueError(f"{top} mappings received different stimulus")
            reference = vectors
            timing = closure.preflight(out, derive=True)["timing"]
            if report["formal"]["status"] != "PROVED" or timing["status"] != "PASS":
                raise ValueError(f"{top} {mapper} did not pass independent verification")
            row = dict(
                top=top, engine=report["engine"], mapper=mapper,
                vectors=len(vectors), gates=report["core"]["gates"],
                stages=report["stages"], blocks=report["blocks"],
                volume=report["volume"], delay_rt=report["delay_rt"],
                dust=report["max_dust"],
            )
            rows.append(row)
            print(row, flush=True)
    path = root / "comparison.csv"
    with path.open("x", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(path)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="new directory for the benchmark and routes")
    run(parser.parse_args().out)
