"""Prove assembly-level state transitions against independently elaborated RTL.

The reference expands the assembly at each possible PC. It never decodes the
hardware fields or invokes the mapper. All physical Q bits are independent
free variables at the input of this pre-layout check.
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from .assembler import DEFAULT, assemble
from .boards import BOARDS, board


def specification(program, *, top="micro8"):
    """Build every output and D function directly from the assembly."""
    spec = board(top)
    nodes = {1: ("TRUE", ())}

    def node(op, *args):
        index = len(nodes) + 1
        nodes[index] = (op, args)
        return index

    reset = node("IN")
    state = {name: node("STATE") for name in spec.state}
    future = state.copy()

    def const(v, n):
        return tuple(1 if v >> i & 1 else -1 for i in range(n))

    def read(name, n=8):
        return tuple(state[f"{name}[{i}]"] for i in range(n))

    def match(bus, value):
        return node(
            "AND", *(bit if value >> i & 1 else -bit for i, bit in enumerate(bus))
        )

    def mux(s, a, b):
        return tuple(node("MUX", x, y, s) for x, y in zip(a, b, strict=True))

    def put(name, data, enable):
        for i, bit in enumerate(data):
            key = f"{name}[{i}]"
            future[key] = node("MUX", future[key], bit, enable)

    def add(a, b):
        total = []
        carry = -1
        for x, y in zip(a, b, strict=True):
            total.append(node("XOR", x, y, carry))
            carry = node(
                "OR", node("AND", x, y), node("AND", x, carry), node("AND", y, carry)
            )
        return tuple(total)

    def load(address):
        data = [read(f"dmem.mem[{i}]") for i in range(8)]
        for bit in address[:3]:
            data = [mux(bit, data[i], data[i + 1]) for i in range(0, len(data), 2)]
        return data[0]

    def left(i):
        return read(f"{spec.banks[0]}.mem[{i}]")

    def right(i):
        return read(f"{spec.banks[-1]}.mem[{i}]")

    outputs = {f"led[{i}]": v for i, v in enumerate(read("led"))}
    put("led", const(0, 8), reset)
    pc = read("pc", 4)
    pc_terms = [[] for _ in pc]
    for pos, inst in enumerate(program):
        op, v = inst.op, inst.args
        execute = node("AND", match(pc, pos), -reset)
        target = const((pos + 1) % 16, 4)
        if op == "BNZ":
            target = mux(node("OR", *left(v[0])), target, const(v[1], 4))
        elif op == "OUT":
            put("led", left(v[0]), execute)
        elif op == "ST":
            for row in range(8):
                selected = match(left(v[0])[:3], row)
                put(f"dmem.mem[{row}]", right(v[1]), node("AND", execute, selected))
        elif op != "NOP":
            if op == "LDI":
                data = const(v[1], 8)
            elif op == "ADD":
                data = add(left(v[1]), right(v[2]))
            elif op == "LD":
                data = load(left(v[1]))
            else:
                raise ValueError(f"unknown opcode {op}")
            for bank in spec.banks:
                put(f"{bank}.mem[{v[0]}]", data, execute)
        for i, bit in enumerate(target):
            pc_terms[i].append(node("AND", execute, bit))
    for i, terms in enumerate(pc_terms):
        future[f"pc[{i}]"] = node("OR", *terms)
    return {
        "nodes": nodes,
        "inputs": {"reset": reset},
        "clock": "clk",
        "state": state,
        "outputs": outputs,
        "next": future,
    }


def prove(out, *, firmware=DEFAULT, source=None, top="micro8"):
    from rededa import formal

    program = assemble(Path(firmware).read_text(encoding="utf8"))
    spec = board(top)
    reference = specification(program, top=top)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "assembly.json").write_text(
        json.dumps(reference, separators=(",", ":")) + "\n", encoding="utf8"
    )
    (out / "program.asm").write_bytes(Path(firmware).read_bytes())
    return formal.prove(
        [spec.source if source is None else Path(source), *spec.models],
        top,
        reference,
        out,
        timeout_ms=60000,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", choices=BOARDS, default="micro8")
    parser.add_argument(
        "--save", type=Path, help="save a new reproducible proof archive"
    )
    opt = parser.parse_args(argv)
    with tempfile.TemporaryDirectory(prefix="micro8-check-") as tmp:
        root = Path(tmp)
        result = prove(root, top=opt.top)
        if result["status"] != "PROVED":
            raise ValueError(str(result))
        if opt.save:
            with ZipFile(opt.save, "x") as z:
                for path in sorted(root.rglob("*")):
                    if path.is_file() and path.name != "gold.log":
                        z.writestr(
                            ZipInfo(path.relative_to(root).as_posix()),
                            path.read_bytes(),
                            compress_type=ZIP_DEFLATED,
                            compresslevel=9,
                        )
        print(result["status"], result["checked_bits"], "output and next-state bits")


if __name__ == "__main__":
    main()
