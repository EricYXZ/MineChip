"""Compile Ember Well with the native mapper, router and independent RedProof.

Run with python -m examples.falling.build --out build/ember-board
No game is started or installed implicitly. The manual test file contains
switch operations only. During the oscillator run the data switches stay off.
"""

import argparse
import csv
import json
from pathlib import Path

from rededa import weave
from . import generate

EDGES = 413


def programming_trace(path, patches=generate.PATCHED, *, run_edges=21):
    words = generate.program_switches(*patches) + [0] * run_edges
    with path.open("x", encoding="ascii", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["drive"])
        for word in words:
            pins = f"{word:08b}"[::-1]
            for clk in "010":
                writer.writerow([pins + clk])


def build(
    out,
    *,
    baseline=False,
    checkpoint=None,
    original=False,
    proof_engine=None,
    frontend="native",
    wall_budget=None,
    profile_edges=None,
    wide=False,
    grid=None,
    activity_wall_peak=None,
    seed=17,
    cts="buried",
):
    edges = 667 if wide else EDGES
    if wide and original:
        raise ValueError("the original 4x6 wrapper does not drive the wide panel")
    if profile_edges is None:
        profile_edges = edges
    if activity_wall_peak is None:
        activity_wall_peak = 4 if wide and not baseline and profile_edges else 0
    if baseline and activity_wall_peak:
        raise ValueError("a baseline cannot include wall tuning")
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("choose a fresh project directory")
    trace = out / "program_pins.csv"
    programming_trace(trace, patches=(0xFC, 0xF3) if wide else generate.PATCHED)
    opts = dict(
        mapper="cut4",
        topology="grid",
        schedule="balanced",
        clock_source="ring",
        cycle="capture",
        cts=cts,
        lamp_panel="8x16" if wide else "4x6",
        seed=seed,
        objective="quiet",
        repair="split",
        shrink_passes=0,
        iters=250,
        effort="normal",
        activity_edges=0 if baseline else profile_edges,
        activity_wall_peak=activity_wall_peak,
    )
    if checkpoint:
        opts["floorplan"] = str(Path(checkpoint).resolve())
    else:
        opts["grid"] = grid or ((96, 96, 16) if wide else (82, 82, 14))
    sources = generate.sources(compact=not original)
    top = generate.TOP if original else generate.COMPACT
    if wide:
        top = "serv_well8"
        sources[-1] = Path(__file__).with_name(top + ".sv")
    return weave.build(
        sources,
        top=top,
        out=out,
        offline=True,
        macro="logic",
        case_style="parallel",
        frontend=frontend,
        proof_engine=proof_engine,
        physical=opts,
        auto_edges=edges,
        power_on=True,
        return_path="column" if baseline else "critical",
        wall_budget=None if baseline else wall_budget,
        trace=trace,
        timeout_ms=120000,
        world_name="MineChip  ·  余烬井  8×16  |  SERV RV32I" if wide else "MineChip  ·  Ember Well  |  SERV RV32I",
    )


def main(*, wide=False):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--baseline", action="store_true", help="column returns without activity trimming"
    )
    parser.add_argument("--checkpoint", type=Path, help="reuse a bound grid, preserving pin order")
    parser.add_argument("--original", action="store_true", help="use the unoptimized board wrapper")
    parser.add_argument("--frontend", choices=("native", "slang"), default="native")
    parser.add_argument("--proof-engine", choices=("redproof-native", "redproof", "yosys-z3"))
    parser.add_argument("--wall-budget", type=int)
    parser.add_argument("--grid", type=weave._grid, help="XxZxBANK_COLUMNS, for a fresh route")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--cts", choices=("buried", "htree", "tree"), default="buried")
    parser.add_argument("--activity-wall-peak", type=int)
    args = parser.parse_args()
    if args.grid and args.checkpoint:
        parser.error("--grid and --checkpoint are mutually exclusive")
    result = build(**vars(args), wide=wide)
    c = result["closure"]
    print(
        json.dumps(
            dict(
                status=c["status"],
                area=c["area"],
                blocks=c["blocks"],
                period_gt=c["timing"]["oscillator_gt"],
                checked=c["formal"]["checked_bits"],
                chunk_fit=result["report"]["core"]["chunk_fit"],
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
