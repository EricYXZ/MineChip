"""Packed firmware and constant-case tables in ordinary synchronous RTL."""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest

from examples.processor import assembler, machine
from rededa import arrayinfer, assembly, formal, macro_rtl, macrogen

ROOT = Path(__file__).resolve().parents[1]
CPU = ROOT / "examples/processor/behavioral_cpu.sv"
PDK = json.loads((ROOT / "src/minechip/pdk/weave26.json").read_text(encoding="utf8"))
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")
OPTIONS = {
    "allow_feedback": True,
    "allow_dual": True,
    "allow_two_reads": True,
    "allow_rom": True,
}


def source(tmp_path, body, *, params="parameter [15:0] lookup=16'h78f1", aw=2, width=4):
    p = tmp_path / "dut.sv"
    p.write_text(
        f"""
        module dut #({params})(input clk, input [{aw - 1}:0] row,
                              output logic [{width - 1}:0] result);
            {body}
        endmodule
        """,
        encoding="ascii",
    )
    return p


def assemble(d, *, flip_row=None):
    masters = {}
    for m in d.instances:
        words = m.words
        if flip_row is not None and m.kind == "rom":
            words = tuple(word ^ int(i == flip_row) for i, word in enumerate(words))
        masters[m.path] = macrogen.make(
            macrogen.Spec(m.kind, m.depth, m.width, words=words)
        )
    chip, phy = assembly.build(d, masters, PDK, base=74)
    assert len(chip.registers) == len(d.state_bits)
    assert all(inst["inferred"] for inst in chip.instances)
    assert set(d.state_bits) == set(phy.graph["state"])
    assert not any(b.startswith("redstone_wire") for b in chip.blocks.values())
    return chip, phy


def prove_original(p, d, tmp_path, **opts):
    assert d is not None and all(inst.inferred for inst in d.instances)
    chip, phy = assemble(d)
    out = tmp_path / "formal"
    report = formal.prove([p], d.top, phy.graph, out, **opts)
    assert report["status"] == "PROVED", report.get("reason")
    assert report["checked_bits"] == len(d.state_bits) + len(d.outputs)
    archive = json.loads((out / "rtl/manifest.json").read_text(encoding="utf8"))
    assert len(archive["roots"]) == 1
    assert (out / "rtl" / archive["roots"][0]).read_bytes() == p.read_bytes()
    assert not any(u["name"] == "memory-models.v" for u in archive["units"])
    return chip, phy


def program():
    return assembler.assemble(assembler.DEFAULT.read_text(encoding="utf8"))


def test_same_words_as_assembly_and_explicit_hard_macros_with_original_state_names():
    assert "rededa_" not in CPU.read_text(encoding="utf8")
    d = arrayinfer.split(CPU, CPU.stem, **OPTIONS)
    old = macro_rtl.split(
        CPU.with_name("micro8s.sv"), "micro8s", [], allow_registers=True
    )
    assert [(m.path, m.kind, m.depth, m.width) for m in d.instances] == [
        ("CODE", "rom", 16, 17),
        ("rf", "sram_2r1w", 8, 8),
        ("dmem", "sram", 8, 8),
    ]
    rom, rf, ram = d.instances
    assert rom.inferred and rom.clock is None and rom.state == {}
    assert rom.words == old.instances[0].words == tuple(inst.word for inst in program())
    assert rf.state["mem[3][2]"] == "rf[3][2]"
    assert ram.state["mem[6][7]"] == "dmem[6][7]"
    assert d.inputs == ["reset"] and d.clock == "clk"
    assert len(d.state_bits) == 140 and len(d.outputs) == 8
    assert [s.reads for s in d.islands] == [["CODE"], ["rf"], ["dmem"], []]
    assert not d.graph.unused_inputs
    assert len(d.graph.nodes) == len(old.graph.nodes)


def physical_state(state):
    bits = {}
    for name, words in (("rf", state.regs), ("dmem", state.ram)):
        for row, word in enumerate(words):
            bits.update({f"{name}[{row}][{j}]": (word >> j) & 1 for j in range(8)})
    for name, word, width in (("led", state.led, 8), ("pc", state.pc, 4)):
        bits.update({f"{name}[{j}]": (word >> j) & 1 for j in range(width)})
    return bits


@YOSYS
def test_original_behavioral_cpu_proves_all_148_endpoints_and_matches_isa(tmp_path):
    d = arrayinfer.split(CPU, CPU.stem, **OPTIONS)
    chip, phy = prove_original(CPU, d, tmp_path)
    assert len(chip.captures) == 8
    assert phy.stats["cts"]["min_commit_setup_rt"] > 0
    assert not set(chip.captures).intersection(d.state_bits)
    firmware = program()
    rng = random.Random(10091)
    for pc in range(16):
        before = machine.State(
            tuple(rng.getrandbits(8) for _ in range(8)),
            tuple(rng.getrandbits(8) for _ in range(8)),
            pc,
            rng.getrandbits(8),
        )
        for reset in (False, True):
            after = machine.step(before, firmware, reset).state
            actual = phy.values({"reset": reset}, physical_state(before))
            assert actual["next"] == physical_state(after)
            assert actual["outputs"] == {
                f"led[{k}]": (before.led >> k) & 1 for k in range(8)
            }


