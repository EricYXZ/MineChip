"""32-bit instruction contract for the snake board's six-bit word address bus."""

from __future__ import annotations

from .. import rv32_profile

LOADS = (0x100, 0x104)
STORES = (0x108, 0x10C)


def kind(word: int, address: int) -> str | None:
    if type(word) is not int or not 0 <= word < 2**32:
        return None
    if type(address) is not int or not 0 <= address < 64:
        return None
    op = word & 127
    rd, rs1, rs2 = word >> 7 & 31, word >> 15 & 31, word >> 20 & 31
    funct3 = word >> 12 & 7
    if op in (0x13, 0x6F):
        name = rv32_profile.kind(word, address)
        return name if name in ("addi", "jal") else None
    if op == 0x33 and word >> 25 == funct3 == 0 and max(rd, rs1, rs2) < 4:
        return "add"
    if op == 0x03 and funct3 == 2 and rs1 == 0 and 1 <= rd < 4 and word >> 20 in LOADS:
        return "lw"
    if op == 0x23 and funct3 == 2 and rs1 == 0 and rs2 < 4:
        if ((word >> 25) << 5 | rd) in STORES:
            return "sw"
    return None


def validate(words) -> tuple[int, ...]:
    image = tuple(words)
    if len(image) != 64:
        raise ValueError("Vex snake needs exactly 64 instruction words")
    for i, word in enumerate(image):
        if kind(word, i) is None:
            raw = f"0x{word:08x}" if type(word) is int else repr(word)
            raise ValueError(
                f"unsupported Vex snake instruction at word {i}, PC 0x{4 * i:02x}: {raw}"
            )
    return image
