"""Cross-check a compiled Ember Well against a fresh SERV execution.

This compares the programming pins, MMIO-derived lamps and every CPU/board
state bit.  It complements, but does not replace, the MineChip world audit.
It never starts Minecraft or changes the compiled project.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from examples.falling import generate as cpu

require = cpu.board.require


def read(path):
    return json.loads(path.read_bytes())


def records(path):
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def ordered(bits, original, physical):
    lookup = dict(zip(original, bits, strict=True))
    require(
        len(lookup) == len(original) and sorted(original) == sorted(physical),
        "physical pin order is not a bijection",
    )
    return "".join(lookup[key] for key in physical)


def panel(pin_map, test):
    """Bind actual pad coordinates to probes and the visible, north-facing matrix."""
    pins = pin_map["pins"]
    require(pin_map["status"] == "PASS" and len(pins) == 34, "expected 34 physical pads")
    positions = {p["name"]: p["contact"] for p in pins}
    require(
        len(positions) == 34 and all(p["facing"] == "north" for p in pins),
        "duplicate or non-north-facing pad",
    )
    led = [f"led[{i}]" for i in range(24)]
    require({p["name"] for p in pins if p["kind"] == "output"} == set(led), "lamp names")
    x, y, z = positions[led[0]]
    for i, name in enumerate(led):
        require(
            positions[name] == [x - 2 * (i % 4), y - 2 * (i // 4), z],
            f"lamp {name} not at its 4x6 screen coordinate",
        )
    names = {tuple(pos): name for name, pos in positions.items()}
    require(len(names) == len(positions), "shared physical pad")

    def ports(tag):
        result = []
        for line in test.splitlines():
            if line.startswith(tag + " "):
                point = tuple(map(int, line.split()[1:]))
                require(point in names, f"missing {tag} contact")
                result.append(names[point])
        return result

    inputs, outputs = ports("in"), ports("out")
    require(
        len(inputs) == 9 and inputs[-1] == "clk" and ports("clock") == ["clk"],
        "manual clock must be the last input",
    )
    require(sorted(outputs) == sorted(led), "missing or duplicate output test pin")
    require(positions.get("RUN") is not None, "missing RUN switch")
    return inputs, outputs, positions


def _execution(width, patches, count, folder, compact):
    # Generate only the part needed for this trial. Never use a recorded
    # expected value to synthesize a visual or fill in a missing sample.
    require(count > 0, "empty trial")
    records_needed = cpu.reference(width, patches, 88)["writes"]
    n = next((i + 1 for i, w in enumerate(records_needed) if w["edge"] + 1 >= count), None)
    require(n is not None, "trial exceeds eight firmware loops")
    summary = cpu.generate(folder, width=width, patches=patches, stores=n, compact=compact)
    edges = read(folder / "edges.json")[:count]
    return summary, edges


def _sample(row, summary, q_names, lamp_names, before=False):
    return {
        "q": ordered(row["q_before" if before else "q_after"], summary["q_order"], q_names),
        "out": ordered(
            row["before_bits" if before else "expected_bits"], summary["output_order"], lamp_names
        ),
    }


def _automatic(path, spec, summary, edge_rows, lamp_names, game, complete):
    q_names = [r["name"] for r in spec["registers"]]
    offset = int("resetQ" in spec)
    require(spec["inputs"] == "0" * 9, "automatic run requires parked data and clock")
    require(len(edge_rows) == len(spec["expected"]) + offset, "missing automatic edges")
    if offset:
        require(
            spec["resetQ"] == _sample(edge_rows[0], summary, q_names, lamp_names)["q"],
            "reset-only edge disagrees with power-on",
        )
    log = records(path / "run-trace.csv") if game else None
    if game:
        require(len(log) == len(spec["expected"]), "missing game clock records")
    frames = []
    writes = {w["edge"]: w for w in summary["writes"]}
    q_flips = led_flips = 0
    for n, ref in enumerate(edge_rows[offset:]):
        pair = _sample(ref, summary, q_names, lamp_names)
        require(spec["expected"][n] == pair, f"clock plan disagrees at edge {n}")
        q_flips += sum(a != b for a, b in zip(ref["q_before"], ref["q_after"], strict=True))
        led_flips += sum(
            a != b for a, b in zip(ref["before_bits"], ref["expected_bits"], strict=True)
        )
        if game:
            row = log[n]
            require(
                (row["edge"], row["inputs"], row["status"]) == (str(n), spec["inputs"], "PASS")
                and row["observed_q"] == row["expected_q"] == pair["q"]
                and row["observed"] == row["expected"] == pair["out"],
                f"automatic game sample differs at edge {n}",
            )
        if ref["edge"] in writes:
            write = writes[ref["edge"]]
            frame = dict(write, clock_edge=n + 1, led_hex=f"{write['led']:06x}")
            if game:
                frame.update(sample_gt=int(row["sample_gt"]), rise_gt=int(row["rise_gt"]))
            frames.append(frame)
    if complete:
        require(
            len(frames) >= 12 and frames[10]["cleared"] and frames[0]["led"] == frames[11]["led"],
            "need first drop, second drop, line clear and restart",
        )
    return dict(
        edges=len(spec["expected"]),
        frame_writes=len(frames),
        frames=frames,
        sampled_q_transitions=q_flips,
        sampled_lamp_transitions=led_flips,
        completed_loop=len(frames) >= 12,
    )


def _manual(path, test, summary, edge_rows, input_names, lamp_names, q_names, runs):
    plan = []
    for row in edge_rows:
        drive = ordered(row["input_bits"], summary["input_order"], input_names[:-1])
        for clock, before in [("0", True), ("1", False), ("0", False)]:
            s = _sample(row, summary, q_names, lamp_names, before)
            plan.append([drive + clock, s["out"], s["q"]])
    require(
        [line.split()[1:] for line in test.splitlines() if line.startswith("test ")] == plan,
        "manual test program differs from fresh execution",
    )
    require(
        read(path / "vectors.json") == [row[:2] for row in plan]
        and read(path / "states.json") == [row[2] for row in plan],
        "manual vectors or states differ",
    )
    for run in runs:
        require(re.fullmatch(r"placed|reloaded|repeat_[0-9]+", run), "unknown load name")
        lamp_records = records(path / f"{run}.csv")
        q_records = records(path / f"{run}_states.csv")
        require(len(lamp_records) == len(plan) == len(q_records), "missing manual samples")
        for i, ((drive, led, q), lamp, state) in enumerate(
            zip(plan, lamp_records, q_records, strict=True)
        ):
            require(
                lamp["inputs"] == state["inputs"] == drive
                and lamp["observed"] == lamp["expected"] == led
                and state["observed_q"] == state["expected_q"] == q
                and state["vector"] == str(i)
                and state["tick"] == lamp["tick"]
                and state["status"] == lamp["status"] == "PASS",
                f"{run} game sample differs at vector {i}",
            )
    return dict(
        rising_edges=len(edge_rows),
        samples_per_run=len(plan),
        runs=runs,
        programmed_bytes=summary["patches"],
        frames=[w for w in summary["writes"] if w["edge"] < len(edge_rows)],
    )


def audit(path, *, patches=cpu.PATCHED, game=False, complete=True):
    """Rebuild RTL traces, then bind all observations to the actual port order."""
    path = Path(path)
    recipe, report = read(path / "recipe.json"), read(path / "report.json")
    closure, spec = read(path / "closure.json"), read(path / "osc.json")
    test = (path / "test.txt").read_text(encoding="ascii")
    require(
        recipe["top"] == report["top"] == closure["top"]
        and recipe["top"] in (cpu.TOP, cpu.COMPACT),
        "wrong board",
    )
    compact = recipe["top"] == cpu.COMPACT
    width = recipe["parameters"].get("W", 4)
    files = {p.name: p for p in cpu.sources(compact)}
    require(
        sorted(files) == sorted(recipe["files"])
        and not recipe["defines"]
        and set(recipe["parameters"]) <= {"W"},
        "unexpected RTL source list or options",
    )
    require(
        (path / "input.sv").read_bytes()
        == b"\n".join(files[name].read_bytes() for name in recipe["files"]),
        "compiled source differs from pinned SERV or board",
    )
    inputs, outputs, positions = panel(read(path / "pin-map.json"), test)
    require(
        spec["run"] == positions["RUN"] and spec["clock"] == positions["clk"],
        "wrong clock or RUN switch",
    )
    q_names = [r["name"] for r in spec["registers"]]
    require(
        closure["status"] in ("LAYOUT_PROVED", "CLOSED")
        and report["formal"]["status"] == "PROVED"
        and report["formal"]["checked_bits"] == len(q_names) + 24,
        "unproved board",
    )
    runs = []
    if game:
        require(
            closure["status"] == "CLOSED" and report["game"]["status"] == "PASS",
            "game audit requires a closed project",
        )
        runs = report["game"]["runs"]
        require(runs and len(runs) == len(set(runs)) == closure["loads"], "wrong load count")
    count = len(spec["expected"]) + int("resetQ" in spec)
    require(report["vectors"] % 3 == 0, "manual vectors need setup, rise and hold")
    manual_edges = report["vectors"] // 3
    with tempfile.TemporaryDirectory(prefix="minechip-ember-") as temp:
        automatic = _execution(width, None, count, Path(temp) / "automatic", compact)
        manual = _execution(width, patches, manual_edges, Path(temp) / "manual", compact)
        clock_result = _automatic(path, spec, *automatic, outputs, game, complete)
        manual_result = _manual(path, test, *manual, inputs, outputs, q_names, runs)
    if patches is not None and complete:
        require(
            manual_result["frames"] and manual_result["frames"][0]["led"] == patches[0],
            "manual run stops before first patched frame",
        )
    return dict(
        status="PASS",
        mode="game" if game else "plan",
        top=recipe["top"],
        scope="Fresh SERV RTL vs board plan" + (" and sampled game traces" if game else ""),
        width=width,
        state_bits=len(q_names),
        revision=automatic[0]["revision"],
        period_gt=spec["period_gt"],
        top_left=positions["led[0]"],
        bottom_right=positions["led[23]"],
        manual=manual_result,
        automatic=clock_result,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument(
        "--game", action="store_true", help="also require CLOSED and all Java samples"
    )
    parser.add_argument("--partial", action="store_true", help="check a shorter prefix only")
    parser.add_argument("--out", type=Path, help="optional new JSON report outside the project")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--patch", nargs=2, type=lambda n: int(n, 0), default=cpu.PATCHED)
    group.add_argument("--no-patch", action="store_true", help="manual trace uses boot defaults")
    args = parser.parse_args()
    result = audit(
        args.project,
        patches=None if args.no_patch else args.patch,
        game=args.game,
        complete=not args.partial,
    )
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        if args.out.resolve().is_relative_to(args.project.resolve()):
            parser.error("write the summary outside the signed project")
        with args.out.open("x", encoding="utf8") as stream:
            stream.write(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
