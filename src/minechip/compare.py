"""Compare existing builds, keeping manual test waits separate from board periods."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from rededa import redproof


def _read(folder):
    def read(name):
        return redproof._read(folder / name)

    def digest(name):
        with (folder / name).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()

    report = read("report.json")
    layout = read("layout.json")
    recipe = read("recipe.json")
    physical = recipe["physical"]
    if not (report["top"] == recipe["top"] == layout["top"]):
        raise ValueError(f"project top differs in {folder}")
    closure = read("closure.json") if (folder / "closure.json").is_file() else {}
    blocks = layout.pop("blocks")
    chunks = {(x // 16, z // 16) for x, _, z, *_ in blocks}
    materials = Counter(b[3].partition("[")[0].removeprefix("minecraft:") for b in blocks)
    size = [max(b[i] for b in blocks) - min(b[i] for b in blocks) + 1 for i in range(3)]
    if size != report["size"] or len(blocks) != report["blocks"]:
        raise ValueError(f"reported dimensions or block count disagree with {folder}")
    clock = report.get("cts", {}).get("source") or {}
    game = report.get("game", {})
    published = closure.get("status") == "CLOSED" and game.get("status") == "PASS"
    metrics = dict(
        blocks=len(blocks),
        area=size[0] * size[2],
        volume=size[0] * size[1] * size[2],
        chunks=len(chunks),
        delay_rt=report.get("delay_rt"),
        manual_wait_gt=report.get("period_gt"),
        board_period_gt=clock.get("period_gt"),
        active_devices=report.get("core", {}).get("active"),
    )
    activity = report.get("activity", {}) if published else {}
    for field in ("changes", "neighbor_calls", "peak", "tests"):
        metrics["measured_" + field] = activity.get(field)
    bindings = {
        name: digest(name)
        for name in ("input.sv", "process.json", "vectors.json", "states.json")
        if (folder / name).is_file()
    }
    bindings["rtl_sha256"] = report["formal"].get("rtl_sha256")
    bindings["budget"] = {
        k: physical.get(k)
        for k in (
            "effort",
            "iters",
            "seed",
            "radius",
            "max_area",
            "max_volume",
            "max_blocks",
            "max_delay",
            "max_period_gt",
        )
    }
    return dict(
        top=report["top"],
        size=size,
        metrics=metrics,
        materials=dict(sorted(materials.items())),
        status=closure.get("status"),
        proof=report["formal"]["status"],
        constraints=report.get("constraints", {}).get("status"),
        mapper=report["core"]["mapper"],
        bindings=bindings,
    )


def compare(before, after, *, matched=False):
    left, right = (_read(Path(path)) for path in (before, after))
    a, b = left["bindings"], right["bindings"]
    differences = [k for k in sorted(a.keys() | b.keys()) if a.get(k) != b.get(k)]
    if left["top"] != right["top"]:
        differences.append("top")
    if matched and (
        differences
        or not a.get("rtl_sha256")
        or not {"input.sv", "process.json", "vectors.json"} <= a.keys()
    ):
        raise ValueError(
            "comparison requires matching RTL, process, stimulus, state and search budget: "
            + ", ".join(differences)
        )
    delta = {
        k: right["metrics"][k] - v if v is not None and right["metrics"][k] is not None else None
        for k, v in left["metrics"].items()
    }
    changes = {
        key: right["materials"].get(key, 0) - left["materials"].get(key, 0)
        for key in sorted(left["materials"].keys() | right["materials"].keys())
    }
    return dict(
        format="minechip/run-comparison-1",
        before=left,
        after=right,
        delta=delta,
        material_delta={k: v for k, v in changes.items() if v},
        different_inputs=differences,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(prog="minechip compare", description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument(
        "--matched", action="store_true", help="require equal source, process, stimulus and budget"
    )
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = compare(args.before, args.after, matched=args.matched)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    a, b = result["before"], result["after"]

    def row(label, left, right, change=""):
        print(
            f"{label:<26}{str(left if left is not None else '-'):>20}{str(right if right is not None else '-'):>20}{change:>12}"
        )

    row("Metric", "Before", "After", "Delta")
    for key in ("top", "mapper", "size", "status", "proof", "constraints"):
        row(key, a[key], b[key])
    for key, d in result["delta"].items():
        row(key, a["metrics"][key], b["metrics"][key], f"{d:+d}" if d is not None else "-")
    for key, d in result["material_delta"].items():
        row(key, a["materials"].get(key, 0), b["materials"].get(key, 0), f"{d:+d}")
    if result["different_inputs"]:
        print("Different inputs: " + ", ".join(result["different_inputs"]))
    return 0
