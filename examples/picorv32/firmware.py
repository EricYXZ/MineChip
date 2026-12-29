"""Build the ROM and turn an arbitrary 1..8 word RAM image into front-panel inputs."""

from __future__ import annotations

import argparse
from pathlib import Path

from rededa.rv32_assembler import assemble

from .prepare import HERE, check

TOP = "pico_board"
ROM = HERE / "program.sv"
BOARD = HERE / "pico_board.sv"
SWITCHES = ("reset", "prog", "boot_ram", "stall", *(f"nibble[{i}]" for i in range(4)))


def boot():
    return assemble((HERE / "boot.S").read_text(encoding="utf8"))


def sources():
    if ROM.read_bytes() != boot().verilog().encode("ascii"):
        raise ValueError("program.sv differs from boot.S, regenerate with --write-rom")
    return [check(), ROM, BOARD]


def load(path: Path) -> tuple[int, ...]:
    if path.suffix.lower() in (".s", ".asm"):
        words = assemble(path.read_text(encoding="utf-8-sig")).words
    elif path.suffix.lower() == ".bin":
        blob = path.read_bytes()
        if len(blob) % 4:
            raise ValueError("expected complete little-endian words")
        words = tuple(int.from_bytes(blob[i : i + 4], "little") for i in range(0, len(blob), 4))
    elif path.suffix.lower() in (".hex", ".mem"):
        rows = path.read_text(encoding="utf-8-sig").split()
        if any(
            len(row) != 8 or any(c not in "0123456789abcdefABCDEF" for c in row) for row in rows
        ):
            raise ValueError("expected eight hexadecimal digits per word")
        words = tuple(int(row, 16) for row in rows)
    else:
        raise ValueError("expected .S, .asm, .bin, .hex or .mem")
    if not 1 <= len(words) <= 8:
        raise ValueError("program RAM holds 1..8 words")
    return words


def programming(words):
    if not 1 <= len(words) <= 8 or any(type(w) is not int or not 0 <= w < 2**32 for w in words):
        raise ValueError("expected 1..8 unsigned 32-bit words")
    # RESET + BOOT_RAM rewinds the address. Keep them set during programming.
    pins = [0x05]
    for w in words:
        pins.extend(7 | (((w >> (4 * i)) & 15) << 4) for i in range(8))
    return [*pins, 0x05]


def bits(value, width=8):
    return f"{value:0{width}b}"[::-1]


def write_trace(path, pins):
    path.write_text("inputs\n" + "".join(bits(v) + "\n" for v in pins), encoding="ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", type=Path, nargs="?", default=HERE / "ram.S")
    parser.add_argument("--out", type=Path, help="new directory for switch table and trace")
    parser.add_argument("--edges", type=int, default=32, help="run clocks after programming")
    parser.add_argument("--write-rom", action="store_true", help="regenerate ROM from boot.S")
    args = parser.parse_args()
    if args.write_rom:
        ROM.write_bytes(boot().verilog().encode("ascii"))
    sources()
    if not 1 <= args.edges <= 4096:
        parser.error("run clocks must be in 1..4096")
    words = load(args.image)
    pins = programming(words)
    print("RESET=1 BOOT_RAM=1 STALL=0. Rewind once with PROG=0, then set PROG=1.")
    for i, word in enumerate(words):
        print(f"{4 * i:02x}  {word:08x}   D3..D0 per pulse  {' '.join(f'{word:08X}'[::-1])}")
    print("Rewind once with PROG=0. Release RESET, then enable RUN.")
    if args.out:
        args.out.mkdir(parents=True, exist_ok=False)
        write_trace(args.out / "trace.csv", pins + [4] * args.edges)
        (args.out / "ram.hex").write_text("".join(f"{w:08x}\n" for w in words), encoding="ascii")
        (args.out / "boot.lst").write_text(boot().listing(), encoding="utf8")


if __name__ == "__main__":
    main()
