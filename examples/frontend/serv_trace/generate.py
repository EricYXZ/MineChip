"""Generate a deterministic cycle trace for the upstream, *unmodified* serv_top.

Only Icarus supplies expected output and Q values. A separate pass evaluates
the Slang-lowered DAG with the captured inputs to cross-check every edge.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
from examples.frontend.qualify import serv_inputs, write
from rededa.rtl import read_design

PARAMETERS = {"W": 1, "WITH_CSR": 0, "PRE_REGISTER": 1}
MASK = 0xFFFFFFFF


def addi(d, a, imm):
    if not -2048 <= imm <= 2047:
        raise ValueError("immediate outside I width")
    return (imm & 4095) << 20 | a << 15 | d << 7 | 0x13


def add(d, a, b):
    return b << 20 | a << 15 | d << 7 | 0x33


def store(source):
    # sw source,0x100(x0)
    return 0x10000000 | source << 20 | 2 << 12 | 0x23


def jump(delta):
    if delta & 1 or not -(1 << 20) <= delta < 1 << 20:
        raise ValueError("invalid PC-relative jump")
    return (
        ((delta >> 20) & 1) << 31
        | ((delta >> 1) & 1023) << 21
        | ((delta >> 11) & 1) << 20
        | ((delta >> 12) & 255) << 12
        | 0x6F
    )


def program(name):
    if name == "pulse":
        return [
            (addi(1, 0, 0xA5), "addi x1,x0,165"),
            (store(1), "sw x1,256(x0)"),
            (addi(1, 1, 17), "addi x1,x1,17"),
            (jump(-8), "jal x0,-8"),
        ]
    if name == "fib":
        return [
            (addi(1, 0, 5), "addi x1,x0,5"),
            (addi(2, 0, 8), "addi x2,x0,8"),
            (add(3, 1, 2), "add x3,x1,x2"),
            (store(3), "sw x3,256(x0)"),
            (addi(1, 2, 0), "addi x1,x2,0"),
            (addi(2, 3, 0), "addi x2,x3,0"),
            (jump(-16), "jal x0,-16"),
        ]
    raise ValueError(f"unknown test program {name}")


def reference(name, count):
    if name == "pulse":
        return [(0xA5 + i * 17) & MASK for i in range(count)]
    a, b = 5, 8
    words = []
    for i in range(count):
        a, b = b, (a + b) & MASK
        words.append(b)
    return words


def bundle(name, pins):
    return (
        f"wire [{len(pins) - 1}:0] {name} = {{" + ",".join(reversed(list(pins))) + "};"
    )


def generate_pins(g, out):
    if (len(g.inputs), len(g.outputs), len(g.state_bits), g.clock) != (
        104,
        197,
        149,
        "clk",
    ):
        raise ValueError(
            "this testbench expects serv_top with 104 input, 197 output, and 149 observable state bits"
        )
    lines = []
    for name, (direction, pins) in g.ports.items():
        kind = "reg" if direction == "In" else "wire"
        width = f"[{len(pins) - 1}:0] " if len(pins) > 1 else ""
        lines.append(f"{kind} {width}{name};")
    lines.append(
        'serv_top #(.W(1),.WITH_CSR(0),.PRE_REGISTER(1),.RESET_STRATEGY("MINI")) dut('
    )
    lines.append(",\n".join(f".{p}({p})" for p in g.ports) + ");")
    lines.extend(
        [
            bundle("all_inputs", g.inputs),
            bundle("all_outputs", g.outputs),
            bundle("all_q", ["dut." + q for q in g.state_bits]),
        ]
    )
    (out / "pins.svh").write_text("\n".join(lines) + "\n", encoding="utf8")
    (out / "initial_q.svh").write_text(
        "\n".join("dut." + q + " = 1'b0;" for q in g.state_bits) + "\n", encoding="utf8"
    )


def packed(bits):
    return int(bits[::-1], 2)


def switch_samples(records, metadata, input_order=None, output_order=None):
    """Yield (drive, expected) vectors, low/setup -> high -> low/hold.

    Each vector must be held until the implementation has settled. No bit in
    the data bus changes at the same instant as a clock edge. By default the
    clock is appended after the 104 ordered data switches.
    """
    clk = metadata["clock"]
    data = metadata["input_order"]
    probes = metadata["output_order"]
    pins = list(input_order) if input_order is not None else [*data, clk]
    lamps = list(output_order) if output_order is not None else probes
    if len(pins) != len(data) + 1 or set(pins) != set(data) | {clk}:
        raise ValueError("input pin order must bind all data inputs and the clock")
    if len(lamps) != len(probes) or set(lamps) != set(probes):
        raise ValueError("output pin order must bind all outputs")
    for row in records:
        bus = dict(zip(data, row["input_bits"], strict=True))
        for level, key in (
            ("0", "before_bits"),
            ("1", "expected_bits"),
            ("0", "expected_bits"),
        ):
            bus[clk] = level
            expected = dict(zip(probes, row[key], strict=True))
            yield "".join(bus[k] for k in pins), "".join(expected[k] for k in lamps)


def pack_ports(g, direction, word):
    offset = 0
    result = {}
    for name, (d, pins) in g.ports.items():
        if d == direction and name != g.clock:
            result[name] = packed(word[offset : offset + len(pins)])
            offset += len(pins)
    if offset != len(word):
        raise ValueError("incorrect vector length")
    return result


def simulate(g, data, q):
    values = {1: 1}
    for pins, bits in ((g.inputs, data), (g.state_bits, q)):
        values.update(zip(pins.values(), map(int, bits), strict=True))

    def bit(v):
        return values[abs(v)] ^ (v < 0)

    for i, (op, args) in g.nodes.items():
        if op == "XOR":
            values[i] = bit(args[0]) ^ bit(args[1])
        elif op == "OR":
            values[i] = int(any(bit(v) for v in args))

    def word(keys):
        return "".join(str(bit(v)) for v in keys.values())

    return word(g.outputs), word(g.next_bits)


def command(argv, out, log):
    result = subprocess.run(
        argv,
        cwd=out,
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
        timeout=120,
    )
    (out / log).write_text(result.stdout + result.stderr, encoding="utf8")
    if result.returncode:
        raise RuntimeError(
            f"command failed, see {out / log}: {(result.stdout + result.stderr)[-480:]}"
        )
    return result.stdout


def generate(repo, out, *, name="pulse", stores=3):
    """Build the Icarus bench, return edge records, and write JSON/CSV evidence."""
    repo, out = Path(repo).resolve(), Path(out).resolve()
    out.mkdir(exist_ok=True, parents=True)
    if not 1 <= stores <= 256:
        raise ValueError("stores must be between 1 and 256")
    paths = serv_inputs(repo, out)
    g = read_design(paths, "serv_top", parameters=PARAMETERS, frontend="slang")
    generate_pins(g, out)
    words = program(name)
    (out / "program.hex").write_text(
        "".join(f"{w:08x}\n" for w, _ in words), encoding="utf8"
    )
    (out / "bench.sv").write_bytes((HERE / "bench.sv").read_bytes())
    command(
        [
            "iverilog",
            "-g2012",
            "-s",
            "pinbench",
            "-o",
            "bench.vvp",
            "bench.sv",
            *map(str, paths),
        ],
        out,
        "compile.log",
    )
    stdout = command(
        [
            "vvp",
            "bench.vvp",
            f"+words={len(words)}",
            f"+stores={stores}",
            f"+limit={stores * 512 + 256}",
        ],
        out,
        "simulation.log",
    )
    vectors = []
    transactions = []
    fetches = []
    done = None
    for line in stdout.splitlines():
        if line.startswith("DONE "):
            done = line.split()
        if not line.startswith("PIN "):
            continue
        _, cycle, serial, vec, pre, post, old, q = line.split()
        cycle, serial = int(cycle), int(serial)
        vec, pre, post, old, q = [s[::-1] for s in (vec, pre, post, old, q)]
        if cycle != len(vectors) or old != (
            vectors[-1]["q_after"] if vectors else "0" * 149
        ):
            raise ValueError(f"Q trace discontinuity at cycle {cycle}")
        before, computed = simulate(g, vec, old)
        after, _ = simulate(g, vec, q)
        for key, left, right, mapping in (
            ("before", before, pre, g.outputs),
            ("Q", computed, q, g.state_bits),
            ("after", after, post, g.outputs),
        ):
            if left != right:
                names = [
                    p for p, a, b in zip(mapping, left, right, strict=True) if a != b
                ]
                raise ValueError(
                    f"Slang vs Icarus mismatch at {cycle} for {key}: {names}"
                )
        row = {
            "edge": cycle,
            "serial_bit": serial,
            "inputs": pack_ports(g, "In", vec),
            "before": pack_ports(g, "Out", pre),
            "expected": pack_ports(g, "Out", post),
            "input_bits": vec,
            "before_bits": pre,
            "expected_bits": post,
            "q_before": old,
            "q_after": q,
        }
        vectors.append(row)
        if row["inputs"]["i_ibus_ack"]:
            pc = row["before"]["o_ibus_adr"]
            if (
                not row["before"]["o_ibus_cyc"]
                or row["inputs"]["i_ibus_rdt"] != words[pc // 4][0]
            ):
                raise ValueError("invalid fetch response")
            fetches.append(
                {
                    "edge": cycle,
                    "pc": pc,
                    "word": f"0x{words[pc // 4][0]:08x}",
                    "instruction": words[pc // 4][1],
                }
            )
        if row["inputs"]["i_dbus_ack"]:
            before = row["before"]
            if (
                before["o_dbus_cyc"],
                before["o_dbus_we"],
                before["o_dbus_sel"],
                before["o_dbus_adr"],
            ) != (1, 1, 15, 256):
                raise ValueError("invalid LED write")
            transactions.append(
                {"edge": cycle, "address": 256, "word": before["o_dbus_dat"]}
            )
    if (
        done is None
        or int(done[1]) != len(vectors)
        or [r["word"] for r in transactions] != reference(name, stores)
    ):
        raise ValueError(f"program did not produce expected writes: {transactions}")
    manifest = json.loads((out / "serv-source.json").read_text())
    summary = {
        "program": name,
        "revision": manifest["revision"],
        "parameters": PARAMETERS,
        "scope": "Icarus serv_top + external testbench ROM, RF and LED sink. Front-end DAG replay. No Minecraft claim.",
        "initial_q": "149 observable bits set to zero before the first rising edge",
        "sync_reset_edges": [0, 1],
        "sample_mode": "before and after rising edge, data pins held constant",
        "clock": "clk",
        "input_order": list(g.inputs),
        "output_order": list(g.outputs),
        "q_order": list(g.state_bits),
        "rising_edges": len(vectors),
        "fetches": fetches,
        "writes": transactions,
        "final_rf": {f"x{i}": int(v, 16) for i, v in enumerate(done[3:], 1)},
        "frontend_crosscheck": "PASS",
    }
    write(out / "edges.json", vectors)
    with (out / "edges.csv").open("w", encoding="utf8", newline="") as f:
        columns = [
            "edge",
            "serial_bit",
            "input_bits",
            "before_bits",
            "expected_bits",
            "q_before",
            "q_after",
        ]
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(vectors)
    summary["edges_sha256"] = hashlib.sha256(
        (out / "edges.csv").read_bytes()
    ).hexdigest()
    write(out / "summary.json", summary)
    return vectors


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--repo", required=True, type=Path)
    args.add_argument(
        "--out", type=Path, default=ROOT / "build" / "frontend_tmp" / "trace"
    )
    args.add_argument("--program", choices=["pulse", "fib"], default="pulse")
    args.add_argument("--stores", type=int, default=3)
    opt = args.parse_args()
    rows = generate(opt.repo, opt.out, name=opt.program, stores=opt.stores)
    summary = json.loads((opt.out / "summary.json").read_text())
    print(
        f"{len(rows)} edges, {len(summary['fetches'])} instruction fetches, writes {summary['writes']}"
    )


if __name__ == "__main__":
    main()
