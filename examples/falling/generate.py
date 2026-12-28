"""Assemble Ember Well and cross-check an unmodified SERV against the board RTL.

The instruction model needs only Python.  Icarus supplies the observed trace.
For every edge we compare both the bus transactions and the native frontend's
complete state transition.  No test driver supplies memory or display data.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from examples.board import generate as board
from examples.frontend.qualify import metric, write
from examples.frontend.serv_trace.generate import addi, bundle, command, jump, simulate
from rededa.rtl import read_design

TOP = "serv_falling"
COMPACT = "serv_falling_compact"
DEFAULT = (0x31, 0xC4)
PATCHED = (0xC8, 0x32)
ROW_NAMES = ("A0", "A1", "B0", "B1")


def sources(compact=False):
    """Validate the exact upstream revision and exclude the older board wrapper."""
    return [*board.sources()[:-1], HERE / f"{COMPACT if compact else TOP}.sv"]


def rows(led):
    """Top to bottom, bit 0 at left in each row."""
    return ["".join("#" if led & (1 << (4 * y + x)) else "." for x in range(4)) for y in range(6)]


def tiles(a, b):
    if not (0 <= a <= 255 and 0 <= b <= 255):
        raise ValueError("each tile occupies exactly eight bits")
    return (a & 15, a >> 4, b & 15, b >> 4)


def program_switches(a, b):
    """Four writes while reset is asserted, followed by a reset-only edge."""
    return [(v << 4) | (slot << 2) | 3 for slot, v in enumerate(tiles(a, b))] + [1]


def firmware(a, b):
    """Return (instruction word, assembly) pairs for the two programmable fields."""
    tiles(a, b)
    instructions = []

    def store(rs, address):
        word = (address >> 5) << 25 | rs << 20 | 2 << 12 | (address & 31) << 7 | 0x23
        instructions.append((word, f"sw x{rs},{address}(x0)"))

    for second, value in enumerate((a, b)):
        instructions.append((addi(1, 0, value), f"addi x1,x0,{value}"))
        for y in range(5):
            if y:
                instructions.append((4 << 20 | 1 << 15 | 1 << 12 | 1 << 7 | 0x13, "slli x1,x1,4"))
            store(1, 0x104 if second else 0x108 if y == 4 else 0x100)
    store(0, 0x10C)
    delta = -4 * len(instructions)
    instructions.append((jump(delta), f"jal x0,{delta}"))
    return instructions


def reference(width=4, patches=None, stores=12):
    """ISA-level oracle and serial transaction schedule for the fixed program.

    Position is computed by the CPU's SLLI.  The MMIO device retains a two-row
    bed on LAND, ORs the next piece onto it, and shifts only on a full floor.
    Edge numbers in the machine-readable records are zero based.
    """
    if width not in (1, 4) or not 1 <= stores <= 88:
        raise ValueError("expected width 1 or 4 and 1..88 writes")
    a, b = DEFAULT if patches is None else patches
    prefix = [0] if patches is None else program_switches(a, b)
    code = firmware(a, b)
    x1 = led = bed = pc = 0
    fetches, writes, events = [], [], {}
    edge = len(prefix)
    count = 32 // width
    while len(writes) < stores:
        word, asm = code[pc // 4]
        fetches.append(dict(edge=edge, pc=pc, word=f"{word:08x}", asm=asm, x1=x1))
        events[edge] = ("FETCH", pc, word, x1)
        op = word & 127
        pc += 4
        if op == 0x13:
            sh = (word >> 12) & 7
            imm = (word >> 20) & 0xFFF
            x1 = (x1 << imm) & 0xFFFFFFFF if sh else imm
            edge += 2 + (count if sh else 0)
            for j in range(count):
                events[edge + j] = ("RF", 1, (x1 >> (j * width)) & ((1 << width) - 1))
            edge += count
        elif op == 0x23:
            address = (word >> 25) << 5 | ((word >> 7) & 31)
            data = x1 if (word >> 20) & 31 else 0
            edge += 2 + count
            events[edge] = ("STORE", address, data, 15)
            cleared = False
            if address == 0x100:
                led = data & 0xFFFFFF
            elif address == 0x108:
                led = data & 0xFFFFFF
                bed = led & 0xFF0000
            elif address == 0x104:
                led = (data & 0xFFFFFF) | bed
            elif address == 0x10C:
                cleared = led >> 20 == 15
                if cleared:
                    led = (led << 4) & 0xFFFFFF
            else:
                raise ValueError("unexpected MMIO address")
            writes.append(
                dict(
                    edge=edge, address=address, data=data, led=led, rows=rows(led), cleared=cleared
                )
            )
            edge += 1 + count
        elif op == 0x6F:
            delta = (
                (word >> 31) << 20
                | ((word >> 12) & 255) << 12
                | ((word >> 20) & 1) << 11
                | ((word >> 21) & 1023) << 1
            )
            pc += board.signed(delta, 21) - 4
            edge += 2 + 2 * count
        else:
            raise ValueError("unexpected firmware opcode")
    switches = prefix + [0] * (writes[-1]["edge"] + 1 - len(prefix))
    return dict(code=code, switches=switches, events=events, fetches=fetches, writes=writes)


def replay(log, graph, model):
    """Check the event cadence and all Q transitions against separate models."""
    traces = []
    frames = {w["edge"]: w["led"] for w in model["writes"]}
    state = "0" * len(graph.state_bits)
    led = 0
    observed = None
    done = False
    for line in log.splitlines():
        parts = line.split()
        if not parts or parts[0] not in ("FETCH", "RF", "STORE", "EDGE", "DONE"):
            continue
        kind = parts[0]
        edge = len(traces)
        board.require(not done and int(parts[1]) == edge, "edge ordering differs")
        if kind == "DONE":
            board.require(observed is None and len(parts) == 2, "dangling event")
            done = True
            continue
        board.require(edge < len(model["switches"]), "too many edges")
        if kind != "EDGE":
            board.require(observed is None, "multiple events")
            observed = (kind, *(int(v, 16) for v in parts[2:]))
            continue
        board.require(
            observed == model["events"].get(edge), f"wrong transaction at edge {edge}: {observed}"
        )
        observed = None
        data, pre, post, old_q, new_q = (word[::-1] for word in parts[2:])
        board.require(data == f"{model['switches'][edge]:08b}"[::-1], "program pins differ")
        board.require(old_q == state, f"state discontinuity at edge {edge}")
        board.require(pre == f"{led:024b}"[::-1], f"bad lamp hold before edge {edge}")
        led = frames.get(edge, led)
        board.require(post == f"{led:024b}"[::-1], f"bad display at edge {edge}")
        board.require(
            simulate(graph, data, old_q) == (pre, new_q),
            f"frontend disagrees with Icarus at edge {edge}",
        )
        board.require(simulate(graph, data, new_q)[0] == post, "lamp order differs")
        traces.append(
            dict(
                edge=edge,
                input_bits=data,
                before_bits=pre,
                expected_bits=post,
                q_before=old_q,
                q_after=new_q,
            )
        )
        state = new_q
    board.require(done and len(traces) == len(model["switches"]), "incomplete simulation")
    return traces


def generate(out, *, width=4, patches=None, stores=12, compact=False):
    model = reference(width, patches, stores)
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    files = sources(compact)
    top = COMPACT if compact else TOP
    graph = read_design(files, top, parameters={"W": width})
    expected_inputs = ["reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4))]
    board.require(graph.clock == "clk" and list(graph.inputs) == expected_inputs, "switch order")
    board.require(list(graph.outputs) == [f"led[{i}]" for i in range(24)], "lamp order")
    board.require(set(graph.outputs.values()) <= set(graph.state_bits.values()), "non-Q lamp")
    (out / "probes.svh").write_text(
        bundle("all_q", ["dut." + q for q in graph.state_bits]) + "\n", encoding="ascii"
    )
    (out / "initial_q.svh").write_text(
        "".join(f"dut.{key} = 1'b0;\n" for key in graph.state_bits), encoding="ascii"
    )
    (out / "switches.hex").write_text(
        "".join(f"{value:02x}\n" for value in model["switches"]), encoding="ascii"
    )
    (out / "program.hex").write_text(
        "".join(f"{word:08x}\n" for word, _ in model["code"]), encoding="ascii"
    )
    (out / "program.S").write_text(
        ".option norvc\nstart:\n"
        + "".join(
            f"    {asm if not asm.startswith('jal ') else 'jal x0,start'}\n"
            for _, asm in model["code"]
        ),
        encoding="ascii",
    )
    shutil.copyfile(HERE / "bench.sv", out / "bench.sv")
    command(
        [
            "iverilog",
            "-g2012",
            "-s",
            "falling_bench",
            f"-DTOP={top}",
            f"-DWIDTH={width}",
            "-o",
            "bench.vvp",
            "bench.sv",
            *map(str, files),
        ],
        out,
        "compile.log",
    )
    log = command(["vvp", "bench.vvp", f"+steps={len(model['switches'])}"], out, "simulation.log")
    records = replay(log, graph, model)
    write(out / "edges.json", records)
    with (out / "edges.csv").open("w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(records[0]))
        w.writeheader()
        w.writerows(records)
    summary = dict(
        program=top,
        revision=json.loads(board.MANIFEST.read_text())["revision"],
        width=width,
        input_order=list(graph.inputs),
        output_order=list(graph.outputs),
        q_order=list(graph.state_bits),
        rising_edges=len(records),
        metrics=metric(graph),
        patches=patches,
        fetches=model["fetches"],
        writes=model["writes"],
        frontend_crosscheck="PASS",
        firmware_crosscheck="PASS",
        scope="RTL and bus-level cross-check only. No world execution claim.",
        rtl_sha256=board.sha(files[-1]),
        log_sha256=board.sha(out / "simulation.log"),
        edges_sha256=board.sha(out / "edges.csv"),
        image_sha256=board.sha(out / "program.hex"),
    )
    write(out / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--width", type=int, choices=[1, 4], default=4)
    parser.add_argument("--stores", type=int, default=12)
    parser.add_argument("--compact", action="store_true", help="test the compact board variant")
    parser.add_argument(
        "--patch",
        type=lambda n: int(n, 0),
        nargs=2,
        metavar=("A", "B"),
        help="write two 8-bit ADDI immediates using four manual rising edges",
    )
    args = parser.parse_args()
    summary = generate(
        args.out, width=args.width, patches=args.patch, stores=args.stores, compact=args.compact
    )
    print(
        f"{summary['program']} | W={args.width} | {summary['metrics']['state_bits']} Q | "
        f"{summary['rising_edges']} rising edges | Icarus, frontend and ISA agree"
    )
    for w in summary["writes"]:
        print(f"{w['edge'] + 1:5d}  0x{w['address']:03x}  {w['led']:06x}  {'/'.join(w['rows'])}")


if __name__ == "__main__":
    main()
