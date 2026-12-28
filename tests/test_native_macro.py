"""Native hard-memory partitioning, port proofs and source-only equivalence."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from rededa import arrayinfer, macro_rtl, sram_bind

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = dict(
    frontend="native", allow_feedback=True, allow_dual=True, allow_two_reads=True, allow_rom=True
)


def write(folder, body):
    file = folder / "dut.sv"
    file.write_text(body, encoding="ascii")
    return file


def test_isolated_native_fixed_bindings_and_behavioral_processor():
    script = r"""
import json,sys
from pathlib import Path

def forbid(event, args):
    if event in ("os.system", "subprocess.Popen"):
        raise AssertionError("unexpected external command")
    if event == "import" and args[0].partition(".")[0] in ("z3", "pyslang", "pysat"):
        raise AssertionError("unexpected external HDL or solver import")
sys.addaudithook(forbid)
root = Path(sys.argv[1])
sys.path[:0] = [str(root / "src"), str(root)]
from rededa import arrayinfer, macro_rtl, sram_bind
from examples.processor import assembler

macros = root / "examples/macros/rtl"
processor = root / "examples/processor"
masters = []
for item in json.loads((root/"src/minechip/pdk/library.json").read_bytes()):
    name = item.get("name", "{kind}_{depth}x{width}".format(**item))
    if name in ("rom_digit_segments","sram_2r1w_8x8"):
        masters.append(dict(item,module=name))
digit = macro_rtl.split(macros/"digit_history.sv", "digit_history", masters, allow_registers=True)
assert [(m.path,m.kind) for m in digit.instances] == [("font","rom"),("history","sram_2r1w")]
assert len(digit.state_bits)==80 and digit.clock=="clk"

cpu = processor / "behavioral_cpu.sv"
assert sram_bind.probe(cpu, cpu.stem) is None
opts=dict(allow_dual=True,allow_two_reads=True,allow_rom=True,allow_feedback=True)
d = arrayinfer.split(cpu,cpu.stem,**opts)
exp = macro_rtl.split(processor/"micro8s.sv", "micro8s", [], frontend="native",allow_registers=True)
assert [(m.path,m.kind,m.width,m.depth) for m in d.instances] == [
    ("CODE","rom",17,16),("rf","sram_2r1w",8,8),("dmem","sram",8,8)]
firmware=assembler.assemble(assembler.DEFAULT.read_text(encoding="utf8"))
assert d.instances[0].words == exp.instances[0].words == tuple(i.word for i in firmware)
assert len(d.graph.nodes) == len(exp.graph.nodes)
assert d.inputs==["reset"] and d.clock=="clk"
assert len(d.outputs)==8 and len(d.state_bits)==140
assert d.instances[1].state["mem[3][2]"]=="rf[3][2]"
assert d.instances[2].state["mem[6][7]"]=="dmem[6][7]"
assert [s.reads for s in d.islands]==[["CODE"],["rf"],["dmem"],[]]
assert not d.graph.unused_inputs
for example,kind in (("array_controller","sram"), ("queue_controller","sram_1r1w"),
                     ("regfile","sram_2r1w")):
    result = arrayinfer.split(macros/(example+".sv"),example,**opts)
    assert [m.kind for m in result.instances]==[kind]
