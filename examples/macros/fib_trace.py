"""Independent Icarus, ISA and optional Java-trace checks for fib_cpu.

This program does not import the synthesis, extraction or verification stack.
It reads a supplied project, never recompiles the redstone or starts Minecraft.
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
from dataclasses import asdict, dataclass
from pathlib import Path

SOURCE = Path(__file__).resolve().parent / "rtl" / "fib_cpu.sv"
# Independent ISA listing in execution-address order, including the bootstrap.
FIB = (
    0x031,
    0x100,
    0x101,
    0x020,
    0x041,
    0x102,
    0x021,
    0x100,
    0x022,
    0x101,
    0x080,
    0x203,
)


def check(condition, message):
    if not condition:
        raise ValueError(message)


def bits(value, width):
    return format(value, f"0{width}b")[::-1]


def parse_program(text):
    """An ascending list of 10-bit instruction words, each in hexadecimal."""
    raw = [v.strip() for v in text.split(",")]
    check(
        all(re.fullmatch(r"(?:0[xX])?[a-fA-F0-9]{1,3}", v) for v in raw),
        "expected comma-separated hexadecimal words",
    )
    return tuple(int(v, 16) for v in raw)


@dataclass(frozen=True)
class Program:
    width: int = 8
    words: tuple[int, ...] = FIB

    def __post_init__(self):
        check(type(self.width) is int and self.width in (4, 8), "W must be 4 or 8")
        check(2 <= len(self.words) <= 16, "LEN must be 2..16")
        check(
            all(type(w) is int and 0 <= w < 1024 for w in self.words),
            "instruction exceeds 10 bits",
        )

    @property
    def code(self):
        return sum(word << (10 * i) for i, word in enumerate(self.words))

    def fetch(self, pc):
        # The physical ROM sees exactly $clog2(LEN) low PC bits.
        row = pc & ((1 << (len(self.words) - 1).bit_length()) - 1)
        return self.words[row] if row < len(self.words) else 0

    @property
    def names(self):
        return [
            *(f"dmem.mem[{j}][{i}]" for j in range(3) for i in range(self.width)),
            *(f"pc[{i}]" for i in range(4)),
            *(f"{name}[{i}]" for name in ("acc", "led") for i in range(self.width)),
        ]


@dataclass(frozen=True)
class State:
    pc: int = 0
    acc: int = 0
    led: int = 0
    dmem: tuple[int, int, int] = (0, 0, 0)

    def q(self, w):
        return (
            "".join(bits(v, w) for v in self.dmem)
            + bits(self.pc, 4)
            + bits(self.acc, w)
            + bits(self.led, w)
        )


@dataclass(frozen=True)
class Edge:
    index: int
    reset: int
    op: int
    read: int
    we: int
    before: State
    after: State


def step(program, state, reset=False, index=0):
    """An edge consumes only pre-edge values, even for combined control bits."""
    op = program.fetch(state.pc)
    addr = op & 3
    read = state.dmem[addr] if addr < 3 else 0
    we = int(bool(op & 0x100) and not reset)
    if reset:
        after = State(dmem=state.dmem)
    else:
        memory = list(state.dmem)
        if we and addr < 3:
            memory[addr] = state.acc
        acc = state.acc
        if op & 0x040:
            acc = (state.acc + read) & ((1 << program.width) - 1)
        elif op & 0x020:
            acc = op & 15 if op & 0x010 else read
        after = State(
            op & 15 if op & 0x200 else (state.pc + 1) & 15,
            acc,
            state.acc if op & 0x080 else state.led,
            tuple(memory),
        )
    return Edge(index, int(reset), op, read, we, state, after)


def execute(program, count, *, manual=False):
    check(type(count) is int and 1 <= count <= 65536, "edge count must be 1..65536")
    state = State()
    frames = []
    for i in range(count):
        edge = step(program, state, manual and i in (0, count - 1), i)
        frames.append(edge)
        state = edge.after
    return frames


def manual_vectors(frames, w):
    def sample(drive, q):
        return drive, bits(q.led, w), q.q(w)

    yield sample("00", State())
    for e in frames:
        r = str(e.reset)
        yield sample(r + "0", e.before)
        yield sample(r + "1", e.after)
        yield sample(r + "0", e.after)
    yield sample("00", frames[-1].after)


# Independent behavioral memories. Neither this testbench nor the software
# model imports the compiler's macro models or its generated test program.
MODELS = r"""
module rededa_rom #(parameter integer DEPTH=2, WIDTH=8,
                    parameter [DEPTH*WIDTH-1:0] INIT=0)
    (input wire [$clog2(DEPTH)-1:0] addr, output wire [WIDTH-1:0] data);
    assign data = (addr < DEPTH) ? INIT[addr*WIDTH +: WIDTH] : {WIDTH{1'b0}};
endmodule
module rededa_sram #(parameter integer DEPTH=3, WIDTH=8)
    (input wire clk, we, input wire [$clog2(DEPTH)-1:0] addr,
     input wire [WIDTH-1:0] din, output wire [WIDTH-1:0] dout);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    assign dout = (addr < DEPTH) ? mem[addr] : {WIDTH{1'b0}};
    always @(posedge clk) if (we && addr < DEPTH) mem[addr] <= din;
endmodule
"""


def bench(program, overrides):
    params = ",".join(f".{key}({value})" for key, value in overrides.items())
    bind = f"#({params})" if params else ""
    return (
        MODELS
        + f"""
module tb;
    localparam integer W={program.width};
    reg clk, reset;
    wire [W-1:0] led;
    fib_cpu {bind} dut(.clk(clk),.reset(reset),.led(led));
    wire [5*W+3:0] q={{led,dut.acc,dut.pc,dut.dmem.mem[2],dut.dmem.mem[1],dut.dmem.mem[0]}};
    reg [5*W+3:0] old;
    reg [9:0] op;
    reg [W-1:0] rd;
    reg we;
    integer n,manual,i;
    initial begin
        if (!$value$plusargs("N=%d",n) || !$value$plusargs("MANUAL=%d",manual)) $fatal(1);
        clk=0; reset=0;
        // The save is delivered at Q=0. Only CLK and reset change after this point.
        #1; dut.pc=0; dut.acc=0; dut.led=0;
        for (i=0; i<3; i=i+1) dut.dmem.mem[i]=0;
        #1; if (q !== 0) $fatal(1,"power-on state");
        $display("CODE %0d %0d %h",dut.W,dut.LEN,dut.CODE);
        for (i=0; i<n; i=i+1) begin
            reset=manual && (i==0 || i==n-1);
            #1; old=q; op=dut.op; rd=dut.rd; we=dut.dmem.we;
            clk=1;
            #1; $display("EDGE %0d %b %h %h %b %b %b %b",i,reset,op,rd,we,old,q,led);
            clk=0;
            #1;
        end
    end
endmodule
"""
    )


def compare_icarus(log, program, frames):
    lines = log.splitlines()
    w = program.width
    check(len(lines) == len(frames) + 1, "incomplete Icarus trace")
    check(
        lines[0].split()
        == [
            "CODE",
            str(w),
            str(len(program.words)),
            format(program.code, f"0{(len(program.words) * 10 + 3) // 4}x"),
        ],
        "Icarus W, LEN or full firmware mismatch",
    )
    for line, e in zip(lines[1:], frames, strict=True):
        expected = [
            "EDGE",
            str(e.index),
            str(e.reset),
            f"{e.op:03x}",
            format(e.read, f"0{w // 4}x"),
            str(e.we),
            e.before.q(w)[::-1],
            e.after.q(w)[::-1],
            bits(e.after.led, w)[::-1],
        ]
        check(
            line.split() == expected, f"Icarus edge {e.index} differs from ISA: {line}"
        )


def _run(cmd, work):
    result = subprocess.run(
        cmd, cwd=work, capture_output=True, text=True, timeout=60, check=False
    )
    check(
        not result.returncode,
        f"{cmd[0]} failed: {(result.stderr + result.stdout)[-900:]}",
    )
    return result.stdout


def simulate(source, program, overrides, workloads):
    for tool in ("iverilog", "vvp"):
        check(shutil.which(tool), f"{tool} is required on PATH")
    source = Path(source).read_bytes()
    with tempfile.TemporaryDirectory(prefix="fib-isa-") as temp:
        work = Path(temp)
        (work / "dut.sv").write_bytes(source)
        (work / "tb.sv").write_text(bench(program, overrides), encoding="ascii")
        _run(
            ["iverilog", "-g2012", "-s", "tb", "-o", "tb.vvp", "tb.sv", "dut.sv"], work
        )
        for name, frames in workloads.items():
            # A fresh VVP instance prevents state leaking from RUN into manual testing.
            log = _run(
                [
                    "vvp",
                    "tb.vvp",
                    f"+N={len(frames)}",
                    f"+MANUAL={int(name == 'manual')}",
                ],
                work,
            )
            compare_icarus(log, program, frames)
    return hashlib.sha256(source).hexdigest()


def _read(path):
    def unique(items):
        obj = dict(items)
        check(len(obj) == len(items), f"duplicate key in {path.name}")
        return obj

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def _expect(row, where, **want):
    for name, v in want.items():
        actual = row.get(name)
        if type(actual) is type(v) and actual == v:
            continue
        if (
            name in {"q", "expected_q", "observed_q", "final_q"}
            and isinstance(actual, str)
            and len(actual) == len(v)
            and len(v) in (24, 44)
        ):
            names = Program((len(v) - 4) // 5).names
            mismatches = [
                key for key, a, b in zip(names, v, actual, strict=True) if a != b
            ]
            where += " (" + ", ".join(mismatches[:6]) + ")"
        raise ValueError(f"{where}, {name}: expected {v!r}, read {actual!r}")


def _rows(path, count):
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f, strict=True)
        keys = reader.fieldnames or []
        check(
            keys and len(keys) == len(set(keys)),
            f"{path.name} missing or duplicated columns",
        )
        n = 0
        for row in reader:
            check(
                n < count and None not in row and None not in row.values(),
                f"{path.name} malformed row {n}",
            )
            _expect(row, f"{path.name} row {n}", status="PASS")
            yield row
            n += 1
        check(n == count, f"{path.name} has {n} rows, expected {count}")


def _plan(out, source, program, auto, vectors):
    layout = _read(out / "layout.json")
    osc = _read(out / "osc.json")
    w = program.width
    packed = source.read_bytes() + b"\n" + (out / "memory-models.v").read_bytes()
    check(
        (out / "input.sv").read_bytes().replace(b"\r\n", b"\n")
        == packed.replace(b"\r\n", b"\n"),
        "project input.sv differs from tested fib_cpu source and bundled memory models",
    )
    _expect(layout, "layout", top="fib_cpu", clock="clk")
    check(list(layout["registers"]) == program.names, "unexpected Q bit order")
    check(
        list(layout["outputs"]) == [f"led[{i}]" for i in range(w)]
        and list(layout["inputs"]) == ["reset", "clk"],
        "unexpected switch or lamp order",
    )
    check(not any(layout.get("idle_state", {}).values()), "nonzero power-on state")
    lines = (out / "test.txt").read_text(encoding="utf-8-sig").splitlines()
    probes = [r["q"] for r in layout["registers"].values()]
    check(len({tuple(q) for q in probes}) == len(probes), "aliased state probes")
    for key, coords in [
        ("in", layout["inputs"].values()),
        ("out", layout["outputs"].values()),
        ("clock", [layout["inputs"]["clk"]]),
        ("state", probes),
    ]:
        check(
            [s for s in lines if s.startswith(key + " ")]
            == [key + " " + " ".join(map(str, p)) for p in coords],
            f"wrong {key} probe positions",
        )
    samples = [s.split()[1:] for s in lines if s.startswith("test ")]
    check(len(samples) == len(vectors), "wrong number of manual test.txt samples")
    for i, (row, (drive, y, q)) in enumerate(zip(samples, vectors, strict=True)):
        _expect(
            dict(zip(("inputs", "expected", "expected_q"), row, strict=True)),
            f"test.txt sample {i}",
            inputs=drive,
            expected=y,
            expected_q=q,
        )
    _expect(
        osc,
        "automatic stimulus",
        mode="aperture",
        inputs="00",
        clock=layout["inputs"]["clk"],
    )
    check(len(osc["expected"]) == len(auto), "wrong number of automatic edges")
    for e, row in zip(auto, osc["expected"], strict=True):
        _expect(
            row, f"osc.json edge {e.index}", q=e.after.q(w), out=bits(e.after.led, w)
        )
    return osc


def _manual_evidence(folder, run, vectors):
    count = len(vectors)
    _expect(
        _read(folder / (run + "_status.json")),
        run,
        status="PASS",
        phase="FINISHED",
        errors=0,
        total_vectors=count,
        q_bits=len(vectors[0][2]),
    )
    (initial,) = _rows(folder / (run + "_initial.csv"), 1)
    _expect(
        initial,
        run + " initial",
        inputs="00",
        clock="0",
        observed=vectors[0][1],
        observed_q=vectors[0][2],
        pending_ticks="0",
    )
    previous = int(initial["tick"])
    qrows = _rows(folder / (run + "_states.csv"), count)
    lamps = _rows(folder / (run + ".csv"), count)
    for i, ((drive, y, q), reg, led) in enumerate(
        zip(vectors, qrows, lamps, strict=True)
    ):
        tag = f"{run} sample {i}"
        _expect(
            reg,
            tag,
            vector=str(i),
            inputs=drive,
            clock=drive[-1],
            expected_q=q,
            observed_q=q,
            q_checked="true",
        )
        _expect(led, tag, tick=reg["tick"], inputs=drive, expected=y, observed=y)
        tick = int(reg["tick"])
        check(tick > previous, f"{tag} tick order")
        previous = tick


def _automatic_evidence(out, osc, program, frames):
    n = len(frames)
    split = osc["pauseAfter"]
    period = osc["period_gt"]
    delay = osc["sampleDelay"]
    pause = max(osc["pauseTicks"], (period + 1) // 2)
    check(
        2 <= split <= n - 2 and period > 0 and 0 < delay < period, "invalid clock plan"
    )
    _expect(
        _read(out / "osc-status.json"),
        "RUN summary",
        mode="aperture",
        osc=True,
        status="PASS",
        phase="FINISHED",
        errors=0,
        root_rises=n,
        qualified_edges=n,
        total_vectors=n,
        q_bits=len(program.names),
        paused_hold_gt=pause,
        min_period_gt=period,
        max_period_gt=period,
    )
    w = program.width
    previous = -1
    for e, row in zip(frames, _rows(out / "run-trace.csv", n), strict=True):
        i = e.index
        tag = f"RUN edge {i}"
        q = e.after.q(w)
        y = bits(e.after.led, w)
        rise = int(row["rise_gt"])
        fall = rise + period // 2
        sample = rise + delay
        first = i in (0, split)
        _expect(
            row,
            tag,
            edge=str(i),
            segment="run" if i < split else "resume",
            inputs="00",
            clock="0",
            root=str(int(sample < fall)),
            run=str(int(sample < fall or i + 1 not in (split, n))),
            fall_gt=str(fall),
            sample_gt=str(sample),
            high_gt=str(period // 2),
            period_gt="" if first else str(period),
            low_gt="" if first else str(period // 2),
            expected_q=q,
            observed_q=q,
            expected=y,
            observed=y,
        )
        check(
            rise > previous and (first or rise - previous == period),
            f"{tag} root period",
        )
        if i == split - 1:
            boundary = max(sample, fall)
        if i == split:
            resume = rise
        previous = rise
    frozen = frames[split - 1].after
    for j, row in enumerate(_rows(out / "clock-hold.csv", pause + 1)):
        if not j:
            start = int(row["tick"])
            check(
                boundary <= start < start + pause < resume,
                "RUN pause outside segment boundary",
            )
        _expect(
            row,
            f"pause {j}",
            tick=str(start + j),
            elapsed_gt=str(j),
            run="0",
            clock="0",
            root="0",
            observed_q=frozen.q(w),
            observed=bits(frozen.led, w),
        )
    return {
        "run_edges": n,
        "period_gt": period,
        "pause_gt": pause,
        "pause_samples": pause + 1,
    }


def _game(out, program, osc, auto, vectors):
    report = _read(out / "report.json")
    _expect(
        report,
        "report",
        top="fib_cpu",
        vectors=len(vectors),
        registers=len(program.names),
        clock_edges=(len(vectors) - 2) // 3,
    )
    game = report["game"]
    _expect(game, "manual summary", status="PASS", vectors_per_run=len(vectors))
    runs = game["runs"]
    available = {
        p.stem
        for p in out.glob("*.csv")
        if re.fullmatch(r"placed|reloaded|repeat_\d+", p.stem)
    }
    check(
        1 <= len(runs) <= 20
        and set(runs) == available
        and runs
        == [
            "reloaded" if i == len(runs) - 1 else "placed" if not i else f"repeat_{i}"
            for i in range(len(runs))
        ],
        "missing or unordered manual runs",
    )
    for run in runs:
        _manual_evidence(out, run, vectors)
    timed = _automatic_evidence(out, osc, program, auto)
    # RESET only clears PC, ACC and LED. A cold launch must retain the entire RAM.
    cold = game["cold_reload"]
    _, y, q = vectors[-1]
    _expect(
        cold,
        "retention",
        status="PASS",
        clock_edges=0,
        writes=0,
        final_q=q,
        set_bits=q.count("1"),
        identical_snapshots=True,
    )
    check(
        re.fullmatch(r"cold/[a-zA-Z0-9_-]+", cold["evidence"]),
        "invalid cold evidence directory",
    )
    stage = (out / cold["evidence"]).resolve()
    check(stage.is_relative_to(out.resolve()), "nonlocal cold evidence")
    program_data = _read(out / "cold-program.json")
    samples = program_data["samples"]
    check(
        samples
        and samples[0] == samples[-1] == ["00", y, q]
        and all(d in ("00", "10") and a == y and b == q for d, a, b in samples),
        "cold RAM, PC, ACC or LED changed",
    )
    _expect(program_data, "cold program", final_q=q)
    _expect(cold, "retention", vectors=len(samples))
    _manual_evidence(stage, "retained", samples)
    return {
        **timed,
        "manual_runs": runs,
        "samples_per_run": len(vectors),
        "cold_samples": len(samples),
    }


def configure(project, width, words):
    """Resolve only the three numerical CPU parameters. Do not run project HDL."""
    params = {}
    if project is not None:
        recipe = _read(project / "recipe.json")
        _expect(recipe, "recipe", top="fib_cpu", defines=[])
        params = recipe["parameters"]
        check(
            params.keys() <= {"W", "LEN", "CODE"}
            and all(type(v) is int for v in params.values()),
            "unexpected CPU parameter",
        )
        check(width is None or width == params.get("W", 8), "W differs from project")
        width = params.get("W", 8)
        if "LEN" in params or "CODE" in params:
            length = params.get("LEN", len(FIB))
            check(2 <= length <= 16, "invalid project LEN")
            code = params.get("CODE", Program().code)
            check(
                0 <= code and ("CODE" not in params or code < 1 << (10 * length)),
                "CODE exceeds declared firmware width",
            )
            packed = tuple((code >> (10 * i)) & 1023 for i in range(length))
            check(
                words is None or tuple(words) == packed,
                "provided firmware differs from project",
            )
            words = packed
    program = Program(
        8 if width is None else width, FIB if words is None else tuple(words)
    )
    if project is None:
        params = {"W": program.width}
        if words is not None:
            params.update(LEN=len(program.words), CODE=program.code)
    overrides = {k: str(v) for k, v in params.items()}
    if "CODE" in params:
        overrides["CODE"] = f"{len(program.words) * 10}'h{program.code:x}"
    return program, overrides


def summarize(frames, program):
    outs = [e for e in frames if e.op & 0x80 and not e.reset]
    if program.words == FIB:
        # A separate arithmetic check protects against mistakes in the listing
        # as well as mistakes in the instruction-by-instruction interpreter.
        a = b = 1
        for j, e in enumerate(outs):
            a, b = b, (a + b) % (1 << program.width)
            check(
                e.after.led == b and e.index == 10 + 9 * j + frames[0].reset,
                "Fibonacci arithmetic or OUT schedule",
            )
        expected = sum(
            1
            for i in range(10 + frames[0].reset, len(frames), 9)
            if not frames[i].reset
        )
        check(len(outs) == expected, "missing Fibonacci OUT")
    return {
        "edges": len(frames),
        "reset_edges": [e.index for e in frames if e.reset],
        "writes": sum(e.we and e.op & 3 != 3 for e in frames),
        "out_edges": [e.index for e in outs],
        "out": [e.after.led for e in outs],
        "final": asdict(frames[-1].after),
    }


def verify(
    project=None,
    *,
    width=None,
    words=None,
    run_edges=128,
    cycles=64,
    plan_only=False,
    source=SOURCE,
    trace=False,
):
    check(not plan_only or project is not None, "--plan-only requires --project")
    source = Path(source)
    out = Path(project) if project is not None else None
    program, params = configure(out, width, words)
    work = {
        "run": execute(program, run_edges),
        "manual": execute(program, cycles, manual=True),
    }
    sha = simulate(source, program, params, work)
    vectors = list(manual_vectors(work["manual"], program.width))
    result = {
        "status": "PASS",
        "top": "fib_cpu",
        "source_sha256": sha,
        "W": program.width,
        "LEN": len(program.words),
        "CODE": str(program.code),
        "words": [f"{op:03x}" for op in program.words],
        "checked_state_bits": len(program.names),
        "manual_samples": len(vectors),
        "evidence": "Icarus + ISA",
        "game_checked": False,
        **{name: summarize(rows, program) for name, rows in work.items()},
    }
    if out is not None:
        osc = _plan(out, source, program, work["run"], vectors)
        result["evidence"] += " + planned probes"
        if not plan_only:
            result["game"] = _game(out, program, osc, work["run"], vectors)
            result["evidence"] += " + measured Java traces"
            result["game_checked"] = True
    if trace:
        result["trace"] = {
            name: [asdict(e) for e in rows] for name, rows in work.items()
        }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--project", type=Path, help="require actual Java evidence for this project"
    )
    parser.add_argument(
        "--plan-only",
        action="store_true",
        help="only check planned probes and expected values",
    )
    parser.add_argument(
        "--source", type=Path, default=SOURCE, help="trusted local fib_cpu RTL"
    )
    parser.add_argument("--width", type=int, choices=(4, 8))
    parser.add_argument(
        "--program",
        help="10-bit words in hexadecimal, address 0 first (e.g. 035,080,200)",
    )
    parser.add_argument("--run-edges", type=int, default=128)
    parser.add_argument(
        "--cycles",
        type=int,
        default=64,
        help="manual rising edges, including the two RESET edges",
    )
    parser.add_argument(
        "--trace", action="store_true", help="include all pre- and post-edge states"
    )
    opt = parser.parse_args(argv)
    try:
        result = verify(
            opt.project,
            width=opt.width,
            words=parse_program(opt.program) if opt.program is not None else None,
            run_edges=opt.run_edges,
            cycles=opt.cycles,
            plan_only=opt.plan_only,
            source=opt.source,
            trace=opt.trace,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        csv.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(f"FAIL | {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
