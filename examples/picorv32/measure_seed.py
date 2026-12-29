"""Re-extract a PicoRV32 routing seed in a fixed, conservative clock fixture."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from minechip.paths import PROCESS
from rededa import lvs, padcheck, wallgrid, weave
from rededa.pnr import (
    checkpoint,
    chunk_fit,
    cluster_timing,
    clustered,
    compact_compound,
    compact_route,
    die_refine,
    near_place,
    near_rom,
    voxel,
)
from rededa.synth import storage_cut
from . import firmware, simulate


def load_route(path):
    raw = checkpoint.settings(path)
    g = near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP, adder="auto")
    cut = storage_cut.split(g, toggle_count=len(raw["toggles"]))
    if list(cut.toggles) != raw["toggles"]:
        raise ValueError("mismatched copper group")
    core = storage_cut.map_partition(cut, cover=raw["cluster_cover"])
    pack = near_place.route(clustered.schedule(core), raw["grid"], replay=raw)
    pack.stacked = True
    return pack


def measure(path, *, critical=False, rounds=0, save_route=None):
    pack = load_route(path)
    print(
        "route",
        [compact_route._steps(p) for p in (pack, pack.ingress)],
        "estimated worst RT",
        cluster_timing.Paths(pack).worst(),
        flush=True,
    )
    if critical:
        pack = die_refine.reserve_caps(pack)
    if rounds:
        pack = cluster_timing.improve(pack, rounds=rounds)
    if critical:
        pack = cluster_timing.repair_caps(pack)
        print("caps", pack.cap_repair, "worst RT", cluster_timing.Paths(pack).worst(), flush=True)
    if save_route is not None:
        data = checkpoint.encode(pack, "compact", "clustered", 1)
        if critical:
            data["return_path"] = "critical"
        with save_route.open("x", encoding="utf8", newline="\n") as stream:
            json.dump(data, stream)
    chip = voxel.Chip(pack, weave.load_process(PROCESS), "pads", 104, 480)
    compound = compact_compound.apply(chip, min_shared=1, max_extra_rt=3)
    walls = 0
    if critical:
        chosen, timing = wallgrid.select_critical(chip, "capture", None, 0)
        print("wall timing", timing, flush=True)
        walls = wallgrid.retrofit(chip, chosen).get("converted", 0)
        if walls != len(chosen):
            raise ValueError("unapplied critical wall")
    chip.refresh()
    print("assembled", len(chip.blocks), chip.size, flush=True)
    result = lvs.extract(vars(chip), chip.blocks)
    pads = padcheck.verify(vars(chip), result)
    face = [tuple(p["contact"]) for p in pads["pins"] if p["kind"] == "output"]
    tree = result.stats["cts"]
    if len(face) != 24 or tree["skew_rt"] != 0 or result.stats["max_dust"] != 0:
        raise ValueError("uncertified output face or clock skew")
    if tree["min_half_rt"] > chip.half_rt:
        raise ValueError("the measurement clock is too fast for the extracted paths")
    return dict(
        scope="fixed_clock_voxel_lvs",
        half_rt=480,
        walls=walls,
        rounds=rounds,
        wire_steps=[compact_route._steps(p) for p in (pack, pack.ingress)],
        rows=len({(y, z) for _, y, z in face}),
        outputs=face,
        contacts=pads["contacts"],
        padcheck=pads["status"],
        lvs="PASS",
        grid=[*pack.grid, pack.columns],
        blocks=len(chip.blocks),
        size=chip.size,
        insertion_rt=tree["insertion_rt"],
        skew_rt=tree["skew_rt"],
        feedback_rt=tree["feedback_rt"],
        min_half_rt=tree["min_half_rt"],
        max_dust=result.stats["max_dust"],
        chunks=chunk_fit.search((x, z) for x, _, z in chip.blocks)["after"],
        compound=compound,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--critical", action="store_true")
    parser.add_argument("--rounds", type=int, default=0)
    parser.add_argument("--save-route", type=Path)
    parser.add_argument(
        "--check", type=Path, help="compare all pad coordinates, extracted PPA and timing"
    )
    args = parser.parse_args()
    if args.out.exists():
        parser.error("select a fresh output file")
    report = measure(
        args.route, critical=args.critical, rounds=args.rounds, save_route=args.save_route
    )
    with args.out.open("x", encoding="utf8", newline="\n") as stream:
        json.dump(report, stream, indent=2)
    if args.check and json.loads(args.out.read_bytes()) != json.loads(args.check.read_bytes()):
        raise ValueError("physical output-face measurement differs from the published fixture")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
