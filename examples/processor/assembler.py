"""Small two-pass assembler for Micro8. No external toolchain is needed."""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

from .boards import BOARDS, HERE, board

SOURCE = HERE / "micro8.sv"
DEFAULT = HERE / "scanner.asm"
OPS = {
    "NOP": "",
    "LDI": "ri",
    "ADD": "rrr",
    "LD": "rm",
    "ST": "mr",
    "OUT": "r",
    "BNZ": "rp",
}
LABEL = r"[A-Za-z_][A-Za-z_0-9]*"


@dataclass(frozen=True)
class Instruction:
    op: str
    args: tuple[int, ...] = ()

    @property
    def word(self):
        x = self.args
        if self.op == "LDI":
            return 0x10000 | (x[0] << 8) | x[1]
        if self.op == "ADD":
            return 0x08000 | (x[0] << 8) | (x[1] << 5) | (x[2] << 2)
        if self.op == "LD":
            return 0x04000 | (x[0] << 8) | (x[1] << 5)
        if self.op == "ST":
            return 0x02000 | (x[0] << 5) | (x[1] << 2)
        if self.op == "OUT":
            return 0x01000 | (x[0] << 5)
        if self.op == "BNZ":
            return 0x00800 | (x[0] << 5) | x[1]
        if self.op == "NOP":
            return 0
        raise ValueError("invalid instruction")

    def __str__(self):
        args = []
        for kind, value in zip(OPS[self.op], self.args, strict=True):
            if kind == "r":
                args.append(f"r{value}")
            elif kind == "m":
                args.append(f"[r{value}]")
            else:
                args.append(f"0x{value:02x}")
        return self.op + (" " + ", ".join(args) if args else "")


def _operand(token, kind, labels):
    if kind in ("r", "m"):
        pattern = r"r([0-7])" if kind == "r" else r"\[\s*r([0-7])\s*\]"
        match = re.fullmatch(pattern, token, re.IGNORECASE)
        if not match:
            raise ValueError(f"bad register operand {token!r}")
        return int(match[1])
    if kind == "p" and token in labels:
        return labels[token]
    try:
        value = int(token, 0)
    except ValueError as exc:
        raise ValueError(f"bad literal or unknown label {token!r}") from exc
    if kind == "p":
        if not 0 <= value < 16:
            raise ValueError("jump target must fit four bits")
        return value
    if not -128 <= value <= 255:
        raise ValueError("immediate must be -128 through 255")
    return value & 255


def assemble(text: str) -> tuple[Instruction, ...]:
    labels = {}
    lines = []
    for no, line in enumerate(text.splitlines(), 1):
        source = line.partition("#")[0].strip()
        if ":" in source:
            label, source = map(str.strip, source.split(":", 1))
            if not re.fullmatch(LABEL, label) or label in labels or len(lines) >= 16:
                raise ValueError(f"line {no} invalid or duplicate label {label!r}")
            labels[label] = len(lines)
        if source:
            if len(lines) >= 16:
                raise ValueError(f"line {no} exceeds 16 instructions")
            lines.append((no, source))
    if not lines:
        raise ValueError("empty firmware")
    result = []
    for no, line in lines:
        parts = line.split(None, 1)
        op = parts[0].upper()
        args = (
            [token.strip() for token in parts[1].split(",")] if len(parts) > 1 else []
        )
        if op not in OPS:
            raise ValueError(f"line {no} unknown opcode {op!r}")
        if len(OPS[op]) != len(args):
            raise ValueError(f"line {no} wrong operand count")
        try:
            values = tuple(
                _operand(x, k, labels) for x, k in zip(args, OPS[op], strict=True)
            )
        except ValueError as exc:
            raise ValueError(f"line {no} {exc}") from exc
        result.append(Instruction(op, values))
    return tuple(result + [Instruction("NOP")] * (16 - len(result)))


def words(program):
    return tuple(inst.word for inst in program)


def packed(program):
    return sum(inst.word << (i * 17) for i, inst in enumerate(program))


def render(program, *, top="micro8"):
    """Replace the default ROM literal in a fresh copy of the single-file top."""
    image = list(reversed(words(program)))
    rows = [
        ", ".join(f"17'h{x:05x}" for x in image[n : n + 4]) for n in range(0, 16, 4)
    ]
    literal = "{\n        " + ",\n        ".join(rows) + "\n    }"
    source = board(top).source.read_text(encoding="utf8")
    replacement, n = re.subn(
        r"(parameter\s+\[271:0\]\s+CODE\s*=\s*)\{[^}]*\}",
        lambda m: m[1] + literal,
        source,
    )
    if n != 1:
        raise ValueError("cannot locate CODE initializer")
    return replacement


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--top", choices=BOARDS, default="micro8")
    parser.add_argument("source", type=Path, nargs="?", default=DEFAULT)
    parser.add_argument(
        "--rtl",
        type=Path,
        help="emit a new standalone top, leaving the original untouched",
    )
    args = parser.parse_args(argv)
    program = assemble(args.source.read_text(encoding="utf8"))
    for i, inst in enumerate(program):
        print(f"{i:x}  {inst.word:05x}  {inst}")
    print(f"CODE = 272'h{packed(program):068x}")
    if args.rtl:
        args.rtl.parent.mkdir(exist_ok=True, parents=True)
        with args.rtl.open("x", encoding="utf8", newline="\n") as f:
            f.write(render(program, top=args.top))


if __name__ == "__main__":
    main()
