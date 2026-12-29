"""Hold the routing iteration ceiling, seed and initial grid constant.

The two placers can spend different time per round. These are validated
channel geometries only. Use compare_compact for physically qualified runs.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from rededa import checkpoint, fabric, optimize
from rededa.pnr import compact_route, terrace

from . import build, simulate
from .compare_compact import digest, require


def geometry(doc):
    return digest({k: doc[k] for k in ("binding", "sites", "keys", "grid")})


def trial(out, mapper, schedule):
    opt = optimize.Options(
        **dict(
            build.PHYSICAL,
            grid=build.GRID,
            mapper=mapper,
            schedule=schedule,
            repair="split",
            escape=1,
        )
    )
    c = fabric.cover(simulate.graph(), mapper, 6)
    plan = fabric.plan(c, schedule)
    p = optimize.run_grid(plan, opt.grid, opt, fast_returns=True)
    p.htree = p.tree = p.buried = p.ring = p.console = True
    p.validate()
    terrace.clear(p, replay=True)
    raw = checkpoint.encode(p, mapper, schedule, opt.padding)
    raw["return_path"] = "critical"
    (out / f"{mapper}-{schedule}-route.json").write_text(
        json.dumps(raw, separators=(",", ":")), encoding="utf8"
    )
    return dict(
        mapper=mapper,
        schedule=schedule,
        grid=p.grid,
        initial_grid=opt.grid,
        rounds=opt.iters,
        seed=opt.seed,
        escape=p.escape,
        profile_cycles=opt.activity_edges,
        gates=len(c.gates),
        rows=p.plan.depth,
        rails=len(p.keys),
        steps=compact_route._steps(p),
        binding=raw["binding"],
        geometry_sha256=geometry(raw),
    )


def check(before, after):
    for field in ("initial_grid", "rounds", "seed", "escape", "profile_cycles"):
        require(before[field] == after[field], f"different {field}")
    return dict(before=before, after=after, wire_reduction=1 - after["steps"] / before["steps"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--baseline", type=Path, help="compare the rerouted original with its route.json"
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    after = trial(args.out, "compact", "compact")
    before = trial(args.out, "parity", "banked")
    if args.baseline:
        before["matches_original"] = (
            geometry(checkpoint.settings(args.baseline)) == before["geometry_sha256"]
        )
    summary = check(before, after)
    (args.out / "matched.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
    print(json.dumps(summary, indent=2))
