"""Assemble and independently replay the 8×16 twin-well SERV board."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import shutil
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling import generate as small, native8
from examples.frontend.qualify import metric, write
from examples.frontend.serv_trace.generate import addi, bundle, command, jump, simulate
from rededa.rtl import read_design

TOP = "serv_well8"
WIDTH = 4
PIXELS = 128
DEFAULT = (0xF3, 0xFC)
PATCHED = (0xFC, 0xF3)
STORES = 32
EDGES = 667
ENGINES = ("native", "icarus", "both")
board = small.board
require = board.require
program_switches = small.program_switches


def sources():
    """Check the 17 pinned, unmodified SERV files before appending the wrapper."""
    return [*board.sources()[:-1], HERE / "serv_well8.sv"]


def engine_argument(parser):
    parser.add_argument(
        "--engine",
        choices=ENGINES,
        default="native",
        help="native Python RTL by default, icarus for external simulation, both for exact comparison",
    )


def rows(led):
    """Bit zero is the top-left corner of the north-facing panel."""
    return ["".join("#" if led & (1 << (8 * y + x)) else "." for x in range(8)) for y in range(16)]


def effective(a, b, steer=0):
    """Apply live upper-row mirrors without altering the instruction patches."""
    small.tiles(a, b)
    require(type(steer) is int and 0 <= steer < 4, "steer must be a mask in 0..3")
    return tuple(
        (value & 0xF0) | int(f"{value & 15:04b}"[::-1], 2) if steer & (1 << i) else value
        for i, value in enumerate((a, b))
    )


def firmware(a, b, steer=0):
    """The two immediates are the only programmable fields."""
    a, b = effective(a, b, steer)
    code = []

    def store(source, address):
        word = (address >> 5) << 25 | source << 20 | 2 << 12 | (address & 31) << 7 | 0x23
        code.append((word, f"sw x{source},{address}(x0)"))

    code.append((addi(1, 0, a), f"addi x1,x0,{a}"))
    store(1, 0x100)
    for _ in range(14):
        store(0, 0x104)
    code.append((addi(1, 0, b), f"addi x1,x0,{b}"))
    code.append((4 << 20 | 1 << 15 | 1 << 12 | 1 << 7 | 0x13, "slli x1,x1,4"))
    store(1, 0x108)
    for _ in range(14):
        store(0, 0x10C)
    store(0, 0x110)
    delta = -4 * len(code)
    code.append((jump(delta), f"jal x0,{delta}"))
    return code


class Wells:
    """Independent reference using two lists of rows, not RTL bit masks."""

    def __init__(self):
        self.left = [0] * 16
        self.right = [0] * 16

    def commit(self, address, data):
        cleared = False
        if address == 0x100:
            self.left = [data & 15, (data >> 4) & 15] + [0] * 14
            self.right = [0] * 16
        elif address == 0x104:
            self.left = [0, *self.left[:-1]]
        elif address == 0x108:
            self.right = [(data >> 4) & 15, (data >> 8) & 15] + [0] * 14
        elif address == 0x10C:
            self.right = [0, *self.right[:-1]]
        elif address == 0x110:
            cleared = self.left[-1] == self.right[-1] == 15
            if cleared:
                self.left = [0, *self.left[:-1]]
                self.right = [0, *self.right[:-1]]
        else:
            raise ValueError("unexpected MMIO address")
        image = bytes(l + 16 * r for l, r in zip(self.left, self.right, strict=True))
        return int.from_bytes(image, "little"), cleared


def reference(width=WIDTH, patches=None, stores=STORES, steer=0):
    require(width in (1, 4) and 1 <= stores <= 248, "expected width 1 or 4 and 1..248 stores")
    a, b = DEFAULT if patches is None else patches
    code = firmware(a, b, steer)
    drive = 2 | steer << 2 if steer else 0
    prefix = [drive] if patches is None else program_switches(a, b)
    x1 = pc = 0
    display = Wells()
    fetches, writes, events = [], [], {}
    edge = len(prefix)
    chunks = 32 // width
    while len(writes) < stores:
        require(pc % 4 == 0 and 0 <= pc < len(code) * 4, "bad instruction address")
        word, asm = code[pc // 4]
        fetches.append(dict(edge=edge, pc=pc, word=f"{word:08x}", asm=asm, x1=x1))
        events[edge] = ("FETCH", pc, word, x1)
        opcode = word & 127
        pc += 4
        if opcode == 0x13:
            sh = (word >> 12) & 7
            imm = word >> 20
            x1 = (x1 << imm) & 0xFFFFFFFF if sh else imm
            edge += 2 + (chunks if sh else 0)
            for n in range(chunks):
                events[edge + n] = ("RF", 1, (x1 >> (width * n)) & ((1 << width) - 1))
            edge += chunks
        elif opcode == 0x23:
            addr = (word >> 25) << 5 | ((word >> 7) & 31)
            data = x1 if (word >> 20) & 31 else 0
            edge += 2 + chunks
            events[edge] = ("STORE", addr, data, 15)
            led, cleared = display.commit(addr, data)
            writes.append(
                dict(
                    edge=edge,
                    address=addr,
                    data=data,
                    led=led,
                    led_hex=f"{led:032X}",
                    rows=rows(led),
                    cleared=cleared,
                )
            )
            edge += 1 + chunks
        elif opcode == 0x6F:
            immediate = (
                (word >> 31) << 20
                | ((word >> 12) & 255) << 12
                | ((word >> 20) & 1) << 11
                | ((word >> 21) & 1023) << 1
            )
            pc += board.signed(immediate, 21) - 4
            edge += 2 + chunks * 2
        else:
            raise ValueError(f"unexpected opcode {opcode}")
    switches = prefix + [drive] * (writes[-1]["edge"] + 1 - len(prefix))
    return dict(code=code, switches=switches, events=events, fetches=fetches, writes=writes)


def replay(log, graph, model):
    """Compare all 128 outputs and all Q/D for every edge, including hold cycles."""
    traces = []
    frames = {w["edge"]: w["led"] for w in model["writes"]}
    state = "0" * len(graph.state_bits)
    lamps = "0" * PIXELS
    event = None
    done = False
    for line in log.splitlines():
        parts = line.split()
        if not parts or parts[0] not in ("FETCH", "RF", "STORE", "EDGE", "DONE"):
            continue
        edge = len(traces)
        require(not done and int(parts[1]) == edge, "edge count differs")
        if parts[0] == "DONE":
            require(event is None and len(parts) == 2, "unexpected pending event")
            done = True
            continue
        require(edge < len(model["switches"]), "too many edges")
        if parts[0] != "EDGE":
            require(event is None, "duplicate bus event")
            event = (parts[0], *(int(v, 16) for v in parts[2:]))
            continue
        require(event == model["events"].get(edge), f"wrong CPU transaction at edge {edge}")
        event = None
        data, pre, post, q, next_q = (s[::-1] for s in parts[2:])
        require(data == f"{model['switches'][edge]:08b}"[::-1], f"switches differ at edge {edge}")
        require(pre == lamps and q == state, f"bad held state at edge {edge}")
        if edge in frames:
            lamps = f"{frames[edge]:0128b}"[::-1]
        require(post == lamps, f"wrong LED word at edge {edge}")
        require(simulate(graph, data, q) == (pre, next_q), f"frontend mismatch at edge {edge}")
        require(simulate(graph, data, next_q)[0] == post, f"lamp order mismatch at edge {edge}")
        traces.append(
            dict(
                edge=edge,
                input_bits=data,
                before_bits=pre,
                expected_bits=post,
                q_before=q,
                q_after=next_q,
            )
        )
        state = next_q
    require(done and len(traces) == len(model["switches"]), "incomplete run")
    return traces


def _icarus(out, files, graph, width, count, filename):
    (out / "probes.svh").write_text(
        bundle("all_q", ["dut." + q for q in graph.state_bits]) + "\n", encoding="ascii"
    )
    (out / "initial_q.svh").write_text(
        "".join(f"dut.{key} = 1'b0;\n" for key in graph.state_bits), encoding="ascii"
    )
    shutil.copyfile(HERE / "bench8.sv", out / "bench8.sv")
    command(
        [
            "iverilog",
            "-g2012",
            "-s",
            "well8_bench",
            f"-DTOP={TOP}",
            f"-DWIDTH={width}",
            "-o",
            "bench.vvp",
            "bench8.sv",
            *map(str, files),
        ],
        out,
        "compile.log",
    )
    return command(["vvp", "bench.vvp", f"+steps={count}"], out, filename)


def _compare_logs(native, icarus):
    """Compare all raw observations, excluding only simulator diagnostics."""
    reference = native.splitlines()
    external = [
        line
        for line in icarus.splitlines()
        if line.startswith(("FETCH ", "RF ", "STORE ", "EDGE ", "DONE "))
    ]
    require(len(reference) == len(external), "native and Icarus observation counts differ")
    for i, (a, b) in enumerate(zip(reference, external, strict=True)):
        require(a == b, f"native and Icarus differ at observation {i}: {a[:32]} / {b[:32]}")


def _transactions(log, edges, code):
    """Take numeric telemetry from the observed wires, never the ISA oracle."""
    fetches, rf, writes = [], [], []
    for line in log.splitlines():
        if not line.startswith(("FETCH ", "RF ", "STORE ")):
            continue
        kind, index, *values = line.split()
        edge = int(index)
        args = [int(v, 16) for v in values]
        if kind == "FETCH":
            pc, word, x1 = args
            fetches.append(dict(edge=edge, pc=pc, word=f"{word:08x}", asm=code[pc // 4][1], x1=x1))
        elif kind == "RF":
            rd, data = args
            rf.append(dict(edge=edge, rd=rd, data=data))
        else:
            address, data, select = args
            require(select == 15, "expected an observed full-word store")
            before = int(edges[edge]["before_bits"][::-1], 2)
            led = int(edges[edge]["expected_bits"][::-1], 2)
            writes.append(
                dict(
                    edge=edge,
                    address=address,
                    data=data,
                    led=led,
                    led_hex=f"{led:032X}",
                    rows=rows(led),
                    cleared=address == 0x110 and before >> 120 == 255,
                )
            )
    return fetches, rf, writes


def generate(out, *, width=WIDTH, patches=None, stores=STORES, steer=0, engine="native"):
    require(engine in ENGINES, "expected a supported RTL engine")
    model = reference(width, patches, stores, steer)
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    files = sources()
    g = read_design(files, TOP, parameters={"W": width}, case_style="parallel", frontend="native")
    require(
        g.clock == "clk"
        and list(g.inputs)
        == ["reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4))],
        "switch order",
    )
    require(
        list(g.outputs) == [f"led[{i}]" for i in range(PIXELS)]
        and len(set(g.outputs.values())) == PIXELS
        and set(g.outputs.values()) <= set(g.state_bits.values()),
        "expected 128 independent LED registers",
    )
    (out / "switches.hex").write_text(
        "".join(f"{v:02x}\n" for v in model["switches"]), encoding="ascii"
    )
    (out / "program.hex").write_text(
        "".join(f"{v:08x}\n" for v, _ in model["code"]), encoding="ascii"
    )
    asm = [a if not a.startswith("jal ") else "jal x0,start" for _, a in model["code"]]
    (out / "program.S").write_text(
        ".option norvc\nstart:\n" + "".join("    " + a + "\n" for a in asm), encoding="ascii"
    )
    if engine == "icarus":
        log = _icarus(out, files, g, width, len(model["switches"]), "simulation.log")
    else:
        log = native8.observe(files, TOP, width, g, model["switches"])
        (out / "simulation.log").write_text(log, encoding="ascii", newline="\n")
        if engine == "both":
            external = _icarus(out, files, g, width, len(model["switches"]), "icarus.log")
            _compare_logs(log, external)
    edges = replay(log, g, model)
    fetches, rf, writes = _transactions(log, edges, model["code"])
    write(out / "edges.json", edges)
    with (out / "edges.csv").open("w", encoding="utf8", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=list(edges[0]))
        w.writeheader()
        w.writerows(edges)
    summary = dict(
        program=TOP,
        revision=json.loads(board.MANIFEST.read_text())["revision"],
        width=width,
        input_order=list(g.inputs),
        output_order=list(g.outputs),
        q_order=list(g.state_bits),
        rising_edges=len(edges),
        metrics=metric(g),
        patches=patches,
        steer=steer,
        fetches=fetches,
        rf=rf,
        writes=writes,
        engine=engine,
        icarus_crosscheck=engine == "both",
        frontend_crosscheck="PASS",
        firmware_crosscheck="PASS",
        scope=f"RTL engine {engine}, ISA and native synthesis. No physical execution claim.",
        rtl_sha256=board.sha(files[-1]),
        log_sha256=board.sha(out / "simulation.log"),
        edges_sha256=board.sha(out / "edges.csv"),
        image_sha256=board.sha(out / "program.hex"),
    )
    if engine == "both":
        summary["icarus_log_sha256"] = board.sha(out / "icarus.log")
    write(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    engine_argument(parser)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--width", type=int, choices=(1, 4), default=WIDTH)
    parser.add_argument("--patch", type=lambda x: int(x, 0), nargs=2, metavar=("A", "B"))
    parser.add_argument("--stores", type=int, default=STORES)
    parser.add_argument("--steer", type=int, choices=range(4), default=0)
    args = parser.parse_args()
    result = generate(
        args.out,
        width=args.width,
        patches=args.patch,
        stores=args.stores,
        steer=args.steer,
        engine=args.engine,
    )
    print(
        TOP,
        "|",
        result["rising_edges"],
        "rising edges |",
        len(result["q_order"]),
        "Q |",
        len(result["output_order"]),
        f"lamps | {args.engine} RTL, ISA and native synthesis agree",
    )
    for w in result["writes"]:
        print(f"{w['edge'] + 1:4d}  0x{w['address']:03x}  {w['led_hex']}")
