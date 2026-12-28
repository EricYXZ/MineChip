"""Reproduce a folded SERV core or self-contained board directly from local RTL.

This is a benchmark-tuned search schedule. It contains grid/seed choices and
move controls, no bank bit placement, gate truth table, voxel or saved route.
Use --top serv_counter or --top serv_beacon to add the local board wrapper.
No game, download, solver service or pickle input is used. Run from the
RedstoneEDA source tree with Python 3.11+.

    python benchmarks/reference/compact.py --rtl path/to/serv/rtl

The resulting numbers concern *only* the unframed core. A separate formal
proof, I/O assembly and live-world acceptance are still required for release.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))

from rededa import checkpoint, fabric, lvs, negotiated, rtl
from rededa.refine import Pass, compact
from rededa.refine import build_native as build_native
from rededa.refine import decode as decode
from rededa.refine import encode as encode
from rededa.refine import refine as refine
from rededa.refine import rescale as rescale
from rededa.voxel import Chip

# Keep the best intermediate *infeasible* state when changing grid sizes.
# Only the last image is allowed to go through the physical compiler.
FIRST_FIT = (
    Pass(64, 60, 9, 400),
    Pass(62, 59, 9, 600),
    Pass(60, 58, 9, 600),
    Pass(59, 57, 9, 600),
    Pass(58, 56, 9, 600),
    Pass(56, 56, 41, 950),
    Pass(55, 56, 33, 950),
    Pass(52, 55, 237, 950),
    Pass(52, 54, 77, 950),
    Pass(52, 53, 47, 950),
    Pass(52, 53, 33, 1000, 2, 1, 0, 18, 17, 6, 14, 9),
    Pass(52, 53, 11, 900, 2, 1, 0, 18, 17, 6, 14, 9),
)
DENSE = FIRST_FIT + (
    Pass(52, 52, 535, 825, 2, 1, 0, 18, 25, 11, 16, 11),
    Pass(52, 52, 113, 690, 0, 2, 1, 18, 17, 8, 9, 15),
    Pass(52, 52, 904, 825, 0, 1, 2, 18, 25, 11, 9, 15),
)
AREA = DENSE + (
    Pass(52, 51, 832, 825, 2, 2, 1, 18, 17, 6, 7, 11),
    Pass(52, 51, 384, 940, 2, 1, 2, 8, 17, 11, 12, 9),
    Pass(52, 51, 557, 690, 2, 4, 0, 18, 17, 8, 14, 11),
    Pass(52, 51, 845, 690, 0, 4, 2, 18, 17, 8, 9, 9),
    Pass(52, 51, 495, 690, 2, 4, 0, 18, 25, 11, 14, 11),
    Pass(52, 51, 55, 690, 2, 4, 1, 18, 17, 6, 12, 11),
    Pass(52, 51, 365, 570, 2, 4, 0, 8, 25, 11, 9, 11),
    Pass(52, 51, 475, 690, 0, 2, 0, 18, 17, 6, 7, 11),
    Pass(52, 51, 439, 570, 2, 4, 1, 18, 17, 6, 14, 15),
    Pass(52, 50, 840, 940, 2, 4, 1, 8, 25, 4, 16, 15),
    Pass(52, 50, 819, 825, 2, 2, 1, 18, 17, 6, 7, 15),
    Pass(52, 50, 929, 570, 2, 1, 0, 8, 17, 8, 14, 9),
    Pass(52, 50, 586, 825, 2, 1, 1, 8, 17, 6, 7, 9),
)
SCHEDULES = {
    "quick": FIRST_FIT[:1],
    "first_fit": FIRST_FIT,
    "dense": DENSE,
    "area": AREA,
}


def seed(files, top="serv_top", recipe=None, replay=None):
    design = rtl.read_design(
        files,
        top,
        parameters={"WITH_CSR": 0, "W": 1} if top == "serv_top" else None,
        adder="auto",
    )
    seed_config = (
        recipe["initial"]
        if recipe
        else {"grid": [64, 60, 13], "seed": 9, "rounds": 1500, "escape": 1}
    )
    circuit = fabric.cover(design, "cut4d")
    plan = fabric.plan(circuit, late="balanced")
    if replay is not None:
        if (
            replay["grid"] != [52, 53, 13]
            or replay.get("front")
            or replay["padding"] != 1
        ):
            raise ValueError(
                "the narrow profile requires the 52 x 53 folded counter checkpoint"
            )
        return negotiated.Packed(plan, *replay["grid"], padding=1, checkpoint=replay)
    return negotiated.Packed(
        plan,
        *seed_config["grid"],
        seed=seed_config["seed"],
        iters=seed_config["rounds"],
        padding=1,
        diagnose=True,
        escape=seed_config["escape"],
        spread=True,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rtl", type=Path, default=ROOT / "examples/serv/rtl")
    parser.add_argument(
        "--top", choices=("serv_top", "serv_counter", "serv_beacon"), default="serv_top"
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--narrow-from",
        type=Path,
        help="Start the 52x51 counter experiment from its validated 52x53 route.json",
    )
    parser.add_argument("--profile", choices=list(SCHEDULES), default="area")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify the measured RTL and voxel digests for the area profile",
    )
    options = parser.parse_args()
    if options.narrow_from and (
        options.top != "serv_counter" or options.profile != "area"
    ):
        parser.error("--narrow-from requires --top serv_counter --profile area")
    if options.check and options.profile != "area":
        parser.error("--check requires --profile area")
    files = [
        f
        for f in sorted(options.rtl.glob("serv_*.v"))
        if f.name != "serv_synth_wrapper.v"
    ]
    if not files:
        parser.error(f"No SERV modules found in {options.rtl}")
    recipe = None
    if options.top != "serv_top":
        if options.profile not in ("quick", "area"):
            parser.error("board profiles are quick and area")
        files.append(ROOT / "examples/board/serv_board.sv")
        recipe = json.loads((HERE / "compact_boards.json").read_text(encoding="utf8"))[
            options.top
        ]
        stages = tuple(Pass(*row) for row in recipe["passes"])
        if options.profile == "quick":
            stages = stages[: recipe["quick_steps"]]
    else:
        stages = SCHEDULES[options.profile]
    name = options.top if recipe else "compact"
    if options.narrow_from:
        name += "_narrow"
    out = (options.out or ROOT / "build/reference" / name).resolve()
    out.mkdir(exist_ok=True, parents=True)
    stats = []

    def progress(j, step, p, elapsed):
        row = {
            "pass": j,
            "settings": asdict(step),
            "projected_length": p.estimate()[1],
            "incidences": p.collisions,
            "conductor_length": p.length,
            "seconds": round(elapsed, 3),
        }
        stats.append(row)
        print(
            f"{j:2d} | {step.nx}x{step.nz} | incidences {p.collisions:3d} | "
            f"conductor {p.length} | {elapsed:.2f}s",
            flush=True,
        )
        (out / "steps.json").write_text(
            json.dumps(stats, indent=2) + "\n", encoding="utf8"
        )

    replay = checkpoint.settings(options.narrow_from) if options.narrow_from else None
    plan = seed(files, options.top, recipe, replay)
    print("seed", plan.grid, len(plan.keys), "incidences", plan.collisions, flush=True)
    if options.narrow_from:
        from benchmarks.reference import narrow

        limits = None
        for i, row in enumerate(narrow.PASSES):
            if i == 7:
                limits = narrow.stagger(plan)
            if i == 9:
                limits = None
            step = Pass(*row)
            start = time.perf_counter()
            plan = compact(plan, out, (step,), allow_congested=True, limits=limits)
            progress(i + 1, step, plan, time.perf_counter() - start)
        details = narrow.repair(plan)
        (out / "window.json").write_text(
            json.dumps(details, indent=2) + "\n", encoding="utf8"
        )
        print("window | incidences", plan.collisions, details, flush=True)
    else:
        plan = compact(plan, out, stages, progress=progress)
    data = checkpoint.encode(plan, "cut4d", "balanced", 1)
    route = out / "route.json"
    route.write_text(json.dumps(data, separators=(",", ":")) + "\n", encoding="utf8")
    # Rebuild the schedule, including all register and landing-buffer contacts,
    # and make the measured geometry from the JSON readback, not the live plan.
    restored = checkpoint.settings(route)
    plan = negotiated.Packed(
        fabric.plan(plan.plan.c, late="balanced"),
        *restored["grid"],
        padding=restored["padding"],
        checkpoint=restored,
    )
    process = json.loads((ROOT / "src/minechip/pdk/weave26.json").read_text(encoding="utf8"))
    chip = Chip(plan, process, base=68)
    layout = {
        "inputs": chip.inputs,
        "outputs": chip.outputs,
        "registers": chip.registers,
        "clock": chip.clock,
        "oscillator": chip.oscillator,
    }
    physical = lvs.extract(layout, chip.blocks)
    materials = Counter(s.partition("[")[0] for s in chip.blocks.values())
    digest = hashlib.sha256(
        json.dumps(
            sorted((*q, s) for q, s in chip.blocks.items()), separators=(",", ":")
        ).encode()
    ).hexdigest()
    metrics = {
        "top": options.top,
        "configuration": {"WITH_CSR": 0, "W": 1},
        "profile": "narrow" if options.narrow_from else options.profile,
        "grid": plan.grid,
        "size": chip.size,
        "area": chip.area,
        "volume": chip.volume,
        "blocks": len(chip.blocks),
        "dust": materials["redstone_wire"],
        "materials": materials,
        "delay_rt": physical.stats["delay_rt"],
        "extracted_nodes": len(physical.graph["nodes"]),
        "scope": "Unframed folded core through voxel extraction. Formal proof and game acceptance run separately.",
        "blocks_sha256": digest,
        "rtl_sha256": {
            f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files
        },
    }
    print(
        chip.size,
        chip.area,
        chip.volume,
        len(chip.blocks),
        metrics["delay_rt"],
        digest,
        flush=True,
    )
    (out / "metrics.json").write_text(
        json.dumps(metrics, indent=2) + "\n", encoding="utf8"
    )
    if options.check:
        receipt = json.loads((HERE / "compact_metrics.json").read_text(encoding="utf8"))
        if recipe:
            receipt = {
                **recipe["narrow" if options.narrow_from else "reference"],
                "rtl_sha256": {
                    **receipt["rtl_sha256"],
                    "serv_board.sv": recipe["board_sha256"],
                },
            }
        differences = [
            key
            for key in (
                "rtl_sha256",
                "blocks_sha256",
                "size",
                "materials",
                "delay_rt",
                "extracted_nodes",
            )
            if metrics[key] != receipt[key]
        ]
        if differences:
            raise ValueError(f"reference mismatch in {', '.join(differences)}")
        print("MATCH | RTL, block coordinates, states, materials and extraction")


if __name__ == "__main__":
    main()
