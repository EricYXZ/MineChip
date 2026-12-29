"""Audit the physical envelope, logic mix and intermediate planes of two closed dies."""

from __future__ import annotations

from collections import Counter
import argparse
import json
from pathlib import Path

from rededa.pnr import die_shape
from .compare_compact import read, require, sha


def projections(layout):
    """Area on all three axes. Bottom-up volume comparisons use real material only."""
    x0, y0, z0 = layout["low"]
    nx, ny, nz = layout["size"]
    faces = [set(), set(), set()]
    occupied = set()
    for x, y, z, *_ in layout["blocks"]:
        row = x - x0, y - y0, z - z0
        occupied.add(tuple(a // 8 for a in row))
        faces[0].add((row[0], row[2]))
        faces[1].add((row[0], row[1]))
        faces[2].add((row[2], row[1]))
    widths = [nx * nz, nx * ny, nz * ny]
    # Count complete empty 8x8x8 bins between material in each projected
    # stack. Do not classify the space above the roof as an internal void.
    columns = {}
    for i, h, j in occupied:
        column = columns.setdefault((i, j), set())
        column.add(h)
    gap = 0
    longest = 0
    for column in columns.values():
        heights = sorted(column)
        for low, high in zip(heights, heights[1:]):
            gap += high - low - 1
            longest = max(longest, high - low - 1)
    return dict(
        coverage={
            k: round(len(face) / denominator, 8)
            for k, face, denominator in zip(("XZ", "XY", "ZY"), faces, widths, strict=True)
        },
        occupied_bins=len(occupied),
        empty_interior_bins=gap,
        interior_bin_fill=round(len(occupied) / (len(occupied) + gap), 8),
        longest_internal_gap_bins=longest,
        bin_width=8,
    )


def board(folder):
    receipt = read(folder / "closure.json")
    signed = read(folder / "signoff.json")
    require(
        receipt["status"] == "CLOSED"
        and receipt["game"] == "PASS"
        and receipt["loads"] == 2
        and receipt["sampled_vectors"] == 362
        and sha(folder / "signoff.json") == receipt["signoff_sha256"]
        and receipt["lvs"] == receipt["drc"] == "PASS"
        and receipt["dust"] == 0
        and receipt["formal"]["status"] == "PROVED"
        and receipt["clock"]["skew_gt"] == receipt["clock"]["max_gate_skew_gt"] == 0
        and all(receipt[k] == v for k, v in signed.items() if k != "bindings"),
        "expected two closed, proven, dust-free boards",
    )
    binding = signed["bindings"]
    for filename in (
        "input.sv",
        "states.json",
        "trace.csv",
        "layout.json",
        "physical.json",
        "route.json",
    ):
        require(sha(folder / filename) == binding[filename], "mutated input: " + filename)
    raw = read(folder / "route.json")
    layout = read(folder / "layout.json")
    shape = die_shape.from_layout(layout)
    require(
        shape["blocks"] == receipt["blocks"]
        and shape["size"] == receipt["size"]
        and shape["volume"] == receipt["volume"]
        and layout["die"] == receipt["die"]
        and shape == receipt.get("die_shape", shape)
        and ("die_shape" in receipt or not raw.get("stacked")),
        "changed board material or geometry",
    )
    occupancy = projections(layout)
    repeaters = sum(b[3].split("[", 1)[0] == "repeater" for b in layout["blocks"])
    compute_depth = len(layout["stages"]) - 1
    ingress_depth = len(layout["ingress_stages"]) - 1
    del layout
    graph = read(folder / "physical.json")
    mix = Counter(op[0] for op in graph["nodes"].values())
    require(mix["STATE"] == receipt["clock"]["register_bits"] == 1779, "state count changed")
    return dict(
        design_sha256=binding["input.sv"],
        states_sha256=binding["states.json"],
        trace_sha256=binding["trace.csv"],
        route_sha256=binding["route.json"],
        layout_sha256=binding["layout.json"],
        snapshot_sha256=receipt["snapshot_sha256"],
        compute_depth=compute_depth,
        ingress_depth=ingress_depth,
        clock_gt=receipt["clock"]["period_gt"],
        insertion_gt=receipt["clock"]["insertion_gt"],
        chunks=read(folder / "fab_status.json")["chunks"],
        copper_state_bits=len(raw["toggles"]),
        repeaters=repeaters,
        physical_nodes=len(graph["nodes"]),
        operators=dict(sorted(mix.items())),
        buf_not_ratio=round((mix["BUF"] + mix["NOT"]) / len(graph["nodes"]), 8),
        shape=shape,
        penalty=die_shape.penalty(shape),
        projections=occupancy,
    )


def compare(before, after):
    a, b = board(before), board(after)
    require(
        all(a[k] == b[k] for k in ("design_sha256", "states_sha256", "trace_sha256"))
        and a["route_sha256"] != b["route_sha256"],
        "need same stimulus and RTL on different routes",
    )
    s = b["shape"]
    progress = dict(
        fewer_chunks=b["chunks"] < a["chunks"],
        fewer_blocks=s["blocks"] < a["shape"]["blocks"],
        smaller_volume=s["volume"] < a["shape"]["volume"],
        faster_clock=b["clock_gt"] < a["clock_gt"],
        denser=s["occupied_ratio"] > a["shape"]["occupied_ratio"],
        better_balance=s["section_balance"] > a["shape"]["section_balance"],
        shorter_returns=s["max_return_column"] < a["shape"]["max_return_column"],
        fewer_relays=b["repeaters"] < a["repeaters"] and b["buf_not_ratio"] < a["buf_not_ratio"],
        lower_penalty=b["penalty"] < a["penalty"],
        no_narrow_projections=s["protruding_blocks"] == 0,
        aligned_inputs=len(s["boundary_planes"]["input.north"]) == 1,
        aspect_ratio=s["aspect_ratio"] <= 1.5,
    )
    targets = dict(
        chunks=b["chunks"] <= 240,
        blocks=s["blocks"] <= 550_000,
        volume=s["volume"] <= 12_000_000,
        clock_gt=b["clock_gt"] <= 1050,
        single_output_face=len(s["boundary_planes"]["output.south"]) == 1,
        taller_stack=320 <= s["size"][1] <= 384,
    )
    return dict(
        format="minechip/physical-comparison-1",
        before=a,
        after=b,
        progress=progress,
        physical_targets=targets,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    location = parser.add_mutually_exclusive_group(required=True)
    location.add_argument("--out", type=Path)
    location.add_argument("--check", type=Path)
    args = parser.parse_args(argv)
    report = compare(args.before, args.after)
    if args.check:
        require(report == read(args.check), "published geometry or measurements differ")
    else:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            json.dump(report, f, indent=2)
            f.write("\n")
    for name, values in (
        ("Regression checks", report["progress"]),
        ("Physical targets", report["physical_targets"]),
    ):
        print(
            name,
            sum(values.values()),
            "/",
            len(values),
            "| missed",
            ",".join(k for k, v in values.items() if not v) or "none",
        )
    require(all(report["progress"].values()), "the die regressed under at least one physical check")


if __name__ == "__main__":
    main()
