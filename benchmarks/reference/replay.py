"""Cross-check an independent serial-stack RTL implementation against public I/O.

This consumes the public measurement record and optionally *our* game CSVs.
Only the local project RTL (never code or commands in the other world) runs.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RTL = ROOT / "examples/reference/serial_stack.sv"
DATA = ("reset", "push", "add", "nand_op", "literal")
PINS = tuple(f"q[{i}]" for i in range(8))


def reference():
    with (HERE / "stack20.csv").open(encoding="ascii", newline="") as f:
        trace = list(csv.DictReader(f))
    if len(trace) != 20 or [int(r["edge"]) for r in trace] != list(range(1, 21)):
        raise ValueError("invalid reference trace length")
    for r in trace:
        if not re.fullmatch("[01]{5}", r["inputs"]) or not re.fullmatch(
            "[01]{8}", r["expected"]
        ):
            raise ValueError("invalid reference trace data")
    return trace


def simulate(trace):
    # Little-endian CSV bits must be reversed for Verilog integer literals.
    tb = [
        "module tb; reg clk; reg [4:0] u; wire [7:0] q;",
        "serial_stack dut(clk,u[0],u[1],u[2],u[3],u[4],q);",
        "initial begin clk=0;",
    ]
    for r in trace:
        tb.append(
            f"""u=5'b{r["inputs"][::-1]}; #1 clk=1; #1 $display("OBS %b",q); clk=0;"""
        )
    tb += ["$finish;end endmodule"]
    scratch = ROOT / "build/peer_tmp"
    scratch.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=scratch) as tmp:
        d = Path(tmp)
        (d / "tb.sv").write_text("\n".join(tb), encoding="ascii")
        subprocess.run(
            ["iverilog", "-g2012", "-s", "tb", "-o", "stack.vvp", str(RTL), "tb.sv"],
            cwd=d,
            check=True,
            timeout=60,
        )
        txt = subprocess.check_output(
            ["vvp", "stack.vvp"], cwd=d, text=True, timeout=60
        )
    actual = [s[4:][::-1] for s in txt.splitlines() if s.startswith("OBS ")]
    for val, r in zip(actual, trace, strict=True):
        if val != r["expected"]:
            raise ValueError(
                f"edge {r['edge']} at {r['op']}: got {val}, expected {r['expected']}"
            )
    return {
        "edges": len(trace),
        "output_bit_checks": 8 * len(trace),
        "result": "PASS",
        "sv_sha256": hashlib.sha256(RTL.read_bytes()).hexdigest(),
    }


def reordered(s, given, expected):
    values = dict(zip(given, s, strict=True))
    return "".join(values[k] for k in expected)


def game_rows(trace, layout, rows):
    """Treat every rising edge as significant; never skip a failing row."""
    ins = list(layout["inputs"])
    outs = list(layout["outputs"])
    if set(ins) != {*DATA, "clk"} or set(outs) != set(PINS):
        raise ValueError(f"unexpected ports {ins!r} {outs!r}")
    phase = ins.index("clk")
    edges, n, clk, previous = 0, 0, "0", -1
    hold = "00000000"
    prior_inputs = None
    for row in rows:
        n += 1
        ts = int(row["tick"])
        u = row["inputs"]
        if ts <= previous or len(u) != len(ins) or set(u) - set("01"):
            raise ValueError(f"invalid sample t={ts}")
        if prior_inputs is None and set(u) != {"0"}:
            raise ValueError("test must start with all levers off")
        previous = ts
        if clk == "0" and u[phase] == "1":
            ref = trace[edges % len(trace)]
            req = reordered(u, ins, DATA)
            if ref["inputs"] != req:
                raise ValueError(
                    f"edge {edges + 1} t={ts} got input {req}, expected {ref['inputs']}"
                )
            if prior_inputs is None or reordered(prior_inputs, ins, DATA) != req:
                raise ValueError(
                    f"edge {edges + 1} t={ts} data was not held during setup"
                )
            hold = ref["expected"]
            edges += 1
        val = reordered(row["observed"], outs, PINS)
        if val != hold or row.get("status") != "PASS":
            raise ValueError(f"edge {edges}, t={ts}, expected q={hold}, got {val}")
        clk = u[phase]
        prior_inputs = u
    if not edges or edges % len(trace) or set(prior_inputs) != {"0"}:
        raise ValueError("incomplete run or inputs not returned to zero")
    return {
        "samples": n,
        "rising_edges": edges,
        "complete_sequences": edges // len(trace),
        "output_bit_checks": 8 * edges,
        "including_hold_checks": 8 * n,
        "result": "PASS",
    }


def metrics(game_dir, layout):
    """Keep our declared circuit bounds separate from the external sign/label geometry."""
    blocks = {}
    for x, y, z, state, *_ in layout["blocks"]:
        if (x, y, z) in blocks:
            raise ValueError("duplicate block")
        blocks[x, y, z] = state.removeprefix("minecraft:").split("[", 1)[0]
    dims = [max(axis) - min(axis) + 1 for axis in zip(*blocks)]
    if dims != layout["size"]:
        raise ValueError(f"layout size mismatch {dims} vs {layout['size']}")
    readback = {}
    with (game_dir / "readback.txt").open(encoding="utf8") as f:
        for r in f:
            where, what = r.split(" Block{minecraft:")
            readback[tuple(map(int, where.split(",")))] = what.split("}", 1)[0]
    for p, b in blocks.items():
        if readback.get(p) != b:
            raise ValueError(
                f"game readback differs at {p}: {readback.get(p)} expected {b}"
            )
    materials = Counter(blocks.values())
    size = dims
    return {
        "size_xyz": dims,
        "footprint": size[0] * size[2],
        "volume": size[0] * size[1] * size[2],
        "non_terrain": len(blocks),
        "dust_count": materials["redstone_wire"],
        "materials": dict(sorted(materials.items())),
    }


def verify_game(trace, game_dir):
    layout = json.loads((game_dir / "layout.json").read_text(encoding="utf8"))
    report = json.loads((game_dir / "report.json").read_text(encoding="utf8"))
    if report.get("game", {}).get("status") != "PASS":
        raise ValueError("expected a released, game-tested circuit")
    if (game_dir / "input.sv").read_bytes() != RTL.read_bytes():
        raise ValueError("different RTL used for this world")
    answer = {}
    for run in ("placed", "reloaded"):
        with (game_dir / (run + ".csv")).open(encoding="utf8", newline="") as f:
            answer[run] = game_rows(trace, layout, csv.DictReader(f))
    answer["measured"] = m = metrics(game_dir, layout)
    peer = json.loads((HERE / "measurements.json").read_text(encoding="utf8"))[
        "showcase"
    ]
    diff = {}
    for label in ("serial_2d", "serial_3d"):
        vendor = peer[label]["measured"]
        diff[label] = {
            k: round(100 * (1 - m[k] / vendor[k]), 3)
            for k in ("footprint", "volume", "non_terrain", "dust_count")
        }
        diff[label]["blocks_vs_peer_without_entire_stone_slab"] = round(
            100 * (1 - m["non_terrain"] / vendor["excluding_floor"]), 3
        )
    answer["reduction_pct"] = diff
    return answer


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--game-dir",
        type=Path,
        help="A build directory with 20-edge rising-clock samples from Java",
    )
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    trace = reference()
    result = {"independent_iverilog": simulate(trace)}
    if args.game_dir:
        result["game"] = verify_game(trace, args.game_dir)
    text = json.dumps(result, indent=2, sort_keys=True)
    print(text)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
