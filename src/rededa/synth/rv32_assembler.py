"""Two-pass RV32I assembler for a 64-word, 32-bit physical instruction ROM."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

DEPTH = 64
LABEL = r"[A-Za-z_.$][A-Za-z0-9_.$]*"


def source_name(folder, *, default="program.S"):
    """Resolve the unique assembly sidecar in a firmware evidence directory.

    Existing archives retain their original basename. New images use one
    canonical name unless their source is explicitly retained on publication.
    """
    folder = Path(folder)
    if folder.is_symlink():
        raise ValueError("redirected firmware directory")
    sources = [
        p for p in folder.iterdir() if p.suffix.lower() in (".s", ".asm")
    ] if folder.is_dir() else []
    if len(sources) > 1:
        raise ValueError(f"conflicting assembly files in {folder.name}")
    if not sources:
        return default
    if sources[0].is_symlink() or not sources[0].is_file():
        raise ValueError("redirected or invalid firmware source")
    return sources[0].name


def _lines(text):
    inside = 0
    for line, raw in enumerate(text.splitlines(), 1):
        parts = []
        while raw:
            if inside:
                _, end, raw = raw.partition("*/")
                if not end:
                    break
                inside = 0
                parts.append(" ")
            else:
                mark = re.search(r"/\*|//|#|;", raw)
                if not mark:
                    parts.append(raw)
                    break
                parts.append(raw[: mark.start()])
                if mark.group() != "/*":
                    break
                inside = line
                raw = raw[mark.end() :]
        if clean := "".join(parts).strip():
            yield line, clean
    if inside:
        raise ValueError(f"line {inside}: unterminated block comment")


def _integer(text):
    if not re.fullmatch(r"[+-]?(?:0[xX][0-9a-fA-F]+|0[bB][01]+|[0-9]+)", text):
        raise ValueError(f"invalid immediate {text!r}")
    return int(text, 10 if text.lstrip("+-").isdigit() else 0)


def _reg(text):
    if not re.fullmatch(r"[xX](?:[0-9]|[12][0-9]|3[01])", text):
        raise ValueError(f"expected x0..x31, got {text!r}")
    return int(text[1:])


def _signed(value, width):
    if not -(1 << (width - 1)) <= value < (1 << (width - 1)):
        raise ValueError(f"{value} does not fit a signed {width}-bit immediate")
    return value & ((1 << width) - 1)


def _encode(code, pc, labels):
    parts = code.split(maxsplit=1)
    if len(parts) != 2:
        raise ValueError("expected an instruction and operands")
    op = parts[0].lower()
    args = [s.strip() for s in parts[1].split(",")]
    if op == ".word" and len(args) == 1:
        value = _integer(args[0])
        if not 0 <= value < 2**32:
            raise ValueError(".word expects an unsigned 32-bit value")
        return value
    if op in ("addi", "slli") and len(args) == 3:
        rd, rs = map(_reg, args[:2])
        value = _integer(args[2])
        if op == "slli" and not 0 <= value <= 31:
            raise ValueError("RV32 shift amount must be 0..31")
        return _signed(value, 12) << 20 | rs << 15 | (int(op == "slli") << 12) | rd << 7 | 0x13
    if op == "add" and len(args) == 3:
        rd, rs1, rs2 = map(_reg, args)
        return rs2 << 20 | rs1 << 15 | rd << 7 | 0x33
    if op in ("lw", "sw") and len(args) == 2:
        addr = re.fullmatch(r"([^()\s]+)\s*\(\s*([^()\s]+)\s*\)", args[1])
        if not addr:
            target = "rd" if op == "lw" else "rs2"
            raise ValueError(f"expected {op} {target}, offset(rs1)")
        imm = _signed(_integer(addr[1]), 12)
        if op == "lw":
            return imm << 20 | _reg(addr[2]) << 15 | 2 << 12 | _reg(args[0]) << 7 | 0x03
        return (
            imm >> 5 << 25
            | _reg(args[0]) << 20
            | _reg(addr[2]) << 15
            | 2 << 12
            | (imm & 31) << 7
            | 0x23
        )
    if op == "jal" and len(args) == 2:
        target = args[1]
        if re.fullmatch(LABEL, target):
            if target not in labels:
                raise ValueError(f"unknown label {target!r}")
            delta = labels[target] - pc
        else:
            delta = _integer(target)
        if delta % 4:
            raise ValueError("jump target must be word-aligned on this RV32I board")
        j = _signed(delta, 21)
        return (
            (j >> 20) << 31
            | ((j >> 1) & 1023) << 21
            | ((j >> 11) & 1) << 20
            | (j & 0xFF000)
            | _reg(args[0]) << 7
            | 0x6F
        )
    raise ValueError(f"unsupported instruction or wrong operand count: {code}")


@dataclass(frozen=True)
class Image:
    words: tuple[int, ...]
    lines: tuple[tuple[int, str], ...]

    def hex(self):
        return "".join(f"{word:08x}\n" for word in self.words)

    def binary(self):
        return b"".join(word.to_bytes(4, "little") for word in self.words)

    def listing(self):
        return "word  byte  machine   line  instruction\n" + "".join(
            f"{i:02d}    {4 * i:04x}  {word:08x}  {line:4d}  {code}\n"
            for i, (word, (line, code)) in enumerate(zip(self.words, self.lines, strict=True))
        )

    def verilog(self):
        if len(self.words) != DEPTH:
            raise ValueError("ROM needs exactly 64 words; specify .pad explicitly")
        rows = "".join(
            f"            6'd{i}: data = 32'h{word:08x};\n" for i, word in enumerate(self.words)
        )
        return (
            "// Assembled 64 x 32 instruction ROM. Word addresses, bits 31 down to 0.\n"
            "module program_rom(input wire [5:0] addr, output reg [31:0] data);\n"
            "    always @* begin\n"
            "        case (addr)\n"
            + rows
            + f"            default: data = 32'h{self.words[-1]:08x};\n"
            "        endcase\n    end\nendmodule\n"
        )


def assemble(text: str) -> Image:
    labels, lines = {}, []
    for line, code in _lines(text):
        while match := re.match(rf"({LABEL})\s*:\s*", code):
            name = match[1]
            if name in labels:
                raise ValueError(f"line {line}: duplicate label {name!r}")
            labels[name] = len(lines) * 4
            code = code[match.end() :]
        if not code:
            continue
        count = 1
        if pad := re.fullmatch(r"\.pad\s+(\d+)\s*,\s*(.+)", code):
            count = int(pad[1]) - len(lines)
            code = pad[2]
            if count < 1:
                raise ValueError(f"line {line}: .pad must add words")
        if len(lines) + count > DEPTH:
            raise ValueError(f"line {line}: program exceeds 64 words")
        lines.extend([(line, code)] * count)
    if not lines:
        raise ValueError("empty program")
    words = []
    for i, (line, code) in enumerate(lines):
        try:
            words.append(_encode(code, i * 4, labels))
        except ValueError as exc:
            raise ValueError(f"line {line}: {exc}") from exc
    return Image(tuple(words), tuple(lines))


def emit(image: Image, out: Path):
    products = {
        "program.sv": image.verilog().encode("ascii"),
        "program.hex": image.hex().encode("ascii"),
        "program.bin": image.binary(),
        "program.lst": image.listing().encode("utf8"),
    }
    out.mkdir(parents=True, exist_ok=True)
    for name, data in products.items():
        (out / name).write_bytes(data)
