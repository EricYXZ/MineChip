"""Source manifest for the VexRiscv board with a replaceable instruction image."""

from __future__ import annotations

from pathlib import Path
import re

from examples.vexriscv import prepare
from examples.vexrom import source
from rededa.rv32_profile import validate

HERE = Path(__file__).resolve().parent
TOP = "vex_flash8"
DEFINES = source.DEFINES
ADDRESS_Q = source.ADDRESS_Q
CPU = HERE / "VexRiscv_flash.v"
OPEN = HERE / "flash_open.sv"
__all__ = ["TOP", "DEFINES", "ADDRESS_Q", "open_sources", "validate"]


def _replace(text, before, after):
    if text.count(before) != 1:
        raise ValueError(f"wrong VexRiscv patch target {before}")
    return text.replace(before, after)


def core_bytes():
    raw = prepare.checked(prepare.VARIANT, prepare.VARIANT_SHA256).decode("ascii")
    raw = _replace(raw, "RegFilePlugin_regFile [0:31]", "RegFilePlugin_regFile [0:3]")
    for index in (
        "decode_RegFilePlugin_regFileReadAddress1",
        "decode_RegFilePlugin_regFileReadAddress2",
        "lastStageRegFileWrite_payload_address",
    ):
        raw = _replace(
            raw, f"RegFilePlugin_regFile[{index}]", f"RegFilePlugin_regFile[{index}[1:0]]"
        )
    for lhs, rhs in (
        ("IBusSimplePlugin_fetchPc_pcReg", "IBusSimplePlugin_fetchPc_pc"),
        ("iBus_cmd_rData_pc", "iBus_cmd_payload_pc"),
    ):
        raw = _replace(raw, f"{lhs} <= {rhs};", f"{lhs} <= {{24'b0,{rhs}[7:0]}};")
    # The fetch guard admits only immediate ALU, SLLI, aligned word stores
    # and in-page JAL x0. Remove disabled plugin paths at their interfaces.
    # The upstream pipeline, data hazards, shift stall counter, branch adder,
    # registered Wishbone requests and register-file writeback remain.
    controls = {
        "decode_IS_CSR": "1'b0",
        "decode_LEGAL_INSTRUCTION": "1'b1",
        "decode_ENV_CTRL": "EnvCtrlEnum_NONE",
        "decode_BRANCH_CTRL": "{decode_INSTRUCTION[6],1'b0}",
        "decode_SHIFT_CTRL": "{1'b0,((!decode_INSTRUCTION[5]) && decode_INSTRUCTION[12])}",
        "decode_MEMORY_ENABLE": "(decode_INSTRUCTION[5] && !decode_INSTRUCTION[6])",
        "decode_MEMORY_STORE": "decode_MEMORY_ENABLE",
        "decode_RS1_USE": "(!decode_INSTRUCTION[6])",
        "decode_RS2_USE": "decode_MEMORY_ENABLE",
        "execute_SRC_USE_SUB_LESS": "1'b0",
        "execute_SRC2_FORCE_ZERO": "1'b0",
        "execute_SRC1": "execute_RS1",
        "execute_SRC2": "(execute_MEMORY_ENABLE ? "
        "{{20{execute_INSTRUCTION[31]}},execute_INSTRUCTION[31:25],execute_INSTRUCTION[11:7]}"
        " : {{20{execute_INSTRUCTION[31]}},execute_INSTRUCTION[31:20]})",
        "execute_REGFILE_WRITE_DATA": "execute_SRC_ADD_SUB",
        "execute_BRANCH_DO": "(execute_BRANCH_CTRL == BranchCtrlEnum_JAL)",
        "execute_BranchPlugin_branch_src1": "execute_PC",
        "execute_BranchPlugin_branch_src2": "{{12{execute_INSTRUCTION[31]}},"
        "execute_INSTRUCTION[19:12],execute_INSTRUCTION[20],execute_INSTRUCTION[30:21],1'b0}",
        "IBusSimplePlugin_jump_pcLoad_valid": "BranchPlugin_jumpInterface_valid",
        "IBusSimplePlugin_jump_pcLoad_payload": "BranchPlugin_jumpInterface_payload",
        "dBus_cmd_payload_wr": "1'b1",
        "dBus_cmd_payload_size": "2'b10",
        "dBus_cmd_payload_data": "execute_RS2",
        # The only legal effective addresses are x0 + 0x100..0x110.
        # Preserve the actual ADD output, pruning unreachable high address bits.
        "dBus_cmd_payload_address": "{20'b0,execute_SRC_ADD[11:0]}",
        "execute_ALIGNEMENT_FAULT": "1'b0",
    }
    for key in (
        "_zz_when",
        "CsrPlugin_pipelineLiberator_active",
        "when_CsrPlugin_l1272",
        "when_CsrPlugin_l1390",
        "when_CsrPlugin_l1456",
        "when_CsrPlugin_l1527",
        "when_CsrPlugin_l1587",
        "when_CsrPlugin_l1591",
        "when_DBusSimplePlugin_l490",
        "when_DBusSimplePlugin_l566",
    ):
        controls[key] = "1'b0"
    for key, expr in controls.items():
        raw, n = re.subn(
            rf"^  assign {key} = [^\n]*;$", f"  assign {key} = {expr};", raw, flags=re.M
        )
        if n != 1:
            raise ValueError(f"expected one VexRiscv control {key}, got {n}")
    raw = _replace(
        raw,
        "decode_REGFILE_WRITE_VALID = _zz_decode_IS_CSR[9];",
        "decode_REGFILE_WRITE_VALID = (!decode_INSTRUCTION[5]);",
    )
    raw = _replace(
        raw,
        "_zz_execute_to_memory_REGFILE_WRITE_DATA_1 = _zz__zz_execute_to_memory_REGFILE_WRITE_DATA_1;",
        "_zz_execute_to_memory_REGFILE_WRITE_DATA_1 = (execute_LightShifterPlugin_shiftInput <<< 1);",
    )
    for cond in ("CsrPlugin_selfException_valid",):
        raw = raw.replace(f"if({cond}) begin", "if(1'b0) begin")
    return raw.encode("ascii")


