"""External switch traces for the four hierarchical memory examples.

All expected bits come from an independent Python word model. A separate
Icarus run must agree on every lamp and every memory bit before publication.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from rededa import macro_rtl, macrogen

TOPS = ("banked_sram", "rom_to_ram", "generated_banks", "indirect")
RTL = HERE / "rtl"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def bits(n, width):
    check(0 <= n < 1 << width, "bus value out of range")
    return f"{n:0{width}b}"[::-1]


def design(top):
    check(top in TOPS, "unknown macro example")
    file = RTL / (top + ".json")
    specs = (
        [macrogen.from_dict(v, RTL) for v in json.loads(file.read_text())]
        if file.is_file()
        else []
    )
    return macro_rtl.split(
        RTL / (top + ".sv"), top, [s.descriptor for s in specs]
    ), specs


def fields(pins):
    groups = {}
    for pin in pins:
        m = re.fullmatch(r"(\w+)(?:\[([0-9]+)\])?", pin)
        check(m is not None, f"unsupported port {pin}")
        name = m[1]
        i = groups.get(name, 0)
        check(i == int(m[2] or 0), f"{name} must be packed in ascending bit order")
        groups[name] = i + 1
    check(
        list(pins)
        == [
            name if w == 1 else f"{name}[{i}]"
            for name, w in groups.items()
            for i in range(w)
        ],
        "example ports must use contiguous bit groups",
    )
    return groups


@dataclass(frozen=True)
class Sample:
    drive: str
    expected: str
    expected_q: str
    phase: str


class Model:
    def __init__(self, d, specs):
        self.d = d
        self.ins = fields(d.inputs)
        self.rom = next((s.words for s in specs if s.kind == "rom"), ())
        self.rows = {m.path: [0] * m.depth for m in d.instances if m.kind == "sram"}
        self.previous = ""
        self.samples = []

    def drive(self, pins, clock=0):
        check(not pins.keys() - self.ins.keys(), "unknown switch name")
        return "".join(
            bits(pins.get(name, 0), w) for name, w in self.ins.items()
        ) + str(clock)

    def snapshot(self):
        return "".join(
            bits(v, m.width)
            for m in self.d.instances
            if m.kind == "sram"
            for v in self.rows[m.path]
        )

    def cycle(self, t, edge):
        # Each branch implements the wrapper-level specification directly.
        # No lowered graph is used to calculate the expected values.
        ram = self.rows
        if self.d.top == "indirect":
            index, payload = ram["pointers"], ram["values"]
            slot = t["slot"]
            old = index[slot]
            if edge and t["write_data"] and old < 7:
                payload[old] = t["data"]
            if edge and t["write_index"]:
                index[slot] = t["address"]
            current = index[slot]
            return current ^ (payload[current] if current < 7 else 0)
        address = t["addr"]
        if self.d.top == "rom_to_ram":
            bank = ram["scratch"]
            source = self.rom[t["index"]] if t["index"] < 13 else 0
            if edge and t["load"] and address < 13:
                bank[address] = source ^ t["mask"]
            return (bank[address] if address < 13 else 0) ^ t["mask"]
        selected, row = divmod(address, 8)
        if self.d.top == "banked_sram":
            bank = ram[f"bank{selected}"]
            data = t["din"]
        else:
            bank = ram[f"lanes[{selected}].cell_i.ram"]
            data = t["data"]
        if edge and t["write"] and row < len(bank):
            bank[row] = data
        return bank[row] if row < len(bank) else 0

    def emit(self, phase, pins, clk=0):
        drive = self.drive(pins, clk)
        edge = self.previous and self.previous[-1] == "0" and clk
        if edge:
            check(
                self.previous[:-1] == drive[:-1],
                "rising edge requires a stable setup sample",
            )
        data = {name: pins.get(name, 0) for name in self.ins}
        y = self.cycle(data, edge)
        self.samples.append(
            Sample(drive, bits(y, len(self.d.outputs)), self.snapshot(), phase)
        )
        self.previous = drive

    def pulse(self, phase, pins, high=None):
        self.emit(phase + "_setup", pins)
        self.emit(phase + "_edge", pins, 1)
        if high is not None:
            self.emit(phase + "_high_hold", high, 1)
        self.emit(phase + "_fall", high if high is not None else pins)

    def direct(self):
        rom = self.d.top == "rom_to_ram"
        count = 1 << self.ins["addr"]
        width = len(self.d.outputs)
        mask = (1 << width) - 1

        def control(a, v=0, we=0):
            if rom:
                # Visit every ROM location including the three invalid codes.
                src = (a * 5 + 3) % 16
                word = self.rom[src] if src < len(self.rom) else 0
                return {"addr": a, "index": src, "load": we, "mask": v ^ word}
            value = "din" if self.d.top == "banked_sram" else "data"
            return {"addr": a, value: v, "write": we}

        # High-level changes leave WE asserted while selecting a different row.
        # This catches a transparent storage element, even across bank boundaries.
        for a in range(count):
            neighbor = (a + 1) % count
            self.pulse(
                "fill",
                control(a, mask, 1),
                control(neighbor, mask ^ 1 if neighbor else 0, 1),
            )
            self.emit("neighbor", {"addr": neighbor})
        for a in reversed(range(count)):
            self.pulse("disabled", control(a, 0))
            self.pulse("overwrite", control(a, 0, 1))
            self.emit("read_after_write", {"addr": a})
        if rom:
            for invalid in (13, 14, 15):
                self.pulse(
                    "invalid_rom", {"index": invalid, "addr": 2, "mask": 0, "load": 1}
                )
                self.emit("raw_rom_miss", {"addr": 2})
        for bit in range(width):
            a = bit % 4
            self.pulse("walking_one", control(a, 1 << bit, 1))
            self.pulse("walking_zero", control(a, mask ^ (1 << bit), 1))
        for a in range(count):
            value = (5 + 9 * (a ^ (a >> 1))) & mask
            self.pulse("retain", control(a, value, 1))
        for a in reversed(range(count)):
            self.emit("final_sweep", {"addr": a})

    def indirect(self):
        for a in range(8):
            slot = a % 4
            index = {"slot": slot, "write_index": 1, "address": a}
            self.pulse("point", index)
            self.pulse(
                "write_data",
                {"slot": slot, "write_data": 1, "data": 31},
                {
                    "slot": slot ^ 1,
                    "write_data": 1,
                    "write_index": 1,
                    "data": 19,
                    "address": 7 - a,
                },
            )
            self.emit("neighbor", {"slot": slot ^ 1})
            self.pulse("disabled", {"slot": slot, "data": a, "address": a ^ 7})
            # Both arrays see the old pointer at the rising edge.
            self.pulse(
                "concurrent",
                {
                    "slot": slot,
                    "write_data": 1,
                    "write_index": 1,
                    "address": (a + 1) % 8,
                    "data": 10 ^ a,
                },
            )
            self.pulse("restore_pointer", index)
            self.emit("read_old_target", {"slot": slot})
        for a in range(7):
            self.pulse("point_for_retain", {"write_index": 1, "address": a})
            self.pulse("retain", {"write_data": 1, "data": (7 + 5 * a) & 31})
        for slot, a in enumerate([6, 1, 4, 7]):
            self.pulse("retain_pointer", {"slot": slot, "write_index": 1, "address": a})
        for slot in reversed(range(4)):
            self.emit("final_sweep", {"slot": slot})

    def build(self):
        self.emit("power_on", {})
        if self.d.top == "indirect":
            self.indirect()
        else:
            self.direct()
        commands = self.samples.copy()
        check(
            commands[-1].drive.strip("0") == "" and "1" in commands[-1].expected_q,
            "workload must park with a nonzero signature",
        )
        self.samples = []
        name = "slot" if self.d.top == "indirect" else "addr"
        # Visit all externally selectable rows, then park the panel again.
        for a in [*range(1 << self.ins[name]), 0]:
            self.emit("readback", {name: a})
        check(
            all(row.expected_q == commands[-1].expected_q for row in self.samples),
            "readback changed state",
        )
        return commands, self.samples

    def clear(self):
        """Prepare the simulator through external writes, never a hierarchical assignment."""
        setup = []

        def pulse(**pins):
            setup.extend(self.drive(pins, level) for level in (0, 1, 0))

        if self.d.top == "indirect":
            for a in range(7):
                pulse(write_index=1, address=a)
                pulse(write_data=1)
            for slot in range(4):
                pulse(write_index=1, slot=slot)
        else:
            for a in range(1 << self.ins["addr"]):
                if self.d.top == "rom_to_ram":
                    pulse(load=1, addr=a, index=15)
                else:
                    pulse(write=1, addr=a)
        setup.append(self.drive({}))
        return setup


def harness(d, initial, count):
    n = len(d.inputs) + 1
    wires = [f".{d.clock}(pins[{n - 1}])"]
    for packed, signals in [("pins", d.inputs), ("lamps", d.outputs)]:
        offset = 0
        for name, width in fields(signals).items():
            wires.append(f".{name}({packed}[{offset + width - 1}:{offset}])")
            offset += width
    qpins = ",".join("dut." + k for k in reversed(d.state_bits))
    return f"""// Generated passive probes. All setup goes through external pins.
