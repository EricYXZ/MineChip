"""Run Micro8 under Icarus and release only traces matching the assembly model."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .assembler import DEFAULT, assemble, packed, render
from .boards import BOARDS, board
from .machine import OUTPUT_ORDER, bits, run


def check(ok, message):
    if not ok:
        raise ValueError(message)


def sha(payload):
    return hashlib.sha256(payload).hexdigest()


def table(rows):
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("ascii")


def document(value):
    return (json.dumps(value, indent=2) + "\n").encode("ascii")


def simulate(source, count=186, restart=-1, hold=1, models=None, *, top="micro8"):
    """Use a separate, real Verilog simulator to observe every rising edge."""
    check(
        1 <= count <= 4096
        and -1 <= restart < count
        and hold >= 1
        and (restart < 0 or restart + hold <= count),
        "bad edge count or reset range",
    )
    target = board(top)
    files = {
        f"{top}.sv": source,
        "bench.sv": target.bench.read_bytes(),
        "models.sv": target.model_bytes() if models is None else models,
    }
    with tempfile.TemporaryDirectory(prefix="micro8-") as tmp:
        for name, payload in files.items():
            (Path(tmp) / name).write_bytes(payload)
        subprocess.run(
            [
                "iverilog",
                "-g2012",
                "-s",
                "bench",
                "-o",
                "bench.vvp",
                "models.sv",
                f"{top}.sv",
                "bench.sv",
            ],
            cwd=tmp,
            check=True,
            timeout=60,
        )
        result = subprocess.run(
            ["vvp", "bench.vvp", f"+N={count}", f"+RESET={restart}", f"+HOLD={hold}"],
            cwd=tmp,
            check=True,
            timeout=60,
            capture_output=True,
            text=True,
        )
    return result.stdout


def _sample(top, drive, state, phase):
    return {
        "drive": drive,
        "expected": bits(state.led),
        "expected_q": state.q(top),
        "phase": phase,
    }


def replay(program, log, count=186, restart=-1, hold=1, *, top="micro8"):
    restart_edges = range(restart, restart + hold) if restart >= 0 else ()
    lines = log.splitlines()
    check(len(lines) == count, "incomplete simulator trace")
    samples = []
    edges = []
    for i, reset, prior, event in run(program, count, restart_edges):
        after = event.state
        inst = program[prior.pc]
        word = inst.word
        row = lines[i].split()
        check(len(row) == 14, f"invalid Icarus row {i}")
        values = [int(n, 10 if k == 0 else 16) for k, n in enumerate(row)]
        # Unused read ports can still toggle. Check their actual old words,
        # even for a branch, an immediate or an edge masked by reset.
        a = prior.regs[(word >> 5) & 7]
        b = prior.regs[(word >> 2) & 7]
        address = a & 7
        loaded = prior.ram[address]
        bus = (
            loaded
            if inst.op == "LD"
            else (a + b) & 255
            if inst.op == "ADD"
            else word & 255
        )
        expected = [
            i,
            int(reset),
            word,
            a,
            b,
            loaded,
            int(event.dest is not None),
            (word >> 8) & 7,
            bus,
            int(event.store is not None),
            int(inst.op == "BNZ" and a != 0),
            after.led,
            int(prior.q(top)[::-1], 2),
            int(after.q(top)[::-1], 2),
        ]
        for field, got, want in zip(
            (
                "index",
                "reset",
                "opcode",
                "a",
                "b",
                "load",
                "RF write",
                "destination",
                "writeback",
                "store",
                "branch condition",
                "LED",
                "Q before",
                "Q after",
            ),
            values,
            expected,
            strict=True,
        ):
            check(got == want, f"edge {i} {field} expected {want:x} got {got:x}")
        phase = "reset" if reset else inst.op.lower()
        samples.extend(
            [
                _sample(top, str(int(reset)) + "0", prior, phase + "_setup"),
                _sample(top, str(int(reset)) + "1", after, phase + "_edge"),
                _sample(top, str(int(reset)) + "0", after, phase + "_fall"),
            ]
        )
        edges.append(
            {
                "edge": i,
                "inputs": str(int(reset)),
                "pc": prior.pc,
                "word": f"{word:05x}",
                "instruction": str(inst),
                "a": a,
                "b": b,
                "addr": address,
                "ram_before": loaded,
                "rf_we": int(event.dest is not None),
                "rd": event.dest,
                "writeback": bus,
                "mem_we": int(event.store is not None),
                "load": int(event.load is not None),
                "taken": int(event.taken),
                "out_we": int(event.out),
                "next_pc": after.pc,
                "led": after.led,
                "expected": bits(after.led),
                "expected_q": after.q(top),
            }
        )
    if samples[-1]["drive"] != "00":
        samples.append(_sample(top, "00", after, "park"))
    readback = [_sample(top, d, after, "readback") for d in ("00", "10", "00")]
    return edges, samples, readback


def package(source, firmware, log, count, restart, hold, *, top="micro8"):
    target = board(top)
    program = assemble(firmware.decode("utf8"))
    edges, samples, readback = replay(program, log, count, restart, hold, top=top)
    expected = [{"q": e["expected_q"], "out": e["expected"]} for e in edges]
    events = [{"edge": e["edge"], "led": e["led"]} for e in edges if e["out_we"]]
    payload = {
        f"{top}.csv": table(samples),
        f"{top}.edges.csv": table(edges),
        f"{top}.readback.csv": table(readback),
        f"{top}.expected.json": document(expected),
    }
    evidence = {
        f"{top}.sv": source,
        "firmware.asm": firmware,
        "bench.sv": target.bench.read_bytes(),
        "models.sv": target.model_bytes(),
        "simulation.log": log.encode("ascii"),
    }
    summary = {
        "top": top,
        "input_order": ["reset", "clk"],
        "output_order": OUTPUT_ORDER,
        "state_order": target.state,
        "initial_q": "0" * len(target.state),
        "final_q": edges[-1]["expected_q"],
        "rom_hex": f"{packed(program):068x}",
        "rising_edges": count,
        "reset_at": restart,
        "reset_hold": hold,
        "vectors": len(samples),
        "register_writes": sum(e["rf_we"] for e in edges),
        "stores": sum(e["mem_we"] for e in edges),
        "loads": sum(e["load"] for e in edges),
        "taken": sum(e["taken"] for e in edges),
        "outputs": events,
        "status": "PASS",
        "scope": "Icarus vs assembly interpreter. All-zero initial Q. No game run.",
        "sha256": {k: sha(v) for k, v in {**payload, **evidence}.items()},
    }
    payload[f"{top}.json"] = document(summary)
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        for k, v in sorted({**evidence, **payload}.items()):
            z.writestr(ZipInfo(k), v, compress_type=ZIP_DEFLATED, compresslevel=9)
    payload[f"{top}.evidence.zip"] = stream.getvalue()
    return summary, payload


def generate(out, count=186, restart=-1, hold=1, firmware=DEFAULT, *, top="micro8"):
    firmware = Path(firmware)
    asm = firmware.read_bytes()
    original = firmware.resolve() == DEFAULT.resolve()
    source = (
        board(top).source.read_bytes()
        if original
        else render(assemble(asm.decode("utf8")), top=top).encode("ascii")
    )
    log = simulate(source, count, restart, hold, top=top)
    summary, payload = package(source, asm, log, count, restart, hold, top=top)
    if not original:
        payload[f"{top}.sv"] = source
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    for name in payload:
        check(
            not (out / name).exists(), f"use a fresh directory, {name} already exists"
        )
    for name, data in payload.items():
        with (out / name).open("xb") as f:
            f.write(data)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", choices=BOARDS, default="micro8")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--edges", type=int, default=186)
    parser.add_argument(
        "--reset-at",
        type=int,
        default=-1,
        help="zero-based first synchronous reset edge",
    )
    parser.add_argument("--hold", type=int, default=1)
    parser.add_argument("--firmware", type=Path, default=DEFAULT)
    args = parser.parse_args(argv)
    report = generate(
        args.out, args.edges, args.reset_at, args.hold, args.firmware, top=args.top
    )
    print(
        report["status"],
        report["rising_edges"],
        "edges",
        report["stores"],
        "stores",
        report["loads"],
        "loads",
    )
    print("OUT", " ".join(f"{e['led']:02x}" for e in report["outputs"][:32]))


if __name__ == "__main__":
    main()
