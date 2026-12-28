"""Firmware acceptance rules for the four-register Vex flash board."""

from __future__ import annotations


def kind(word: int, address: int) -> str | None:
    """Return the hardware class of one 32-bit instruction at a word address."""
    if type(word) is not int or not 0 <= word < 2**32:
        return None
    if type(address) is not int or not 0 <= address < 64:
        return None
    opcode = word & 127
    rd, funct3 = (word >> 7) & 31, (word >> 12) & 7
    rs1, rs2 = (word >> 15) & 31, (word >> 20) & 31
    if opcode == 0x13 and rd < 4 and rs1 < 4:
        if funct3 == 0:
            return "addi"
        if funct3 == 1 and word >> 25 == 0:
            return "slli"
    if opcode == 0x23 and funct3 == 2 and rs1 == 0 and rs2 < 4:
        offset = (word >> 25) << 5 | rd
        if offset in (0x100, 0x104, 0x108, 0x10C, 0x110):
            return "sw"
    if opcode == 0x6F and rd == 0:
        delta = (
            (word >> 31) << 20
            | (word & 0xFF000)
            | ((word >> 20) & 1) << 11
            | ((word >> 21) & 1023) << 1
        )
        if delta & (1 << 20):
            delta -= 1 << 21
        if delta % 4 == 0 and 0 <= 4 * address + delta < 256:
            return "jal"
    return None


def validate(words) -> tuple[int, ...]:
    """Reject any illegal slot, including speculative fetch and padding slots."""
    image = tuple(words)
    if len(image) != 64:
        raise ValueError("Vex flash needs exactly 64 instruction words")
    for address, word in enumerate(image):
        if kind(word, address) is None:
            value = f"0x{word:08x}" if type(word) is int else repr(word)
            raise ValueError(
                f"unsupported Vex flash instruction at word {address}, PC 0x{4 * address:02x}: {value}. "
                "Use ADDI/SLLI x0..x3, SW x0..x3 to 0x100..0x110(x0) in 4-byte steps, "
                "or a word-aligned in-page JAL x0."
            )
    return image