module tb;
    reg [{n - 1}:0] pins;
    reg [{n - 1}:0] vectors [0:{initial + count - 1}];
    wire [{len(d.outputs) - 1}:0] lamps;
    {d.top} dut({", ".join(wires)});
    wire [{len(d.state_bits) - 1}:0] q = {{{qpins}}};
    integer i;
    initial begin
        $readmemb("drive.mem", vectors);
        pins = 0;
        #1;
        for (i=0; i<{initial + count}; i=i+1) begin
            pins = vectors[i];
            #1;
            if (i=={initial - 1} && q !== 0) $fatal(1,"zero precondition failed");
            if (i>={initial}) $display("%b %b", lamps, q);
        end
    end
endmodule
"""


def verify_log(samples, raw):
    for i, (row, line) in enumerate(zip(samples, raw.splitlines(), strict=True)):
        check(
            line == row.expected[::-1] + " " + row.expected_q[::-1],
            f"Icarus mismatch at vector {i} phase {row.phase}, got {line}",
        )


def save_csv(path, samples):
    with path.open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(("drive", "expected", "expected_q", "phase"))
        writer.writerows((s.drive, s.expected, s.expected_q, s.phase) for s in samples)


def simulate(model, samples, models, directory):
    d = model.d
    initial = model.clear()
    shutil.copyfile(RTL / (d.top + ".sv"), directory / "top.sv")
    (directory / "models.sv").write_text(models, encoding="utf8")
    (directory / "bench.sv").write_text(
        harness(d, len(initial), len(samples)), encoding="utf8"
    )
    (directory / "drive.mem").write_text(
        "".join(v[::-1] + "\n" for v in [*initial, *(s.drive for s in samples)]),
        encoding="ascii",
    )
    argv = [
        "iverilog",
        "-g2012",
        "-s",
        "tb",
        "-o",
        "bench.vvp",
        "models.sv",
        "top.sv",
        "bench.sv",
    ]
    compile_log = subprocess.run(
        argv, cwd=directory, check=False, capture_output=True, timeout=60
    )
    (directory / "compile.log").write_bytes(compile_log.stdout + compile_log.stderr)
    check(
        compile_log.returncode == 0,
        "Icarus compilation failed\n"
        + compile_log.stderr.decode("utf8", errors="replace")[-1600:],
    )
    run = subprocess.run(
        ["vvp", "bench.vvp"],
        cwd=directory,
        check=False,
        capture_output=True,
        timeout=60,
    )
    (directory / "simulation.log").write_bytes(run.stdout)
    check(
        run.returncode == 0,
        "Icarus simulation failed\n"
        + (run.stdout + run.stderr).decode("utf8", errors="replace")[-1600:],
    )
    verify_log(samples, run.stdout.decode("ascii"))
    return len(initial)


def generate(top, out):
    d, specs = design(top)
    model = Model(d, specs)
    main, readback = model.build()
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    models = macrogen.GENERIC_RAM + "\n" + "\n".join(s.model for s in specs)
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        setup = simulate(model, main + readback, models, work)
        bench = out / (top + ".csv")
        sweep = out / (top + ".readback.csv")
        save_csv(bench, main)
        save_csv(sweep, readback)
        summary = {
            "top": top,
            "clock": d.clock,
            "input_order": [*d.inputs, d.clock],
            "output_order": d.outputs,
            "state_order": d.state_bits,
            "initial_q": "0" * len(d.state_bits),
            "final_q": main[-1].expected_q,
            "retained_words": model.rows,
            "vectors": len(main),
            "readback_vectors": len(readback),
            "rising_edges": sum(v.phase.endswith("_edge") for v in main),
            "external_setup_samples": setup,
            "icarus_compared": len(main) + len(readback),
            "status": "PASS",
            "scope": "Python word model vs Icarus. Continuous RTL readback. No Minecraft reload claim.",
            "sha256": {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in [
                    bench,
                    sweep,
                    work / "top.sv",
                    work / "models.sv",
                    work / "bench.sv",
                    work / "simulation.log",
                ]
            },
        }
        report = out / (top + ".json")
        report.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
        with ZipFile(
            out / (top + ".evidence.zip"), "w", ZIP_DEFLATED, compresslevel=9
        ) as z:
            for file in [*sorted(work.iterdir()), report, bench, sweep]:
                if file.suffix != ".vvp":
                    z.write(file, file.name)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", choices=TOPS)
    parser.add_argument("--out", type=Path, default=ROOT / "build" / "macro-traces")
    args = parser.parse_args()
    for top in [args.top] if args.top else TOPS:
        report = generate(top, args.out)
        print(
            top,
            report["status"],
            report["vectors"],
            "vectors",
            report["rising_edges"],
            "edges",
            report["readback_vectors"],
            "read-only samples",
            flush=True,
        )


if __name__ == "__main__":
    main()
