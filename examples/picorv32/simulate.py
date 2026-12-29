"""Observe the native synthesis graph and cross-check the original four-state core."""

from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from pathlib import Path
import subprocess
import tempfile

from rededa import rtl

from .firmware import HERE, SWITCHES, TOP, bits, load, programming, sources
from .prepare import ORIGINAL


@dataclass(frozen=True)
class Edge:
    cycle: int
    switches: int
    event: str
    address: int
    data: int
    strobe: int
    rd: int
    result: int
    lamps: str
    state: str

    @property
    def led(self):
        return int(self.lamps[8:], 2)

    @property
    def trap(self):
        return self.lamps[0] == "1"


def graph():
    g = rtl.read_design(sources(), TOP, adder="auto", case_style="parallel")
    if tuple(g.inputs) != SWITCHES or list(g.outputs) != [f"panel[{i}]" for i in range(24)]:
        raise ValueError("panel pin order changed")
    return g


def run(pins, g=None):
    """Return pre-edge bus transfers and the resulting Q and lamp vectors."""
    g = g or graph()
    q = dict.fromkeys(g.state_bits, 0)
    q.update(g.initial_state)
    values = [0] * (len(g.nodes) + 1)
    values[1] = 1
    gates = [(i, op, args) for i, (op, args) in g.nodes.items() if op in ("OR", "XOR")]

    def bit(n):
        return values[n] if n > 0 else 1 - values[-n]

    def signal(name, width=1):
        if width == 1:
            return bit(g.net_names[name])
        return sum(bit(g.net_names[f"{name}[{j}]"]) << j for j in range(width))

    outputs = {ref: name for name, ref in g.state_bits.items()}
    lamps = [outputs[ref] for ref in g.outputs.values()]
    rows = []
    for cycle, value in enumerate(pins, 1):
        if not 0 <= value <= 255:
            raise ValueError("expected eight binary switches")
        for j, ref in enumerate(g.inputs.values()):
            values[ref] = (value >> j) & 1
        for name, ref in g.state_bits.items():
            values[ref] = q[name]
        for i, op, args in gates:
            if op == "OR":
                values[i] = int(any(map(bit, args)))
            else:
                a, b = args
                values[i] = bit(a) ^ bit(b)
        event = ""
        address = data = strobe = rd = result = 0
        if signal("resetn"):
            if signal("valid"):
                address = signal("addr", 32)
                strobe = signal("wstrb", 4)
                data = signal("wdata" if strobe else "rdata", 32)
                event = "store" if strobe else "fetch" if signal("instr") else "load"
                if not signal("ready"):
                    event = "wait"
            if signal("cpu.cpuregs_write"):
                rd = signal("cpu.latched_rd", 5)
                if rd:
                    result = signal("cpu.cpuregs_wrdata", 32)
        q = {name: bit(ref) for name, ref in g.next_bits.items()}
        panel = "".join(str(q[k]) for k in lamps)
        state = "".join(map(str, q.values()))
        rows.append(Edge(cycle, value, event, address, data, strobe, rd, result, panel, state))
    return rows


def compare_icarus(g, rows):
    """Compare the independent upstream instance, adapted Verilog and native DAG."""
    files = sources()
    with tempfile.TemporaryDirectory(prefix="pico-rtl-") as tmp:
        work = Path(tmp)
        names = ["dut." + k for k in g.state_bits]
        vector = ",\n    ".join(names)
        (work / "state.vh").write_text(
            f"wire [{len(names) - 1}:0] state = {{\n    {vector}\n}};\n"
            + "initial begin\n"
            + "".join(f"    {k} = 0;\n" for k in names)
            + "end\n",
            encoding="ascii",
        )
        (work / "pins.hex").write_text(
            "".join(f"{r.switches:02x}\n" for r in rows), encoding="ascii"
        )
        subprocess.run(
            [
                "iverilog",
                "-g2012",
                "-s",
                "bench",
                "-o",
                "sim.vvp",
                ORIGINAL,
                *files,
                HERE / "bench.sv",
            ],
            cwd=work,
            check=True,
            timeout=60,
        )
        sim = subprocess.run(
            ["vvp", "-n", "sim.vvp"], cwd=work, capture_output=True, text=True, timeout=120
        )
        lines = sim.stdout.splitlines()
        if sim.returncode or not lines or lines[-1] != f"PASS {len(rows)}":
            raise ValueError("Icarus failed\n" + "\n".join(lines[-2:]) + sim.stderr)
        for row, line in zip(rows, lines[:-1], strict=True):
            _, cycle, lamps, state = line.split()
            if int(cycle) != row.cycle or lamps[::-1] != row.lamps or state != row.state:
                bad = [k for k, x, y in zip(g.state_bits, state, row.state, strict=True) if x != y]
                raise ValueError(f"MineChip / Icarus differ at edge {row.cycle}: {bad[:8]}")


def write(path, rows):
    with path.open("w", newline="", encoding="utf8") as f:
        out = csv.writer(f)
        out.writerow(
            (
                "edge",
                "inputs",
                "bus",
                "address",
                "data",
                "wstrb",
                "rd",
                "result",
                "lamps_left_to_right",
                "led",
            )
        )
        for r in rows:
            out.writerow(
                (
                    r.cycle,
                    bits(r.switches),
                    r.event,
                    f"{r.address:08x}" if r.event else "",
                    f"{r.data:08x}" if r.event else "",
                    f"{r.strobe:x}" if r.event else "",
                    f"x{r.rd}" if r.rd else "",
                    f"{r.result:08x}" if r.rd else "",
                    r.lamps,
                    f"{r.led:04x}",
                )
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ram", type=Path, help="program from the board switches before running")
    parser.add_argument("--edges", type=int, default=100)
    parser.add_argument("--nibble", type=int, default=0, choices=range(16))
    parser.add_argument("--icarus", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if not 1 <= args.edges <= 4096:
        parser.error("expected 1..4096 run clocks")
    start = programming(load(args.ram)) if args.ram else []
    g = graph()
    rows = run(start + [(args.nibble << 4) | (4 if start else 0)] * args.edges, g)
    for r in rows:
        if r.event == "store" or r.trap:
            print(
                f"{r.cycle:4d}  {r.event:5s}  {r.address:08x}  {r.data:08x}  LED={r.led:04x}"
                + ("  TRAP" if r.trap else "")
            )
            if r.trap:
                break
    if args.icarus:
        compare_icarus(g, rows)
        print(f"Icarus PASS | {len(rows)} edges | {len(g.state_bits)} Q + 24 lamps")
    if args.out:
        write(args.out, rows)


if __name__ == "__main__":
    main()