@YOSYS
@pytest.mark.parametrize(
    "address", ["row*4", "4*row", "row*WIDTH", "WIDTH*row", "{2'b00,row} << 2"]
)
def test_packed_lsb_first_scaled_index_parameter_override_and_shift(tmp_path, address):
    p = source(
        tmp_path,
        f"always_ff @(posedge clk) result <= lookup[{address} +: WIDTH];",
        params="parameter WIDTH=4, parameter [15:0] lookup=16'h78f1",
    )
    assert arrayinfer.split(p, "dut") is None
    params = {"lookup": 0x53D7}
    d = arrayinfer.split(p, "dut", parameters=params, allow_rom=True)
    assert len(d.instances) == 1 and d.instances[0].words == (7, 13, 3, 5)
    assert d.instances[0].module == "rededa_rom"
    assert len(d.state_bits) == 4
    prove_original(p, d, tmp_path, parameters=params)


@YOSYS
def test_guarded_five_row_table_preserves_nonzero_default(tmp_path):
    p = source(
        tmp_path,
        """
        wire [2:0] selected = row;
        always_ff @(posedge clk)
            result <= row < 5 ? lookup[selected * 4 +: 4] : 4'ha;
        """,
        params="parameter [19:0] lookup=20'h4f1d0",
        aw=3,
    )
    d = arrayinfer.split(p, "dut", allow_rom=True)
    assert d.instances[0].words == (0, 13, 1, 15, 4)
    assert any(
        item["result"] == "unsat" and "ROM row" in item["check"]
        for item in d.graph.guard_proofs
    )
    prove_original(p, d, tmp_path)


@YOSYS
def test_single_bit_image_maps_to_an_addressable_word(tmp_path):
    p = source(
        tmp_path,
        "always_ff @(posedge clk) result <= lookup[row];",
        params="parameter [7:0] lookup=8'h69",
        aw=3,
        width=1,
    )
    d = arrayinfer.split(p, "dut", allow_rom=True)
    assert d.instances[0].words == (1, 0, 0, 1, 0, 1, 1, 0)
    assert d.instances[0].outputs == {"data": "lookup.data"}
    prove_original(p, d, tmp_path)


@YOSYS
@pytest.mark.parametrize("second,count", [("row", 1), ("other", 2)])
def test_shared_table_deduplicates_only_the_same_physical_read_bus(
    tmp_path, second, count
):
    p = source(
        tmp_path,
        f"""
        wire [1:0] other = ~row;
        always_ff @(posedge clk)
            result <= {{lookup[row*4+:4],lookup[{second}*4+:4]}};
        """,
        width=8,
    )
    d = arrayinfer.split(p, "dut", allow_rom=True)
    assert len(d.instances) == count
    assert all(m.words == (1, 15, 8, 7) and not m.state for m in d.instances)
    assert len(d.state_bits) == 8
    prove_original(p, d, tmp_path)


@YOSYS
def test_constant_case_lookup_nested_in_an_ordinary_peripheral(tmp_path):
    p = tmp_path / "dut.sv"
    p.write_text(
        """
        module peripheral(input [1:0] index, output logic [5:0] decoded);
            localparam integer SECOND=1;
            always_comb case (index)
                0: decoded = 6'h35;
                SECOND: decoded = 6'h28;
                2: decoded = 6'h06;
                default: decoded = 6'h33;
            endcase
        endmodule
        module dut(input clk, input [1:0] row, output reg [5:0] result);
            wire [5:0] data;
            peripheral u(.index(row),.decoded(data));
            always @(posedge clk) result <= data;
        endmodule
        """,
        encoding="ascii",
    )
    d = arrayinfer.split(p, "dut", allow_rom=True)
    assert d.instances[0].path == "u.decoded_table"
    assert d.instances[0].words == (53, 40, 6, 51)
    prove_original(p, d, tmp_path)


@YOSYS
def test_firmware_bit_flipped_in_the_physical_master_finds_a_counterexample(tmp_path):
    p = source(tmp_path, "always_ff @(posedge clk) result<=lookup[row*4+:4];")
    d = arrayinfer.split(p, "dut", allow_rom=True)
    _, phy = assemble(d, flip_row=2)
    proof = formal.prove([p], d.top, phy.graph, tmp_path / "wrong")
    assert proof["status"] == "COUNTEREXAMPLE", proof.get("reason")


