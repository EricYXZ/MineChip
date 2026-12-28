"""Deterministically derive and byte-check the two ROM board interfaces."""

from __future__ import annotations

from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.vexriscv import prepare
from examples.vexrom.assembler import SOURCE, assemble

TOP = "vex_rom8"
DEFINES = prepare.DEFINES
ROM = HERE / "program.sv"
HEX = HERE / "program.hex"
BOARD = HERE / "board.sv"
OPEN = HERE / "open.sv"
ADDRESS_Q = tuple(f"cpu.iBus_cmd_rData_pc[{i}]" for i in range(2, 8))

_PATCHES = """    // Four independent patch nibbles. No valid bit is set at power-on.
    // A synchronous reset alone does not erase the player's program.
    reg [3:0] a0, a1, b0, b1;
    reg [3:0] patch_valid;
    always @(posedge clk) begin
        if (reset && prog) begin
            case (slot)
                2'd0: begin a0 <= nibble; patch_valid[0] <= 1'b1; end
                2'd1: begin a1 <= nibble; patch_valid[1] <= 1'b1; end
                2'd2: begin b0 <= nibble; patch_valid[2] <= 1'b1; end
                2'd3: begin b1 <= nibble; patch_valid[3] <= 1'b1; end
            endcase
        end
    end

"""

_IMEM = """    wire [31:0] rom_data;
    program_rom imem(.addr(pc_word[5:0]), .data(rom_data));
"""

_READ = """    // Address the two ADDI immediates by word index. Opcode, register
    // fields, other immediate bits and all non-patch words come from ROM.
    wire is_a = pc_word[5:0] == 6'd0;
    wire is_b = pc_word[5:0] == 6'd16;
    wire patch_lo = (is_a && patch_valid[0]) || (is_b && patch_valid[2]);
    wire patch_hi = (is_a && patch_valid[1]) || (is_b && patch_valid[3]);
    wire [3:0] lo = patch_lo ? (is_a ? a0 : b0) : rom_data[23:20];
    wire [3:0] hi = patch_hi ? (is_a ? a1 : b1) : rom_data[27:24];
    wire mirror = prog && !reset && ((is_a && slot[0]) || (is_b && slot[1]));
    wire [3:0] top_row = mirror ? {lo[0],lo[1],lo[2],lo[3]} : lo;
    wire [31:0] instruction = {rom_data[31:28],hi,top_row,rom_data[19:0]};

"""


def board_bytes(open_bus=False):
    original = prepare.checked(prepare.BOARD, prepare.BOARD_SHA256).decode("ascii")
    head, tail = original.split("    // Programmable instruction fields", 1)
    bus = tail[
        tail.index("    wire [31:0] pc, db_addr, db_data;") : tail.index("    // 35 instructions.")
    ]
    display = tail[tail.index("    // Real, aligned word stores") :]
    head = head.replace("module vex_well8 (", f"module {TOP} (")
    if open_bus:
        head = head.replace(
            "    input wire clk,\n", "    input wire clk,\n    input wire [31:0] rom_data,\n"
        )
    return (head + _PATCHES + bus + ("" if open_bus else _IMEM) + _READ + display).encode("ascii")


def _check(path, expected):
    if path.read_bytes() != expected:
        raise ValueError(f"{path.name} differs from deterministic source generation")


def words() -> tuple[int, ...]:
    image = assemble(SOURCE.read_text(encoding="utf-8-sig"))
    _check(HEX, image.hex().encode("ascii"))
    _check(ROM, image.verilog().encode("ascii"))
    return image.words


def sources() -> list[Path]:
    cpu = prepare.sources()[0]
    words()
    _check(BOARD, board_bytes())
    return [cpu, ROM, BOARD]


def open_sources() -> list[Path]:
    cpu = prepare.sources()[0]
    _check(OPEN, board_bytes(True))
    return [cpu, OPEN]


if __name__ == "__main__":
    print(TOP, len(words()), "words", *[path.name for path in sources() + open_sources()])
