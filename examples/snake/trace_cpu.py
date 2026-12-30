"""Observe a real VexRiscv executing the snake MMIO program in a CPU-only fixture.

There is no game state, collision logic or lamp sequence in the stimulus. Two
arbitrary byte sources are read over the core's actual Wishbone port. The bench
checks the arithmetic and protocol only *after* recording the core's activity.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling.native8 import _settle
from examples.frontend.serv_trace.generate import simulate
from examples.snake import cpu
from examples.vexriscv import observe, prepare
from rededa import gold, reference_rtl_native, rtl_proof, rv32_assembler, rv32_profile
from rededa.rtl import read_design

snake_profile = rv32_profile.load("rv32-load-store")

require = observe.require
TOP = "snake_cpu_probe"
PROGRAMS = ("snake", "short", "cached")
CORE = {
    **observe.CPU,
    "decode_arbitration_isValid": 1,
    "decode_arbitration_isStuck": 1,
    "memory_arbitration_haltItself": 1,
}
BUS = {
    "fetch": 1,
    "pc": 32,
    "instruction": 32,
    "cyc": 1,
    "stb": 1,
    "ack": 1,
    "we": 1,
    "db_addr": 32,
    "db_out": 32,
    "db_in": 32,
    "sel": 4,
}
INPUTS = [
    "reset",
    "grant",
    *(f"raw[{i}]" for i in range(32)),
    *(f"head[{i}]" for i in range(8)),
    *(f"delta[{i}]" for i in range(8)),
]
PROBE = """
module snake_cpu_probe(
    input wire clk, reset, grant,
    input wire [31:0] raw,
    input wire [7:0] head, delta,
    output wire [@MSB@:0] probe
);
    wire [@CPU@:0] inner;
    wire [29:0] pc_word, data_word;
    wire [31:0] pc = {pc_word,2'b0};
    wire [31:0] db_addr = {data_word,2'b0};
    wire [31:0] db_in = (db_addr == 32'h100) ? {24'b0,head} :
                       (db_addr == 32'h104) ? {24'b0,delta} : 32'b0;
    wire [31:0] instruction, db_out;
    wire [3:0] sel;
    wire i_cycle, i_strobe, cyc, stb, we;
    wire fetch = i_cycle && i_strobe;
    wire ack = cyc && stb && !reset && grant;
    snake_profile check(.raw(raw),.pc_word(pc_word[5:0]),.instruction(instruction));
    VexRiscv cpu (
        .observed_cpu(inner),
        .externalResetVector(32'b0), .timerInterrupt(1'b0), .softwareInterrupt(1'b0),
        .externalInterruptArray(32'b0), .clk(clk), .reset(reset),
        .iBusWishbone_CYC(i_cycle), .iBusWishbone_STB(i_strobe), .iBusWishbone_ACK(fetch),
        .iBusWishbone_WE(), .iBusWishbone_ADR(pc_word), .iBusWishbone_DAT_MISO(instruction),
        .iBusWishbone_DAT_MOSI(), .iBusWishbone_SEL(), .iBusWishbone_ERR(1'b0),
        .iBusWishbone_CTI(), .iBusWishbone_BTE(),
        .dBusWishbone_CYC(cyc), .dBusWishbone_STB(stb), .dBusWishbone_ACK(ack),
        .dBusWishbone_WE(we), .dBusWishbone_ADR(data_word), .dBusWishbone_DAT_MISO(db_in),
        .dBusWishbone_DAT_MOSI(db_out), .dBusWishbone_SEL(sel), .dBusWishbone_ERR(1'b0),
        .dBusWishbone_CTI(), .dBusWishbone_BTE()
    );
    assign probe = {inner,@BUS@};
endmodule
"""


# A separate ISA-field specification. In particular, jump legality is based
# on the full signed J-immediate plus the byte PC, not the DUT carry rule.
GUARD_SPEC = """
module snake_profile(input wire [31:0] raw, input wire [5:0] pc_word,
                     output wire [31:0] instruction);
    wire [6:0] op = raw[6:0];
    wire [4:0] rd = raw[11:7];
    wire [4:0] a = raw[19:15];
    wire [4:0] b = raw[24:20];
    wire [2:0] funct3 = raw[14:12];
    wire [11:0] s_offset = {raw[31:25],rd};
    wire [31:0] displacement = {{12{raw[31]}},raw[19:12],raw[20],raw[30:21],1'b0};
    wire [31:0] target = {24'b0,pc_word,2'b00} + displacement;
    wire imm = op == 7'h13 && rd < 4 && a < 4 && funct3 == 0;
    wire add = op == 7'h33 && rd < 4 && a < 4 && b < 4 && funct3 == 0 && raw[31:25] == 0;
    wire lw = op == 7'h03 && rd > 0 && rd < 4 && a == 0 && funct3 == 2 &&
              (raw[31:20] == 12'h100 || raw[31:20] == 12'h104);
    wire sw = op == 7'h23 && b < 4 && a == 0 && funct3 == 2 &&
              (s_offset == 12'h108 || s_offset == 12'h10c);
    wire jal = op == 7'h6f && rd == 0 && target < 256 && target[1:0] == 0;
    assign instruction = (imm || add || sw || lw || jal) ? raw : 32'h00000013;
endmodule
"""


def prove_guard(out):
    """Exhaustive two-state property over 32 free machine bits and six PC bits."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=False)
    spec = out / "spec.sv"
    spec.write_bytes(GUARD_SPEC.encode("ascii"))
    graph = read_design(cpu.PROFILE, "snake_profile", frontend="native")
    require(len(graph.inputs) == 38 and not graph.state_bits, "incomplete guard")
    evidence = out / "proof"
    result = rtl_proof.prove([spec], "snake_profile", graph, evidence)
    require(result["status"] == "PROVED", "decoder and abstract ISA differ")
    replay = rtl_proof.prove([spec], "snake_profile", graph, evidence, replay=True)
    require(replay["status"] == "PROVED", "guard replay failed")
    return dict(
        status="PROVED",
        replay="PROVED",
        inputs=38,
        bits=32,
        spec_sha256=hashlib.sha256(spec.read_bytes()).hexdigest(),
        miter=result["miter_sha256"],
    )


def elaborate(full=False):
    # Stage tap wires in a private file. The actual RTL source is untouched.
    source, profile = cpu.sources()
    if full:
        source = prepare.sources()[0]
    raw = source.read_text(encoding="ascii")
    width = sum(CORE.values())
    raw = observe._once(
        raw, "module VexRiscv (", f"module VexRiscv (\n  output wire [{width - 1}:0] observed_cpu,"
    )
    body, end, rest = raw.partition("endmodule")
    require(end and "observed_cpu" in body, "unexpected VexRiscv source")
    core = body + "assign observed_cpu = {" + ",".join(reversed(CORE)) + "};\n" + end + rest
    probe = (
        PROBE.replace("@MSB@", str(width + sum(BUS.values()) - 1))
        .replace("@CPU@", str(width - 1))
        .replace("@BUS@", ",".join(reversed(BUS)))
    )
    with TemporaryDirectory(prefix="vex-snake-observer-") as root:
        paths = [Path(root) / "cpu.v", profile, Path(root) / "ports.sv"]
        paths[0].write_text(core, encoding="ascii")
        paths[-1].write_text(probe, encoding="ascii")
        if full:
            module = reference_rtl_native.compile_module(paths, TOP, defines=cpu.DEFINES)
            graph = gold.decode(module, list(module["netnames"]), tool=gold.SELF_ENGINE)
        else:
            graph = read_design(
                paths,
                TOP,
                defines=cpu.DEFINES,
                frontend="native",
                adder="prefix",
                case_style="parallel",
            )
    require(list(graph.inputs) == INPUTS and graph.clock == "clk", "invalid observer ports")
    return graph


def _bits(pins):
    return sum(int(b) << i for i, b in enumerate(pins))


class Processor:
    """Use the native synthesis graph for the target, a separate RTL evaluator for the full core."""

    def __init__(self, full=False):
        self.full = full
        self.g = g = elaborate(full)
        states = g.state if full else g.state_bits
        self.q = "0" * len(states)
        self.indices = [list(states).index(name) for name in cpu.ADDRESS_Q]
        self.outputs = [
            g.outputs[f"probe[{i}]"] for i in range(sum(CORE.values()) + sum(BUS.values()))
        ]
        if not full:
            require(list(g.outputs.values()) == self.outputs, "invalid output order")

    def step(self, reset, grant, words, head, delta):
        addr = _bits(self.q[i] for i in self.indices)
        word = words[addr]
        pins = (
            f"{int(reset)}{int(grant)}"
            + f"{word:032b}"[::-1]
            + f"{head:08b}"[::-1]
            + f"{delta:08b}"[::-1]
        )
        if self.full:
            g = self.g
            values = {"0": 0, "1": 1, "x": 2, "z": 2}
            values.update(zip(g.inputs.values(), map(int, pins), strict=True))
            values.update(zip(g.state.values(), map(int, self.q), strict=True))
            _settle(g.gates, values)
            self.q = "".join(str(values[p]) for p in g.next_state.values())
            raw = "".join(str(values[p]) for p in self.outputs)
            require("2" not in raw + self.q, "unknown CPU probe")
        else:
            raw, self.q = simulate(self.g, pins, self.q)
        data = {}
        start = 0
        for name, width in {**BUS, **CORE}.items():
            data[name] = int(raw[start : start + width][::-1], 2)
            start += width
        require(
            data["pc"] & 255 == addr * 4 and data["instruction"] == word,
            "hardware fetch or guard differs from instruction memory",
        )
        return data


def inputs(index):
    """Independent nontrivial byte data, including negative increments and wraparound."""
    return (index * 73 + 251) & 255, (1, 8, 255, 248, 0, 127, 128, 17)[index % 8]


def execute(proc, image, steps, *, stalls=False):
    words = snake_profile.validate(image.words)
    require(type(steps) is int and 1 <= steps <= 4096, "expected 1..4096 transactions")
    proc.q = "0" * len(proc.q)
    index = 0
    records = []
    for edge in range(steps * 65 + 100):
        head, delta = inputs(index)
        grant = not stalls or edge % 7 not in {0, 1}
        row = proc.step(edge == 0, grant, words, head, delta)
        records.append(row)
        if row["ack"] and row["we"] and row["db_addr"] == 0x108:
            index += 1
            if index == steps:
                return records
    raise ValueError(f"VexRiscv produced only {index} of {steps} requested data writes")


def compare(rows, full):
    """Compare active buses, all hazard timing and every architectural side effect.

    A full upstream PC can fetch the 65th word speculatively during the JAL
    flush. Both test fixtures expose only six *word* address pins. Compare
    every fetch at those pins and separately require the complete 32-bit PC
    to match at retirement. Never mask a committed address.
    """
    require(len(rows) == len(full), "different number of pipeline cycles")
    controls = (
        "cyc",
        "stb",
        "ack",
        "fetch",
        "instruction",
        "writeBack_arbitration_isFiring",
        "_zz_1",
        "decode_arbitration_isValid",
        "decode_arbitration_isStuck",
        "memory_arbitration_haltItself",
    )
    speculative = []
    for i, (left, right) in enumerate(zip(rows, full, strict=True), 1):
        fields = list(controls)
        if left["cyc"]:
            fields.extend(["we", "db_addr", "sel", "db_in", "db_out"])
        if left["writeBack_arbitration_isFiring"]:
            fields.extend(["writeBack_PC", "writeBack_INSTRUCTION"])
        if left["_zz_1"]:
            fields.extend(
                ["lastStageRegFileWrite_payload_address", "lastStageRegFileWrite_payload_data"]
            )
        for name in fields:
            require(left[name] == right[name], f"full CPU disagrees at edge {i}, {name}")
        require(
            left["pc"] == right["pc"] & 255 and left["pc"] % 4 == 0,
            f"ROM address mismatch at edge {i}",
        )
        if right["fetch"] and right["pc"] >= 256:
            speculative.append(dict(edge=i, pc=right["pc"], word_address=left["pc"] // 4))
    return speculative


def firmware(program):
    require(program in PROGRAMS, "unknown firmware")
    return rv32_assembler.assemble((cpu.HERE / (program + ".S")).read_text(encoding="utf8"))


def verify(rows, steps, image):
    """Check the reference programs and MMIO transaction stream independently."""
    program = next((name for name in PROGRAMS if image.words == firmware(name).words), None)
    require(program is not None, "this trace oracle covers only the known firmware images")
    cached = program == "cached"
    groups = {"snake": 15, "short": 1, "cached": 20}[program]
    registers = (2, 1) if program == "short" else (1, 2)
    loop, stride = (2, 3) if cached else (1, 4)
    jump = loop + stride * groups
    pending = None
    sequence = []
    writes = []
    commits = []
    register_writes = []
    for i, row in enumerate(rows, 1):
        valid = row["cyc"] and row["stb"]
        require(
            row["cyc"] == row["stb"] and (not row["ack"] or valid),
            f"invalid Wishbone control at edge {i}",
        )
        require(
            row["pc"] % 4 == 0
            and 0 <= row["pc"] < 256
            and row["instruction"] == image.words[row["pc"] >> 2],
            f"incorrect fetch at edge {i}",
        )
        transaction = (row["we"], row["db_addr"], row["sel"], row["db_out"] if row["we"] else None)
        if pending is not None:
            require(
                valid and pending == transaction, f"Wishbone request changed before ACK at edge {i}"
            )
        pending = transaction if valid and not row["ack"] else None
        if valid:
            require(
                row["sel"] == 15
                and row["db_addr"] in (snake_profile.stores if row["we"] else snake_profile.loads),
                f"invalid memory access at edge {i}",
            )
            if row["ack"]:
                sequence.append((row["db_addr"], row["db_out"] if row["we"] else row["db_in"]))
                if row["db_addr"] == 0x108:
                    writes.append(i)
        if row["writeBack_arbitration_isFiring"]:
            pc = row["writeBack_PC"]
            require(
                pc % 4 == 0
                and 0 <= pc < 256
                and row["writeBack_INSTRUCTION"] == image.words[pc // 4],
                f"illegal retirement at edge {i}",
            )
            commits.append(pc // 4)
        if row["_zz_1"]:
            register_writes.append(
                (
                    row["lastStageRegFileWrite_payload_address"],
                    row["lastStageRegFileWrite_payload_data"],
                )
            )
    check = [(0x10C, 0)]
    rf = [(0, 0)]
    if cached:
        # One LW initializes x1. The head port continues changing in the
        # stimulus; reloading it at a branch would corrupt the trajectory.
        seed = accumulator = position = inputs(0)[0]
        check.append((0x100, seed))
        rf.append((1, seed))
        positions = []
    for index in range(steps):
        a, b = inputs(index)
        if cached:
            # The LW data bus zero-extends. Compute the destination byte
            # separately by walking signed displacements on a 256-cell ring.
            accumulator = (accumulator + b) & 0xFFFF_FFFF
            displacement = b if b < 128 else b - 256
            position = (position + displacement) % 256
            positions.append(position)
            check.extend([(0x104, b), (0x108, accumulator)])
            rf.extend([(2, b), (1, accumulator)])
        else:
            check.extend([(0x100, a), (0x104, b), (0x108, a + b)])
            rf.extend([(registers[0], a), (registers[1], b), (3, a + b)])
    if cached:
        mmio = [value & 255 for addr, value in sequence if addr == 0x108]
        require(mmio == positions, "wrong 8-bit MMIO position")
    require(
        pending is None and sequence == check, "unexpected MMIO sequence or CPU arithmetic result"
    )
    require(register_writes == rf, "load, add or writeback dependency failed")
    # Stop on the last ACK. A posted SW normally reaches WB on the next
    # edge. A delayed ACK can overlap that SW, and even the following JAL.
    # The two-stall source in execute() cannot delay the response beyond it.
    expected = list(range(loop))
    for index in range(steps):
        if index and not index % groups:
            expected.append(jump)
        word = loop + stride * (index % groups)
        expected.extend(range(word, word + stride))
    final_waits = 0
    for row in reversed(rows[:-1]):
        if row["ack"] or not (row["cyc"] and row["we"] and row["db_addr"] == 0x108):
            break
        final_waits += 1
    if not final_waits:
        expected.pop()
    elif final_waits > 1 and steps % groups == 0:
        expected.append(jump)
    require(commits == expected, "wrong retirement order or failed jump flush")
    stalls = sum(r["decode_arbitration_isValid"] and r["decode_arbitration_isStuck"] for r in rows)
    require(len(writes) == steps and stalls > 0, "missing CPU stores or load dependencies")
    report = dict(
        status="PASS",
        steps=len(writes),
        edges=len(rows),
        first_step_edge=writes[0],
        step_edges=writes,
        step_intervals=sorted(set(b - a for a, b in zip(writes, writes[1:]))),
        fetches=sum(row["fetch"] for row in rows),
        retired=len(commits),
        jumps=commits.count(jump),
        rf_writes=len(register_writes),
        loads=sum(addr in snake_profile.loads for addr, _ in sequence),
        stores=steps + 1,
        init_writes=1,
        decode_stalls=stalls,
        bus_waits=sum(row["cyc"] and not row["ack"] for row in rows),
        load_waits=sum(row["memory_arbitration_haltItself"] for row in rows),
    )
    if cached:
        # Preserve the actual register port and store samples for a direct
        # comparison with the CSV, independently of the calculated values.
        x1 = [value for reg, value in register_writes if reg == 1]
        report["accumulator"] = dict(
            head_reads=sum(addr == 0x100 for addr, _ in sequence),
            delta_reads=sum(addr == 0x104 for addr, _ in sequence),
            seed=x1[0],
            x1_u32=x1[1:],
            mmio_u8=mmio,
        )
    return report


def run(out, steps=100, *, program="snake"):
    image = firmware(program)
    target, upstream = Processor(), Processor(full=True)
    out = Path(out)
    out.mkdir(exist_ok=False, parents=True)

    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    result = dict(
        format="minechip/snake-cpu-trial-1",
        top=cpu.TOP,
        firmware=program + ".S",
        guard_proof=prove_guard(out / "guard"),
        status="PASS",
        scope="CPU RTL with independent byte peripherals. No game or physical timing simulated.",
        upstream=prepare.REVISION,
        full_core_sha256=prepare.VARIANT_SHA256,
        core_sha256=sha(cpu.CPU),
        guard_sha256=sha(cpu.PROFILE),
        program_sha256=hashlib.sha256(image.hex().encode("ascii")).hexdigest(),
        byte_addressed_pc_page=256,
        rom_word_address_pins=6,
        comparison="Synthesis graph vs full two-state RTL. All ROM pins, active Wishbone transfers, stalls, register writes and 32-bit retirement PCs.",
    )
    for waits, name in ((False, "direct"), (True, "backpressure")):
        rows = execute(target, image, steps, stalls=waits)
        full = execute(upstream, image, steps, stalls=waits)
        speculative = compare(rows, full)
        trial = verify(rows, steps, image)
        path = out / (name + ".csv")
        with path.open("x", newline="", encoding="ascii") as log:
            writer = csv.writer(log)
            writer.writerow(["edge", "full_pc_byte", *rows[0]])
            for i, (row, other) in enumerate(zip(rows, full, strict=True), 1):
                writer.writerow([i, other["pc"], *row.values()])
        trial.update(full_speculative_prefetch=speculative, trace_sha256=sha(path))
        result[name] = trial
    (out / "results.json").write_bytes((json.dumps(result, indent=2) + "\n").encode())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--program", choices=PROGRAMS, default="snake")
    args = parser.parse_args()
    report = run(args.out, args.steps, program=args.program)
    for name in ("direct", "backpressure"):
        r = report[name]
        print(
            f"{name} PASS | {r['steps']} steps | {r['edges']} edges | {r['fetches']} fetches | "
            f"{r['retired']} retirements | {r['jumps']} jumps | {r['bus_waits']} wait states"
        )


if __name__ == "__main__":
    main()
