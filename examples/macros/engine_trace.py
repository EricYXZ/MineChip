"""Icarus reference for the self-starting ROM-to-SRAM controller."""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from examples.macros.qualify import Sample, bits, check, save_csv
from rededa.hierarchy import GENERIC_ROM
from rededa.macro_rtl import split
from rededa.macrogen import GENERIC_RAM

TOP = "memory_engine"
SOURCE = HERE / "rtl" / (TOP + ".sv")
PROGRAM = (1, 2, 4, 8, 12, 6, 3, 9)


def bench(d, count, restart):
    probes = ",".join("dut." + pin for pin in reversed(d.state_bits))
    initial = "\n".join("        dut." + pin + " = 1'b0;" for pin in d.state_bits)
    return f"""// One-time power-on precondition. No internal state changes by the
// fixture after the first edge. CLK and reset are the only driven pins.
module tb;
    reg clk, reset;
    wire [3:0] led;
    memory_engine dut(.clk(clk), .reset(reset), .led(led));
    wire [{len(d.state_bits) - 1}:0] q={{{probes}}};
    reg [{len(d.state_bits) - 1}:0] prior;
    reg [3:0] step, old_led, pattern, previous;
    reg write;
    integer i;
    initial begin
        clk=0;
        reset=0;
        #1;
{initial}
        #1;
        if (q !== 0) $fatal(1,"zero precondition failed");
        for (i=0; i<{count}; i=i+1) begin
            reset=(i=={restart});
            #1;
            prior=q;
            old_led=led;
            step=dut.step;
            write=dut.load;
            pattern=dut.pattern;
            previous=dut.saved;
            clk=1;
            #1;
            $display("%0d %b %h %b %h %h %h %h %b %b",i,reset,step,write,pattern,previous,old_led,led,prior,q);
            clk=0;
            #1;
        end
    end
endmodule
"""


def replay(log, count=48, restart=-1):
    memory = [0] * 8
    step = led = 0
    edges = []
    samples = []

    def q():
        return "".join(bits(v, 4) for v in (*memory, step, led))

    for i, line in enumerate(log.splitlines()):
        label, r, s, we, word, read, previous, observed, old, new = line.split()
        reset = int(i == restart)
        index = step & 7
        active = int(not reset and step < 8)
        check(
            (
                int(label),
                int(r),
                int(s, 16),
                int(we),
                int(word, 16),
                int(read, 16),
                int(previous, 16),
                old[::-1],
            )
            == (i, reset, step, active, PROGRAM[index], memory[index], led, q()),
            f"pre-edge mismatch at {i}",
        )
        phase = "reset" if reset else "write" if active else "read"
        samples.append(Sample(r + "0", bits(led, 4), q(), phase + "_setup"))
        if active:
            memory[index] = PROGRAM[index]
        led = 0 if reset else PROGRAM[index] if active else 15 ^ memory[index]
        step = 0 if reset else (step + 1) % 16
        check(
            (int(observed, 16), new[::-1]) == (led, q()),
            f"Icarus state mismatch at {i}",
        )
        edges.append(
            {
                "edge": i,
                "reset": reset,
                "addr": index,
                "we": active,
                "rom": int(word, 16),
                "ram_before": int(read, 16),
                "led": led,
                "step": step,
                "expected": bits(led, 4),
                "expected_q": q(),
            }
        )
        samples.extend(
            Sample(r + level, bits(led, 4), q(), phase + suffix)
            for level, suffix in [("1", "_edge"), ("0", "_fall")]
        )
    check(len(edges) == count, "incomplete Icarus output")
    return edges, samples


def generate(out, count=48, restart=-1):
    check(
        1 <= count <= 4096 and -1 <= restart < count,
        "invalid engine trace length or restart",
    )
    d = split(SOURCE, TOP, [], allow_registers=True)
    check(
        d.inputs == ["reset"]
        and d.clock == "clk"
        and d.state_bits
        == [
            *(f"store.mem[{i}][{j}]" for i in range(8) for j in range(4)),
            *(f"{reg}[{i}]" for reg in ("step", "led") for i in range(4)),
        ],
        "unexpected state ordering",
    )
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)

    def target(suffix):
        return out / (TOP + suffix)

    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp)
        shutil.copyfile(SOURCE, work / "memory_engine.sv")
        (work / "models.sv").write_text(
            GENERIC_ROM + "\n" + GENERIC_RAM, encoding="utf8"
        )
        (work / "bench.sv").write_text(bench(d, count, restart), encoding="utf8")
        subprocess.run(
            [
                "iverilog",
                "-g2012",
                "-s",
                "tb",
                "-o",
                "bench.vvp",
                "models.sv",
                "memory_engine.sv",
                "bench.sv",
            ],
            cwd=work,
            check=True,
            timeout=60,
        )
        log = subprocess.run(
            ["vvp", "bench.vvp"],
            cwd=work,
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        ).stdout
        (work / "simulation.log").write_text(log, encoding="ascii")
        edges, samples = replay(log, count, restart)
        with target(".edges.csv").open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(edges[0]))
            writer.writeheader()
            writer.writerows(edges)
        save_csv(target(".csv"), samples)
        end = samples[-1]
        save_csv(
            target(".readback.csv"),
            [
                Sample(drive, end.expected, end.expected_q, "readback")
                for drive in ("00", "10", "00")
            ],
        )
        target(".expected.json").write_text(
            json.dumps(
                [{"q": r["expected_q"], "out": r["expected"]} for r in edges], indent=2
            )
            + "\n"
        )
        report = {
            "top": TOP,
            "clock": d.clock,
            "input_order": [*d.inputs, d.clock],
            "output_order": d.outputs,
            "state_order": d.state_bits,
            "initial_q": "0" * len(d.state_bits),
            "final_q": end.expected_q,
            "rising_edges": count,
            "writes": sum(r["we"] for r in edges),
            "vectors": len(samples),
            "external_reset_edges": [] if restart < 0 else [restart],
            "led": [e["led"] for e in edges],
            "status": "PASS",
            "scope": "Icarus from one-time all-zero Q vs independent word model. No game run.",
        }
        target(".json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
        with ZipFile(target(".evidence.zip"), "w", ZIP_DEFLATED, compresslevel=9) as z:
            for p in sorted(work.iterdir()):
                if p.suffix != ".vvp":
                    z.write(p, p.name)
            for suffix in (
                ".csv",
                ".edges.csv",
                ".readback.csv",
                ".json",
                ".expected.json",
            ):
                p = target(suffix)
                z.write(p, p.name)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out", type=Path, default=HERE.parents[1] / "build" / "macro-traces"
    )
    parser.add_argument("--edges", type=int, default=48)
    parser.add_argument("--restart", type=int, default=-1)
    opt = parser.parse_args()
    result = generate(opt.out, opt.edges, opt.restart)
    print(
        result["status"],
        result["rising_edges"],
        "edges",
        result["writes"],
        "writes",
        result["led"],
    )
