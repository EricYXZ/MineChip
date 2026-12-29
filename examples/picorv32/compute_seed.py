"""Create a deterministic grouped, gated compute route from the original RV32I sources."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rededa.pnr import checkpoint, clustered, compact_route, near_place, near_rom
from rededa.synth import storage_cut
from . import firmware, simulate


def routed(
    *,
    grid=(153, 149, 27),
    seed=27,
    iters=790,
    target=4.75,
    cover="grouped",
    copper=6,
    output_rows=None,
    progress=None,
):
    g = near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP, adder="auto")
    cut = storage_cut.split(g, toggle_count=copper)
    c = storage_cut.map_partition(cut, cover=cover)
    c.field_target = target
    plan = clustered.schedule(c)
    order = None
    if output_rows is not None:
        from rededa.pnr import output_face

        order = output_face.permutation(c, grid, output_rows)
    return near_place.route(
        plan,
        grid,
        seed=seed,
        iters=iters,
        escape=3,
        distributed=True,
        progress=progress,
        permutation=order,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--grid", default="153x149x27")
    parser.add_argument("--seed", type=int, default=27)
    parser.add_argument("--iters", type=int, default=790)
    parser.add_argument("--target", type=float, default=4.75)
    parser.add_argument("--cover", choices=("shared", "grouped", "native"), default="grouped")
    parser.add_argument("--copper", type=int, choices=range(1, 7), default=6)
    parser.add_argument(
        "--output-rows",
        type=int,
        choices=(1, 2),
        help="reserve one or two contiguous rows for the 24 registered outputs",
    )
    args = parser.parse_args(argv)
    if not 0.5 <= args.target <= 32 or not 1 <= args.iters <= 65536:
        parser.error("invalid field density or iteration count")
    if args.out.exists():
        parser.error("select a new route file")
    grid = tuple(map(int, args.grid.split("x")))
    if len(grid) != 3 or not all(0 < axis <= 512 for axis in grid):
        parser.error("supply positive nx x nz x columns")

    def progress(phase, p):
        print(f"{phase} | {compact_route._steps(p)} steps | {p.collisions} overlaps", flush=True)

    p = routed(
        grid=grid,
        seed=args.seed,
        iters=args.iters,
        target=args.target,
        cover=args.cover,
        copper=args.copper,
        output_rows=args.output_rows,
        progress=progress,
    )
    data = checkpoint.encode(p, "compact", "clustered", 1)
    args.out.parent.mkdir(exist_ok=True, parents=True)
    with args.out.open("x", encoding="utf8", newline="\n") as f:
        json.dump(data, f)
    print(
        f"{args.cover} | {len(p.plan.c.gates)} gates | {len(data['toggles'])} copper TFFEs | {args.out}"
    )


if __name__ == "__main__":
    main()
