"""Compile and execute the two closed-loop SERV boards, without launching a game.

Icarus independently supplies the observed buses, lamp levels and every Q bit.
A small ISA/transaction model checks firmware progression and serial writeback.
Slang is checked per edge and proved against Yosys over arbitrary binary state.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import sys
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SERV = ROOT / "examples" / "serv"
sys.path.insert(0, str(ROOT))

from examples.frontend.qualify import as_graph, metric, write
from examples.frontend.serv_trace.generate import (
    PARAMETERS,
    bundle,
    command,
    jump,
    pack_ports,
    program,
    simulate,
)
from rededa import formal
from rededa.rtl import read_design

BOARDS = ("serv_beacon", "serv_counter")
MANIFEST = ROOT / "examples/frontend/evidence/serv-source.json"
MASK = (1 << 32) - 1


def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sources(repo=SERV):
    """Return the original pinned source list, followed by the board wrapper."""
    manifest = json.loads(MANIFEST.read_text(encoding="utf8"))
    paths = []
    for relative, digest in manifest["source_sha256"].items():
        p = Path(repo).resolve() / relative
        require(sha(p) == digest, f"unexpected SERV source {p}")
        paths.append(p)
    return [*paths, HERE / "serv_board.sv"]


def firmware(top):
    if top == "serv_counter":
        return program("pulse")
    require(top == "serv_beacon", f"unknown board {top}")
    words = []
    for value in [0xA5, 0x5A, 0x3C]:
        address = 0x400 + 4 * value
        word = ((address >> 5) << 25) | ((address & 31) << 7) | (2 << 12) | 0x23
        words.append((word, f"sw x0,{address}(x0)"))
    return [*words, (jump(-12), "jal x0,-12")]


def signed(n, width):
    return n - (1 << width) if n >> (width - 1) & 1 else n


class Machine:
    """Reference for the three supported firmware opcodes and SERV W=1 timing."""

    def __init__(self, top):
        self.top = top
        self.rom = firmware(top)
        self.writes = []
        self.fetches = []
        self.serial = []
        self.resets = []
        self.reset(0)

    def reset(self, edge):
        self.pc = self.x1 = self.led = self.beat = 0
        self.fetch_due = edge + 1
        self.write_due = None
        self.serial_start = None
        if not self.resets or self.resets[-1] != edge:
            self.resets.append(edge)

    def fetch(self, edge):
        require(self.pc in (0, 4, 8, 12), f"unsupported firmware address {self.pc}")
        ins, text = self.rom[self.pc // 4]
        self.fetches.append(
            {"edge": edge, "pc": self.pc, "word": f"0x{ins:08x}", "instruction": text}
        )
        event = ("FETCH", self.pc, ins)
        self.beat ^= 1
        op = ins & 127
        ra = (ins >> 15) & 31
        if op == 0x13:  # ADDI
            require(
                ((ins >> 7) & 31) == 1 and ra <= 1 and ((ins >> 12) & 7) == 0,
                "unexpected ADDI form",
            )
            self.x1 = ((self.x1 if ra else 0) + signed(ins >> 20, 12)) & MASK
            self.serial_start = edge + 2
            self.fetch_due = edge + 34
            self.pc += 4
        elif op == 0x23:  # SW
            rb = (ins >> 20) & 31
            require(
                ra == 0 and rb <= 1 and ((ins >> 12) & 7) == 2, "unexpected store form"
            )
            address = signed(((ins >> 25) << 5) | ((ins >> 7) & 31), 12) & MASK
            self.write_due = (edge + 34, address, self.x1 if rb else 0)
            self.fetch_due = edge + 67
            self.pc += 4
        elif op == 0x6F:  # JAL x0
            require(((ins >> 7) & 31) == 0, "unexpected link destination")
            delta = (
                ((ins >> 31) << 20)
                | (((ins >> 12) & 255) << 12)
                | (((ins >> 20) & 1) << 11)
                | (((ins >> 21) & 1023) << 1)
            )
            self.pc = (self.pc + signed(delta, 21)) & MASK
            self.fetch_due = edge + 66
        else:
            raise ValueError(f"unknown firmware opcode {op}")
        return event

    def step(self, edge, reset, observed):
        expected = None
        if reset:
            self.reset(edge)
        elif edge == self.fetch_due:
            expected = self.fetch(edge)
        elif (
            self.serial_start is not None
            and self.serial_start <= edge < self.serial_start + 32
        ):
            bit = edge - self.serial_start
            expected = ("RF", 1, (self.x1 >> bit) & 1)
            if bit == 31:
                self.serial.append({"edge": edge, "x1": self.x1})
                self.serial_start = None
        elif self.write_due and edge == self.write_due[0]:
            _, address, data = self.write_due
            expected = ("STORE", address, data, 15)
            self.led = (
                (data & 255) if self.top == "serv_counter" else ((address >> 2) & 255)
            )
            self.writes.append(
                {"edge": edge, "address": address, "word": data, "led": self.led}
            )
            self.write_due = None
        require(
            observed == expected,
            f"transaction mismatch at edge {edge}, expected {expected}, got {observed}",
        )
        return {"led": self.led, "beat": self.beat}


def compile_bench(top, files, g, out):
    require(list(g.inputs) == ["reset"] and g.clock == "clk", "board input schema")
    require(
        list(g.outputs) == [*(f"led[{i}]" for i in range(8)), "beat"],
        "board output schema",
    )
    require(
        set(g.outputs.values()) <= set(g.state_bits.values()),
        "every external lamp must be a Q tap",
    )
    (out / "probes.svh").write_text(
        bundle("all_q", ["dut." + q for q in g.state_bits]) + "\n", encoding="utf8"
    )
    (out / "initial_q.svh").write_text(
        "".join("dut." + q + " = 1'b0;\n" for q in g.state_bits), encoding="utf8"
    )
    (out / "bench.sv").write_bytes((HERE / "bench.sv").read_bytes())
    command(
        [
            "iverilog",
            "-g2012",
            "-s",
            "boardbench",
            "-DTOP=" + top,
            "-o",
            "bench.vvp",
            "bench.sv",
            *map(str, files),
        ],
        out,
        "compile.log",
    )


def replay(stdout, g, top, stores, restart=-1):
    machine = Machine(top)
    rows = []
    done = False
    observed = None
    for line in stdout.splitlines():
        fields = line.split()
        if not fields:
            continue
        kind = fields[0]
        if kind in {"EDGE", "FETCH", "STORE", "RF", "DONE"}:
            require(not done, "unexpected record after completion")
        if kind in ("FETCH", "STORE", "RF"):
            require(
                observed is None and int(fields[1]) == len(rows),
                "overlapping bus events",
            )
            observed = (kind, *(int(x, 16) for x in fields[2:]))
        elif kind == "EDGE":
            _, label, vec, pre, post, old, q = fields
            edge = int(label)
            require(
                edge == len(rows) and vec == str(int(restart == edge)),
                "incorrect reset stimulus or edge order",
            )
            pre, post, old, q = (v[::-1] for v in [pre, post, old, q])
            require(
                old == (rows[-1]["q_after"] if rows else "0" * len(g.state_bits)),
                f"discontinuous Q at {edge}",
            )
            before, computed = simulate(g, vec, old)
            require(
                (before, computed) == (pre, q),
                f"Slang mismatch before edge {edge} or at next Q",
            )
            require(post == simulate(g, vec, q)[0], f"Slang mismatch after edge {edge}")
            expected = pack_ports(g, "Out", post)
            known = machine.step(edge, vec == "1", observed)
            require(
                expected == known,
                f"firmware mismatch at {edge}, expected {known}, got {expected}",
            )
            rows.append(
                {
                    "edge": edge,
                    "inputs": {"reset": int(vec)},
                    "input_bits": vec,
                    "before": pack_ports(g, "Out", pre),
                    "before_bits": pre,
                    "expected": expected,
                    "expected_bits": post,
                    "q_before": old,
                    "q_after": q,
                }
            )
            observed = None
        elif kind == "DONE":
            require(
                not done and fields[1:] == [str(len(rows)), str(stores)],
                "invalid completion record",
            )
            done = True
    require(
        done and len(machine.writes) == stores and observed is None,
        "incomplete board execution",
    )
    require(restart < 0 or restart < len(rows), "the requested restart never occurred")
    return rows, machine


def oscillator(rows, summary, q_order=None, output_order=None, *, skip=0):
    """Reorder a no-reset run to match a placed board's physical state and lamp order."""
    state = list(summary["q_order"])
    outputs = list(summary["output_order"])
    pins = list(q_order) if q_order is not None else state
    lamps = list(output_order) if output_order is not None else outputs
    require(
        sorted(state) == sorted(pins) and sorted(outputs) == sorted(lamps),
        "probe order is not a bijection",
    )
    require(0 <= skip < len(rows), "empty oscillator trace")
    require(
        all(row["input_bits"] == "0" for row in rows[skip:]),
        "oscillator trace requires reset to stay low",
    )

    def reorder(bits, original, physical):
        lookup = dict(zip(original, bits, strict=True))
        return "".join(lookup[k] for k in physical)

    return [
        {
            "q": reorder(r["q_after"], state, pins),
            "out": reorder(r["expected_bits"], outputs, lamps),
        }
        for r in rows[skip:]
    ]


