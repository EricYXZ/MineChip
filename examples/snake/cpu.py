"""Derive a four-register, page-local VexRiscv with real Wishbone reads and writes."""

from __future__ import annotations

from pathlib import Path
import re

from examples.vexriscv import prepare
from examples.vexrom import socket, source
from rededa import rv32_assembler, rv32_profile

snake_profile = rv32_profile.load("rv32-load-store")

HERE = Path(__file__).resolve().parent
TOP = "vex_snake"
DEFINES = socket.DEFINES
ADDRESS_Q = socket.ADDRESS_Q
CPU = HERE / "VexRiscv_snake.v"
PROFILE = HERE / "profile.sv"
PROGRAM = HERE / "snake.S"


def core_bytes() -> bytes:
    # Derive from the byte-checked upstream, without altering either original.
    # Retain the reduced RF and page-local PC, reinstate DBus wait and
    # writeback from the full build, and restrict the decoder to legal words.
    raw = socket.core_bytes().decode("ascii")
    original = prepare.checked(prepare.VARIANT, prepare.VARIANT_SHA256).decode("ascii")
    controls = {
        "decode_SHIFT_CTRL": "2'b00",
        "decode_MEMORY_ENABLE": "(!decode_INSTRUCTION[4] && !decode_INSTRUCTION[6])",
        "decode_MEMORY_STORE": "(decode_MEMORY_ENABLE && decode_INSTRUCTION[5])",
        "decode_RS2_USE": "(decode_INSTRUCTION[5] && !decode_INSTRUCTION[6])",
        "execute_SRC1": "(execute_MEMORY_ENABLE ? 32'b0 : execute_RS1)",
        "execute_SRC2": "(execute_MEMORY_STORE ? "
        "{{20{execute_INSTRUCTION[31]}},execute_INSTRUCTION[31:25],execute_INSTRUCTION[11:7]}"
        " : ((execute_INSTRUCTION[5] && execute_INSTRUCTION[4]) ? execute_RS2 : "
        "{{20{execute_INSTRUCTION[31]}},execute_INSTRUCTION[31:20]}))",
        "dBus_cmd_payload_address": "{23'b0,execute_SRC_ADD[8:0]}",
    }
    for key in ("dBus_cmd_payload_wr", "when_DBusSimplePlugin_l490", "when_DBusSimplePlugin_l566"):
        (controls[key],) = re.findall(rf"^  assign {key} = ([^\n]*);$", original, flags=re.M)
    for key, expression in controls.items():
        (before,) = re.findall(rf"^  assign {key} = [^\n]*;$", raw, flags=re.M)
        raw = socket._replace(raw, before, f"  assign {key} = {expression};")
    raw = socket._replace(
        raw,
        "decode_REGFILE_WRITE_VALID = (!decode_INSTRUCTION[5]);",
        "decode_REGFILE_WRITE_VALID = (!decode_INSTRUCTION[5] || decode_INSTRUCTION[4]);",
    )
    return raw.encode("ascii")


def sources() -> list[Path]:
    prepare.sources()
    source._check(CPU, core_bytes())
    return [CPU, PROFILE]


def image():
    result = rv32_assembler.assemble(PROGRAM.read_text(encoding="utf-8-sig"))
    snake_profile.validate(result.words)
    return result
