"""Assemble the VexRiscv well program into RV32I machine words and a listing."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

SOURCE = Path(__file__).with_name("well.S")
sys.path.insert(0, str(SOURCE.parents[2] / "src"))

from rededa.rv32_assembler import DEPTH, Image, assemble as _assemble, emit

__all__ = ["SOURCE", "DEPTH", "Image", "assemble", "emit"]


def assemble(text: str) -> Image:
    """Retain the original four-opcode interface of the well-board example."""
    image = _assemble(text)
    for line, code in image.lines:
        if code.split()[0].lower() not in {"addi", "slli", "sw", "jal"}:
            raise ValueError(f"line {line}: unsupported well instruction: {code}")
    return image


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", nargs="?", type=Path, default=SOURCE)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    result = assemble(args.source.read_text(encoding="utf-8-sig"))
    emit(result, args.out)
    print(len(result.words), "words |", len(result.binary()), "bytes |", args.out)
