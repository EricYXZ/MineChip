"""Bind fresh twin-well SERV execution to the 128 real panel pin coordinates.

This CPU-specific audit checks only the indicated evidence. Use the main
MineChip verifier as well to validate the complete saved world and proof.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling import audit as common, well8 as cpu

require = cpu.require
read = common.read


def panel(pin_map, test):
    pins = pin_map["pins"]
    expected_inputs = {"reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4))}
    lamps = [f"led[{i}]" for i in range(cpu.PIXELS)]
    require(
        pin_map.get("status") == "PASS" and len(pins) == cpu.PIXELS + 10,
        "expected 138 physical pads",
    )
    positions = {p["name"]: p["contact"] for p in pins}
    require(
        len(positions) == len(pins) and all(p["facing"] == "north" for p in pins),
        "expected 138 unique north-facing contacts",
    )
    by_kind = {
        kind: {p["name"] for p in pins if p["kind"] == kind}
        for kind in ("input", "output", "clock", "run")
    }
    require(
        by_kind == dict(input=expected_inputs, output=set(lamps), clock={"clk"}, run={"RUN"}),
        "wrong switch, clock or lamp declarations",
    )
    x, y, z = positions["led[0]"]
    for i, name in enumerate(lamps):
        require(
            positions[name] == [x - 2 * (i % 8), y - 2 * (i // 8), z],
            f"wrong 8x16 panel coordinate for {name}",
        )
    require(
        all(p["material"] == "redstone_lamp" for p in pins if p["kind"] == "output"),
        "every pixel must be a redstone lamp",
    )
    names = {tuple(pos): name for name, pos in positions.items()}
    require(len(names) == len(positions), "shared display pad")

    def bind(key):
        result = []
        for line in test.splitlines():
            if line.startswith(key + " "):
                point = tuple(map(int, line.split()[1:]))
                require(point in names, f"missing {key} contact")
                result.append(names[point])
        return result

    inputs, outputs = bind("in"), bind("out")
    require(
        len(inputs) == 9
        and inputs[-1] == "clk"
        and bind("clock") == ["clk"]
        and set(inputs[:-1]) == expected_inputs,
        "manual switches or clock differ",
    )
    require(sorted(outputs) == sorted(lamps), "omitted or duplicated lamp")
    return inputs, outputs, positions


def _trial(folder, width, patches, count, engine):
    require(count > 0, "empty trial")
    writes = cpu.reference(width, patches, 248)["writes"]
    stores = next((i + 1 for i, w in enumerate(writes) if w["edge"] + 1 >= count), None)
    require(stores is not None, "trial exceeds eight firmware loops")
    summary = cpu.generate(folder, width=width, patches=patches, stores=stores, engine=engine)
    return summary, read(folder / "edges.json")[:count]


def audit(path, *, patches=cpu.PATCHED, game=False, complete=True, engine="native"):
    path = Path(path)
    recipe, report, closure, spec = [
        read(path / name) for name in ("recipe.json", "report.json", "closure.json", "osc.json")
    ]
    require(recipe["top"] == report["top"] == closure["top"] == cpu.TOP, "wrong board")
    width = recipe["parameters"].get("W", cpu.WIDTH)
    files = {f.name: f for f in cpu.sources()}
    require(
        sorted(files) == sorted(recipe["files"])
        and not recipe["defines"]
        and set(recipe["parameters"]) <= {"W"},
        "unexpected upstream sources or parameters",
    )
    require(
        (path / "input.sv").read_bytes()
        == b"\n".join(files[name].read_bytes() for name in recipe["files"]),
        "compiled sources differ from the pinned board",
    )
    test = (path / "test.txt").read_text(encoding="ascii")
    inputs, outputs, positions = panel(read(path / "pin-map.json"), test)
    require(
        spec["run"] == positions["RUN"] and spec["clock"] == positions["clk"],
        "clock control mismatch",
    )
    names = [item["name"] for item in spec["registers"]]
    require(
        closure["status"] in ("LAYOUT_PROVED", "CLOSED")
        and report["formal"]["status"] == "PROVED"
        and report["formal"]["checked_bits"] == len(names) + cpu.PIXELS,
        "unproved twin-well board",
    )
    runs = []
    if game:
        require(
            closure["status"] == "CLOSED" and report["game"]["status"] == "PASS",
            "game audit requires CLOSED",
        )
        runs = report["game"]["runs"]
        require(runs and len(runs) == len(set(runs)) == closure["loads"], "wrong game load count")
    require(report["vectors"] % 3 == 0, "need setup, rise and hold")
    count = len(spec["expected"]) + int("resetQ" in spec)
    with TemporaryDirectory(prefix="minechip-well8-") as temp:
        auto = _trial(Path(temp) / "auto", width, None, count, engine)
        manual = _trial(Path(temp) / "manual", width, patches, report["vectors"] // 3, engine)
        clock = common._automatic(path, spec, *auto, outputs, game, False)
        programmed = common._manual(path, test, *manual, inputs, outputs, names, runs)
    frames = clock["frames"]
    for frame in frames:
        frame["led_hex"] = f"{frame['led']:032X}"
    clock["completed_loop"] = (
        len(frames) >= cpu.STORES
        and frames[30]["cleared"]
        and frames[0]["led"] == frames[31]["led"]
    )
    if complete:
        require(clock["completed_loop"], "need two falls, full-row erase and next launch")
        if patches is not None:
            first = (patches[0] & 15) | ((patches[0] & 240) << 4)
            require(
                programmed["frames"] and programmed["frames"][0]["led"] == first,
                "missing first reprogrammed image",
            )
    return dict(
        status="PASS",
        mode="game" if game else "plan",
        top=cpu.TOP,
        engine=engine,
        icarus_crosscheck=all(t[0]["icarus_crosscheck"] for t in (auto, manual)),
        simulation_sha256={"automatic": auto[0]["log_sha256"], "manual": manual[0]["log_sha256"]},
        scope="Fresh 128-lamp SERV execution compared with the board plan"
        + (" and observed Java traces" if game else ""),
        width=width,
        state_bits=len(names),
        lamps=cpu.PIXELS,
        revision=auto[0]["revision"],
        period_gt=spec["period_gt"],
        top_left=positions["led[0]"],
        bottom_right=positions["led[127]"],
        manual=programmed,
        automatic=clock,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cpu.engine_argument(parser)
    parser.add_argument("project", type=Path)
    parser.add_argument("--game", action="store_true")
    parser.add_argument("--partial", action="store_true")
    parser.add_argument("--out", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--patch", nargs=2, type=lambda n: int(n, 0), default=cpu.PATCHED)
    group.add_argument("--no-patch", action="store_true")
    args = parser.parse_args()
    result = audit(
        args.project,
        patches=None if args.no_patch else args.patch,
        game=args.game,
        complete=not args.partial,
        engine=args.engine,
    )
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        if args.out.resolve().is_relative_to(args.project.resolve()):
            parser.error("write the audit outside the signed project")
        with args.out.open("x", encoding="utf8") as f:
            f.write(text + "\n")
    print(text)
