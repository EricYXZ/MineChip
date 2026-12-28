"""Compare two logic mappings on identical physical rules and input words."""

import csv
from pathlib import Path
from rededa.legacy import compile_design

ROOT = Path(__file__).resolve().parents[1]


def run():
    rows = []
    for top in ["full_adder", "add2", "add4", "alu", "demo"]:
        ref = None
        for engine in ["native", "yosys"]:
            out = ROOT / "build" / "benchmark" / top / engine
            l, words, r, _ = compile_design(
                ROOT / "examples" / f"{top}.sv", top, out, engine, panel="no"
            )
            if ref is not None and ref != words:
                raise AssertionError("inconsistent oracle")
            ref = words
            row = {
                "top": top,
                "engine": engine,
                "vectors": len(words),
                "gates": r["core"]["gates"],
                "stages": r["stages"],
                "blocks": len(l.blocks),
                "delay_rt": r["delay_rt"],
            }
            rows.append(row)
            print(row, flush=True)
    with (ROOT / "build/comparison.csv").open("w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=rows[0])
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    run()
