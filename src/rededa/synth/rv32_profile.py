"""Validate RV32 images against an explicit instruction and memory contract."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
import json


@dataclass(frozen=True)
class Contract:
    label: str
    registers: int
    depth: int
    operations: tuple[str, ...]
    loads: tuple[int, ...]
    stores: tuple[int, ...]

    def __post_init__(self):
        if not (1 <= self.registers <= 32 and self.depth > 0):
            raise ValueError("invalid register or instruction memory capacity")
        if not set(self.operations) <= {"addi", "slli", "lw", "sw", "add", "jal"}:
            raise ValueError("unsupported firmware contract operation")
        if any(type(a) is not int or not 0 <= a < 4096 or a % 4 for a in (*self.loads, *self.stores)):
            raise ValueError("unaligned or invalid memory-mapped address")

    def kind(self, word: int, address: int) -> str | None:
        """Return the admitted operation at this word address, or reject it."""
        if type(word) is not int or not 0 <= word < 2**32:
            return None
        if type(address) is not int or not 0 <= address < self.depth:
            return None
        opcode, rd, funct3 = word & 127, (word >> 7) & 31, (word >> 12) & 7
        rs1, rs2 = (word >> 15) & 31, (word >> 20) & 31
        op = None
        if opcode == 0x13 and max(rd, rs1) < self.registers:
            if funct3 == 0:
                op = "addi"
            if funct3 == 1 and word >> 25 == 0:
                op = "slli"
        elif opcode == 0x33 and word >> 25 == funct3 == 0 and max(rd, rs1, rs2) < self.registers:
            op = "add"
        elif opcode == 0x03 and funct3 == 2 and rs1 == 0 and 1 <= rd < self.registers:
            if word >> 20 in self.loads:
                op = "lw"
        elif opcode == 0x23 and funct3 == 2 and rs1 == 0 and rs2 < self.registers:
            if ((word >> 25) << 5 | rd) in self.stores:
                op = "sw"
        elif opcode == 0x6F and rd == 0:
            delta = (
                (word >> 31) << 20
                | (word & 0xFF000)
                | ((word >> 20) & 1) << 11
                | ((word >> 21) & 1023) << 1
            )
            if delta & (1 << 20):
                delta -= 1 << 21
            if delta % 4 == 0 and 0 <= 4 * address + delta < 4 * self.depth:
                op = "jal"
        return op if op in self.operations else None

    def validate(self, words) -> tuple[int, ...]:
        """Reject illegal slots, including speculative fetch and padding slots."""
        image = tuple(words)
        if len(image) != self.depth:
            raise ValueError(f"{self.label} needs exactly {self.depth} instruction words")
        for address, word in enumerate(image):
            if self.kind(word, address) is None:
                value = f"0x{word:08x}" if type(word) is int else repr(word)
                raise ValueError(
                    f"unsupported {self.label} instruction at word {address}, "
                    f"PC 0x{4 * address:02x}: {value}"
                )
        return image


@cache
def load(profile: str) -> Contract:
    """Materialize a packaged data contract only on explicit firmware requests."""
    from minechip.paths import ROOT, examples

    entries = json.loads((examples(ROOT) / "firmware-contracts.json").read_bytes())
    if profile not in entries:
        raise ValueError("unknown firmware instruction contract")
    entry = entries[profile]
    return Contract(
        entry["label"], entry["registers"], entry["depth"], tuple(entry["operations"]),
        tuple(entry["loads"]), tuple(entry["stores"]),
    )


def kind(word: int, address: int) -> str | None:
    """Historical store-only firmware API."""
    return load("rv32-store").kind(word, address)


def validate(words) -> tuple[int, ...]:
    return load("rv32-store").validate(words)