assert not {"pyslang","z3","numpy","pysat","rededa.frontend.slang","rededa.slang_macro"} & sys.modules.keys()
"""
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", script, str(ROOT)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_native_fixed_pins_aliases_include_and_generated_lanes(tmp_path):
    (tmp_path / "config.svh").write_text("\x60define WORDS 2\n", encoding="ascii")
    p = write(
        tmp_path,
        """
        \x60timescale 10ns/1ns
        \x60include "config.svh"
        module dut(input clk, en, a, input [1:0] d, output [1:0] q);
            wire edge_clock=clk;
            for (genvar i=0;i<2;i++) begin : lane
                minechip_sram #(.DEPTH(\x60WORDS),.WIDTH(\x60WIDTH)) m(
                    .clk(edge_clock),.we(en),.addr(a),.din(d[i]),.dout(q[i]));
            end
        endmodule
    """,
    )
    d = macro_rtl.split(p, "dut", [], frontend="native", defines={"WIDTH": 1})
    assert d.state_bits == [f"lane[{i}].m.mem[{row}]" for i in range(2) for row in range(2)]
    assert d.clock == "clk" and [m.clock for m in d.instances] == ["clk", "clk"]
    for i, m in enumerate(d.instances):
        assert d.graph.outputs[m.inputs["din"]] == d.graph.inputs[f"d[{i}]"]
        assert d.graph.outputs[f"q[{i}]"] == d.graph.inputs[m.outputs["dout"]]


def test_wire_array_routes_generated_banks_without_extra_state(tmp_path):
    from rededa import assembly, formal, macrogen

    src = ROOT / "examples/macros/rtl/bank_array.sv"
    layout = macro_rtl.split(src, src.stem, [], frontend="native")
    assert [m.path for m in layout.instances] == [f"bank[{i}].ram" for i in range(3)]
    assert len(layout.state_bits) == 273 and not layout.registers
    params = {"BANKS": 2, "ROWS": 3, "BITS": 1}
    d = macro_rtl.split(src, src.stem, [], frontend="native", parameters=params)
    assert len(d.state_bits) == 6 and not d.registers
    masters = {m.path: macrogen.make(macrogen.Spec(m.kind, m.depth, m.width)) for m in d.instances}
    pdk = json.loads((ROOT / "src/minechip/pdk/weave26.json").read_bytes())
    _, physical = assembly.build(d, masters, pdk, base=74)
    model = tmp_path / "sram.sv"
    model.write_text(macrogen.GENERIC_RAM, encoding="ascii")
    proof = formal.prove(
        [src, model],
        src.stem,
        physical.graph,
        tmp_path / "proof",
        parameters=params,
        proof_engine="redproof-native",
    )
    assert proof["status"] == "PROVED" and proof["checked_bits"] == 7


@pytest.mark.parametrize(
    "ports,reason",
    [
        ("clk&we,we,a,d,q", "clock"),
        ("clk,we,a,clk,q", "clock used as data"),
        ("clk,we,a,,q", "unconnected"),
        (",we,a,d,q", "unconnected"),
        ("clk,we,~q,d,q", "address loop"),
        ("clk,we,a,d,{q,q}", "multiple drivers"),
    ],
)
def test_native_rejects_invalid_macro_boundaries(tmp_path, ports, reason):
    p = write(
        tmp_path,
        f"""
        module dut(input clk, we, a, d, output q);
            rededa_sram #(.DEPTH(2),.WIDTH(1)) m({ports});
        endmodule
    """,
    )
    with pytest.raises(ValueError, match=reason):
        macro_rtl.split(p, "dut", [], frontend="native")


def test_macro_constant_and_descriptor_budgets(tmp_path):
    bad = write(
        tmp_path,
        """
        module dut(input row, output q);
            minechip_rom #(.DEPTH(2), .WIDTH(1), .INIT(row & 0)) m(row,q);
        endmodule
    """,
    )
    with pytest.raises(ValueError, match="compile-time"):
        macro_rtl.split(bad, "dut", [])
    with pytest.raises(ValueError, match="array budget"):
        macro_rtl.split(bad, "dut", [dict(module="huge", kind="sram", width=512, depth=129)])
    with pytest.raises(ValueError, match="frontend"):
        arrayinfer.split(bad, "dut", frontend="unknown")


def test_exact_sram_probe_keeps_noncanonical_memory_on_mixed_path(tmp_path):
    path = ROOT / "examples/memory/sram/byte_store.sv"
    match = sram_bind.probe(path, path.stem, parameters={"AW": "3", "DW": "5"})
    assert (match["width"], match["depth"]) == (5, 8)
    p = write(
        tmp_path,
        """
        module dut(input clk, en, addr, d, output q);
            logic m [0:1];
            always @(posedge clk) if (en) m[addr] <= ~d;
            assign q = m[addr];
        endmodule
    """,
    )
    assert sram_bind.probe(p, "dut") is None
    d = arrayinfer.split(p, "dut", **OPTIONS)
    assert d.instances[0].kind == "sram" and d.graph.outputs["m.din"] == -d.graph.inputs["d"]


def test_decoded_reads_collapse_and_keep_nonzero_guard_default(tmp_path):
    def infer(read):
        p = write(
            tmp_path,
            f"""
            module dut(input clk,we,input [2:0] rd,wr,input [3:0] d,output logic [3:0] q);
                logic [3:0] words [0:4];
                always_ff @(posedge clk) if(we) words[wr]<=d;
                {read}
            endmodule
        """,
        )
        return arrayinfer.split(p, "dut", **OPTIONS)

    decoded = infer("""
        integer r;
        always @* begin
            q = 4'hb;
            for (r=0;r<5;r++) if (rd==r) q=words[r];
        end
    """)
    direct = infer("assign q=rd<5 ? words[rd] : 4'hb;")
    assert len(decoded.graph.nodes) == len(direct.graph.nodes)
    assert decoded.instances[0].kind == "sram_1r1w"
    for i in range(3):
        assert decoded.graph.outputs[f"words.raddr[{i}]"] == decoded.graph.inputs[f"rd[{i}]"]
    assert direct.graph.guard_proofs and all(
        p["result"] == "unsat" for p in direct.graph.guard_proofs
    )


def test_inconclusive_proof_cannot_add_a_second_port(tmp_path, monkeypatch):
    from rededa import redproof

    p = write(
        tmp_path,
        """
        module dut(input clk, we, a, b, d, output q);
            reg m[0:1];
            always @(posedge clk) if(we) m[b]<=d;
            assign q=m[a];
        endmodule
    """,
    )
    assert arrayinfer.split(p, "dut", **OPTIONS).instances[0].kind == "sram_1r1w"
    monkeypatch.setattr(redproof, "guards", lambda nodes, tests: ["unknown"] * len(tests))
    assert arrayinfer.split(p, "dut", **OPTIONS) is None


@pytest.mark.parametrize(
    "body",
    [
        "always @(posedge clk) m[a]<=d; assign q=m[a]^m[b]^m[c];",
        "always @(posedge clk) begin m[a]<=d; m[b]<=~d; end assign q=m[a];",
        "always @(posedge clk) m[a]<=d; always @(posedge clk) m[b]<=d; assign q=m[a];",
        "always @(posedge clk) m[a][0]<=d[0]; assign q=m[b];",
        "always @(posedge clk) m[a]<=d; assign q=m[q];",
        "always @(posedge clk) m[a]<=d; assign q={m[a][0],m[a][0]};",
        "always @(posedge clk) m[0]<=d; assign q=m[a];",
        "always @(posedge clk) m[a]<=d; assign q=m[0];",
        "always @(posedge clk) m[a]<=d; assign q=m[{1'b1,b}];",
    ],
)
def test_native_unsafe_inference_declines_without_rewriting(tmp_path, body):
    text = f"""
        module dut(input clk,input [1:0] a,b,c,d,output [1:0] q);
            reg [1:0] m [0:3];
            {body}
        endmodule
    """
    src = write(tmp_path, text)
    original = src.read_bytes()
    assert arrayinfer.split(src, "dut", **OPTIONS) is None
    assert src.read_bytes() == original and not (tmp_path / "memory-models.v").exists()


def test_guarded_packed_firmware_wide_override_and_alias(tmp_path):
    p = write(
        tmp_path,
        """
        module dut #(parameter [39:0] IMAGE=0)(input clk,input [2:0] addr,output reg [7:0] q);
            wire [2:0] alias_addr=addr;
            always @(posedge clk) q<=addr<5 ? IMAGE[alias_addr*8 +: 8] : 8'hac;
        endmodule
    """,
    )
    d = arrayinfer.split(p, "dut", parameters={"IMAGE": 0xFA81B30220}, **OPTIONS)
    assert d.instances[0].words == (32, 2, 179, 129, 250)
    assert any(p["check"] == "ROM row" and p["result"] == "unsat" for p in d.graph.guard_proofs)
    original = p.read_text(encoding="ascii")
    for change in (original.replace("addr<5", "addr<6"), original.replace("*8", "*4'd8")):
        assert arrayinfer.split(write(tmp_path, change), "dut", **OPTIONS) is None


def test_scaled_row_calculation_preserves_the_width_of_the_offset(tmp_path):
    text = """
        module dut(input clk,input [1:0] i,output reg [3:0] q);
            localparam [15:0] IMAGE=16'h3210;
            always @(posedge clk) q<=IMAGE[(i+1'b1)*4 +: 4];
        endmodule
    """
    # The unsized scale widens the sum, so input 3 requests invalid row 4.
    assert arrayinfer.split(write(tmp_path, text), "dut", **OPTIONS) is None
    guarded = text.replace("q<=IMAGE", "if (i!=3) q<=IMAGE")
    d = arrayinfer.split(write(tmp_path, guarded), "dut", **OPTIONS)
    assert d.instances[0].words == (0, 1, 2, 3)
    assert d.graph.guard_proofs[0]["check"] == "ROM row"


def test_case_table_uses_context_for_fill_labels(tmp_path):
    p = write(
        tmp_path,
        """
        module dut(input clk,input [1:0] idx,output reg [1:0] q);
            logic [1:0] t;
            always_comb case(idx)
                '0:t=2; 2'd1:t=3; 2'd2:t=0; '1:t=1;
            endcase
            always @(posedge clk) q<=t;
        endmodule
    """,
    )
    d = arrayinfer.split(p, "dut", **OPTIONS)
    assert d.instances[0].words == (2, 3, 0, 1)


def test_dense_case_rom_skips_next_state_even_through_aliases(tmp_path):
    p = write(
        tmp_path,
        """
        module dut(input clk,input [1:0] index,output logic [1:0] lamps);
            logic [1:0] q,n,t;
            wire [1:0] aliased=q;
            always_comb case(aliased)
                0:n=2; 1:n=3; 2:n=1; default:n=0;
            endcase
            always_comb case(index)
                0:t=1; 1:t=2; 2:t=0; default:t=3;
            endcase
            always @(posedge clk) begin
                q<=index[0] ? n : q;
                lamps<=q^t;
            end
        endmodule
    """,
    )
    # The second allocation pass must reuse the original parse and settings.
    d = arrayinfer.split(iter([p]), "dut", **OPTIONS)
    assert [(m.path, m.words) for m in d.instances] == [("t_table", (1, 2, 0, 3))]
    assert len(d.state_bits) == 4


def test_small_assembly_compares_original_source_and_detects_wrong_firmware(tmp_path, monkeypatch):
    for key in ("pyslang", "z3", "pysat"):
        monkeypatch.setitem(sys.modules, key, None)
    from rededa import assembly, formal, macrogen, redproof

    p = write(
        tmp_path,
        """
        module dut(input clk,we,input [1:0] a,b,w,output logic [1:0] lamps);
            localparam [7:0] IMAGE=8'h39;
            logic [1:0] m[0:3];
            wire [1:0] data=IMAGE[w*2 +: 2];
            always @(posedge clk) begin
                if(we) m[w]<=data;
                lamps<=m[a]^m[b];
            end
        endmodule
    """,
    )
    d = arrayinfer.split(p, "dut", **OPTIONS)
    assert [(m.path, m.kind) for m in d.instances] == [("IMAGE", "rom"), ("m", "sram_2r1w")]
    pdk = json.loads((ROOT / "src/minechip/pdk/weave26.json").read_bytes())
    for faulty in (False, True):
        masters = {}
        for m in d.instances:
            words = tuple(x ^ int(faulty and i == 2) for i, x in enumerate(m.words))
            masters[m.path] = macrogen.make(macrogen.Spec(m.kind, m.depth, m.width, words=words))
        chip, physical = assembly.build(d, masters, pdk, base=74)
        assert all(m["inferred"] for m in chip.instances)
        assert set(physical.graph["state"]) == set(d.state_bits)
        out = tmp_path / ("wrong" if faulty else "proof")
        proof = formal.prove(p, "dut", physical.graph, out, proof_engine="redproof-native")
        if faulty:
            assert proof["status"] == "COUNTEREXAMPLE"
            assert proof["counterexample"]["inputs"]["we"] == 1
        else:
            assert proof["status"] == "PROVED" and proof["checked_bits"] == 12
            assert (
                redproof.replay(out / "gold.json", physical.graph, out, top="dut")["status"]
                == "PROVED"
            )
            manifest = json.loads((out / "rtl/manifest.json").read_bytes())
            assert [u["name"] for u in manifest["units"]] == ["dut.sv"]
            assert (out / "rtl" / manifest["roots"][0]).read_bytes() == p.read_bytes()
            assert not (out / "gold.ys").exists()