_FILTER = """    // Every ROM contact is a free signal. Recognize only the supported
    // RV32I instruction classes. Build canonical words from approved fields.
    wire is_imm = rom_data[6:0] == 7'h13 && rom_data[11:9] == 3'b0 &&
                  rom_data[19:17] == 3'b0;
    wire add_ok = is_imm && rom_data[14:12] == 3'b000;
    wire shift_ok = is_imm && rom_data[14:12] == 3'b001 && rom_data[31:25] == 7'b0;
    wire sw_ok = rom_data[6:0] == 7'h23 && rom_data[31:22] == 10'b0001000000 &&
                 rom_data[19:12] == 8'h02 && rom_data[8:7] == 2'b00 &&
                 (!rom_data[11] || rom_data[10:9] == 2'b00);
    // For a signed 7-bit displacement in words, the carry is the sign
    // exactly when the target stays in this 64-word page.
    wire [6:0] jump_sum = {1'b0,pc_word[5:0]} + {1'b0,rom_data[27:22]};
    wire jump_ok = rom_data[11:0] == 12'h06f && !rom_data[21] &&
                   rom_data[31:28] == {4{rom_data[31]}} &&
                   rom_data[20:12] == {9{rom_data[31]}} &&
                   jump_sum[6] == rom_data[31];
    wire [4:0] small_rd = {3'b0,rom_data[8:7]};
    wire [4:0] small_rs1 = {3'b0,rom_data[16:15]};
    reg [31:0] instruction;
    always @* begin
        instruction = 32'h00000013;  // invalid => addi x0,x0,0
        if (add_ok)
            instruction = {rom_data[31:28],hi,top_row,small_rs1,3'b000,small_rd,7'h13};
        else if (shift_ok)
            instruction = {7'b0,rom_data[24:20],small_rs1,3'b001,small_rd,7'h13};
        else if (sw_ok)
            instruction = {7'h08,3'b0,rom_data[21:20],5'b0,3'b010,rom_data[11:9],2'b0,7'h23};
        else if (jump_ok)
            instruction = {{4{rom_data[31]}},rom_data[27:22],1'b0,{9{rom_data[31]}},5'b0,7'h6f};
    end"""


def board_bytes():
    text = source.board_bytes(True).decode("ascii")
    text = _replace(text, f"module {source.TOP} (", f"module {TOP} (")
    text = _replace(
        text, "    wire [31:0] instruction = {rom_data[31:28],hi,top_row,rom_data[19:0]};", _FILTER
    )
    return text.encode("ascii")


def open_sources() -> list[Path]:
    prepare.sources()
    source._check(CPU, core_bytes())
    source._check(OPEN, board_bytes())
    return [CPU, OPEN]