def generate(top, out, *, repo=SERV, stores=5, restart=-1, prove=True):
    require(top in BOARDS, "unsupported board")
    require(1 <= stores <= 64 and -1 <= restart <= 16384, "unsupported trace length")
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    files = sources(repo)
    g = read_design(files, top, frontend="slang")
    compile_bench(top, files, g, out)
    stdout = command(
        [
            "vvp",
            "bench.vvp",
            f"+stores={stores}",
            f"+restart={restart}",
            f"+limit={max(0, restart) + stores * 268 + 256}",
        ],
        out,
        "simulation.log",
    )
    rows, machine = replay(stdout, g, top, stores, restart)
    (out / "program.hex").write_text(
        "".join(f"{inst:08x}\n" for inst, _ in firmware(top)), encoding="ascii"
    )
    write(out / "edges.json", rows)
    with (out / "edges.csv").open("w", newline="", encoding="utf8") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=[
                "edge",
                "input_bits",
                "before_bits",
                "expected_bits",
                "q_before",
                "q_after",
            ],
            extrasaction="ignore",
        )
        writer.writeheader()
        writer.writerows(rows)
    report = {"status": "NOT_RUN"}
    if prove:
        graph = as_graph(g)
        write(out / "frontend.json", graph)
        report = formal.prove(files, top, graph, out / "formal")
        require(
            report["status"] == "PROVED",
            f"front-end proof failed: {report.get('reason', report['status'])}",
        )
        require(
            report["checked_bits"] == len(g.state_bits) + len(g.outputs),
            "not all Q and outputs were checked",
        )
    summary = {
        "program": top,
        "revision": json.loads(MANIFEST.read_text())["revision"],
        "parameters": PARAMETERS,
        "scope": "Icarus closed board and native Slang graph. No physical execution claim.",
        "clock": g.clock,
        "input_order": list(g.inputs),
        "output_order": list(g.outputs),
        "q_order": list(g.state_bits),
        "initial_q": "0" * len(g.state_bits),
        "internal_reset_edges": machine.resets,
        "external_reset_edges": [] if restart < 0 else [restart],
        "rising_edges": len(rows),
        "fetches": machine.fetches,
        "writes": machine.writes,
        "serial_x1": machine.serial,
        "clock_model": "synchronous reset, stable before and after each natural rising edge",
        "frontend_crosscheck": "PASS",
        "firmware_crosscheck": "PASS",
        "metrics": metric(g),
        "formal": report["status"],
        "checked_bits": report.get("checked_bits"),
        "miter_sha256": report.get("miter_sha256"),
        "rtl_sha256": sha(files[-1]),
        "edges_sha256": sha(out / "edges.csv"),
        "log_sha256": sha(out / "simulation.log"),
    }
    write(out / "expected.json", oscillator(rows, summary) if restart < 0 else [])
    write(out / "summary.json", summary)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=SERV)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "board-proof")
    parser.add_argument("--top", choices=BOARDS, help="default runs both boards")
    parser.add_argument("--stores", type=int, default=5)
    parser.add_argument(
        "--restart", type=int, default=-1, help="optional one-edge external reset"
    )
    args = parser.parse_args()
    targets = [args.top] if args.top else BOARDS
    base = args.out.resolve()
    for top in targets:
        summary = generate(
            top, base / top, repo=args.repo, stores=args.stores, restart=args.restart
        )
        print(
            top,
            summary["formal"],
            summary["metrics"]["state_bits"],
            "Q",
            summary["rising_edges"],
            "edges",
            [(v["edge"], v["led"]) for v in summary["writes"]],
            flush=True,
        )
    shutil.copyfile(args.repo / "LICENSE", base / "SERV-LICENSE.txt")
    shutil.copyfile(MANIFEST, base / "serv-source.json")
    with ZipFile(base / "board-proofs.zip", "w", ZIP_DEFLATED, compresslevel=9) as z:
        for path in [
            HERE / "serv_board.sv",
            HERE / "bench.sv",
            base / "SERV-LICENSE.txt",
            base / "serv-source.json",
        ]:
            z.write(path, path.name)
        for top in targets:
            for path in sorted((base / top).rglob("*")):
                if path.is_file() and path.suffix in {
                    ".sv",
                    ".svh",
                    ".v",
                    ".json",
                    ".log",
                    ".hex",
                    ".csv",
                    ".ys",
                    ".smt2",
                }:
                    z.write(path, path.relative_to(base))


if __name__ == "__main__":
    main()