@pytest.mark.parametrize(
    "selection,decl,aw",
    [
        ("lookup[row * 3 +: 4]", "parameter [15:0] lookup=16'h7111", 2),
        ("lookup[row * 3'd4 +: 4]", "parameter [19:0] lookup=20'h4f1d0", 3),
        ("lookup[row << 2 +: 4]", "parameter [15:0] lookup=16'h7111", 2),
        ("lookup[row * 4 +: 4]", "parameter [15:0] lookup=16'h71x1", 2),
        ("lookup[row * 4 +: 4]", "parameter [0:15] lookup=16'h7111", 2),
        ("lookup[row * 4 +: 4]", "parameter [17:0] lookup=18'h7111", 2),
        ("lookup[row * 4 +: 4]", "parameter [19:0] lookup=20'h4f1d0", 3),
        ("row<6 ? lookup[row*4+:4] : 0", "parameter [19:0] lookup=20'h4f1d0", 3),
        ("lookup[$signed(row)*4+:4]", "parameter [15:0] lookup=16'h7111", 2),
    ],
)
def test_misaligned_unknown_truncated_and_undefined_tables_do_not_infer(
    tmp_path, selection, decl, aw
):
    p = source(
        tmp_path,
        f"always_ff @(posedge clk) result <= {selection};",
        params=decl,
        aw=aw,
    )
    assert arrayinfer.split(p, "dut", allow_rom=True) is None


@pytest.mark.parametrize(
    "body",
    [
        "always_comb case (row) 0:t=4'h1; 1:t=4'h2; endcase",
        "always_comb casez (row) 2'b0?:t=4'h1; default:t=4'h4; endcase",
        "always_comb case (row) 0:t=4'h1; 1:t={2'b00,row}; default:t=4'h4; endcase",
        "always_comb case (row) 0:t=4'h1; 1:t=4'hx; default:t=4'h4; endcase",
        "always_comb case (row) 0:t=4'h1; 0:t=4'h2; default:t=4'h4; endcase",
    ],
)
def test_partial_or_nonconstant_case_is_not_treated_as_a_rom(tmp_path, body):
    p = source(
        tmp_path,
        f"logic [3:0] t; {body} always_ff @(posedge clk) result <= t;",
    )
    assert arrayinfer.split(p, "dut", allow_rom=True) is None


FSM = """
    logic [1:0] state, next_state;
    wire [1:0] phase = state;
    always_comb case (phase)
        0: next_state=2'd2;
        1: next_state=2'd3;
        2: next_state=2'd1;
        3: next_state=2'd0;
        default: next_state=2'd0;
    endcase
    wire [1:0] next_alias=next_state;
    always_ff @(posedge clk) state <= row[0] ? next_alias : state;
"""


def test_dense_state_transition_case_stays_in_logic_even_through_aliases(tmp_path):
    p = source(tmp_path, FSM + "assign result={state,next_state};")
    assert arrayinfer.split(p, "dut", **OPTIONS) is None


@YOSYS
def test_dropping_state_case_keeps_unrelated_rom_and_working_memory(tmp_path):
    p = source(
        tmp_path,
        FSM
        + """
        logic [3:0] saved [0:3];
        wire [3:0] payload = lookup[state*4+:4];
        always_ff @(posedge clk) if(row[1]) saved[row] <= payload;
        assign result = saved[row];
        """,
    )
    d = arrayinfer.split(p, "dut", **OPTIONS)
    assert [(m.path, m.kind) for m in d.instances] == [
        ("lookup", "rom"),
        ("saved", "sram"),
    ]
    assert len(d.state_bits) == 18
    prove_original(p, d, tmp_path)


def test_clocked_case_and_comb_only_table_keep_their_existing_frontends(tmp_path):
    for declaration in [
        """always_ff @(posedge clk) case(row)
               0:result<=4'h1; 1:result<=4'h4; default:result<=4'h2;
           endcase""",
        """always_comb case(row)
               0:result=4'h1; 1:result=4'h4; default:result=4'h2;
           endcase""",
    ]:
        p = source(tmp_path, declaration)
        assert arrayinfer.split(p, "dut", **OPTIONS) is None


def test_enum_controller_cases_are_never_implicit_program_roms(tmp_path):
    p = source(
        tmp_path,
        """
        typedef enum logic [1:0] {IDLE, START, WORK, STOP} mode_t;
        mode_t state;
        always_ff @(posedge clk) state <= row[0] ? START : IDLE;
        always_comb case(state)
            IDLE: result=4'h1;
            START: result=4'h2;
            WORK: result=4'h4;
            STOP: result=4'h8;
        endcase
        """,
    )
    assert arrayinfer.split(p, "dut", **OPTIONS) is None
