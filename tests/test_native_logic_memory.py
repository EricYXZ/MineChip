"""Native logic fallback for arrays, including control and address guards."""

from itertools import product
from pathlib import Path

import pytest

from rededa import formal, meminfer, memrtl, redproof, reference_rtl_native, rtl


def write(folder, body):
    src = folder / "dut.sv"
    src.write_text(body, encoding="ascii")
    return src


def graph(g):
    states = set(g.state_bits.values())
    return {
        "inputs": g.inputs,
        "outputs": g.outputs,
        "state": g.state_bits,
        "next": g.next_bits,
        "clock": g.clock,
        "nodes": {
            key: ("STATE" if key in states else "IN", []) if op == "IN" else (op, list(args))
            for key, (op, args) in g.nodes.items()
        },
    }


def prove(src, out, top="dut", **options):
    g = rtl.read_design(src, top, frontend="native", **options)
    model = graph(g)
    proof = formal.prove(
        src, top, model, out, proof_engine="redproof-native", parameters=options.get("parameters")
    )
    assert proof["status"] == "PROVED", proof.get("reason")
    assert proof["checked_bits"] == len(g.state_bits) + len(g.outputs)
    assert redproof.replay(out / "gold.json", model, out, top=top)["status"] == "PROVED"
    assert not (out / "gold.ys").exists()
    return g


def bits(name, value, n):
    return {f"{name}[{i}]": value >> i & 1 for i in range(n)}


@pytest.mark.parametrize("depth,width", [(2, 1), (4, 4), (5, 3), (8, 8), (32, 8)])
def test_logic_sram_names_ports_and_shared_row_write_select(tmp_path, depth, width):
    p = write(tmp_path, memrtl.source(depth, width, "dut"))
    g = prove(p, tmp_path / "proof")
    expected = memrtl.state_names(depth, width)
    assert list(g.state_bits) == list(g.next_bits) == expected
    assert g.clock == "clk" and not g.unused_inputs
    assert meminfer.bind(g)["state"] == expected
    if depth in (4, 8, 32):
        # One enable per decoded row. A second, per-cell enable mux would
        # add roughly three more gates per cell and another logic level.
        gates = sum(op in ("XOR", "OR") for op, _ in g.nodes.values())
        assert gates <= 4 * depth * width + 2 * depth + width
        levels = {}
        for key, (op, args) in g.nodes.items():
            levels[key] = 0 if op in ("TRUE", "IN") else 1 + max(levels[abs(x)] for x in args)
        assert max(levels[abs(key)] for key in g.next_bits.values()) <= 4


def test_simultaneous_writes_old_read_and_no_address_alias(tmp_path):
    src = write(
        tmp_path,
        """
        module dut(input clk, ena, enb, d, input [2:0] a,b, output q, output reg seen);
            reg bank [0:2];
            assign q = a<3 ? bank[a] : 1'b1;
            always @(posedge clk) begin
                if (ena) bank[a] <= d;
                if (enb) bank[b] <= ~d;
                if (a<3) seen <= bank[a];
            end
        endmodule
    """,
    )
    g = prove(src, tmp_path / "proof")
    assert len(g.state_bits) == 4 and g.guard_proofs
    for old, a, b, ena, enb, d in product(
        range(8), (0, 1, 2, 3, 4, 7), (0, 1, 2, 3, 4, 7), range(2), range(2), range(2)
    ):
        before = {**bits("bank", old, 3), "seen": old & 1}
        drive = {**bits("a", a, 3), **bits("b", b, 3), "ena": ena, "enb": enb, "d": d}
        outputs, nxt = meminfer.evaluate(g, 1, drive, before)
        assert outputs == {"q": old >> a & 1 if a < 3 else 1, "seen": old & 1}
        expected = before.copy()
        if ena and a < 3:
            expected[f"bank[{a}]"] = d
        if enb and b < 3:
            expected[f"bank[{b}]"] = 1 - d
        if a < 3:
            expected["seen"] = old >> a & 1
        assert nxt == expected
    broken = graph(g)
    broken["next"] = {**broken["next"], "bank[0]": g.state_bits["bank[0]"]}
    fault = formal.prove(src, "dut", broken, tmp_path / "defect", proof_engine="redproof-native")
    assert fault["status"] == "COUNTEREXAMPLE"
    witness = fault["counterexample"]
    assert witness["rtl"]["outputs"] == witness["physical"]["outputs"]
    assert witness["rtl"]["next_state"] != witness["physical"]["next_state"]


def test_signed_index_shifted_rows_and_static_overrides(tmp_path):
    src = write(
        tmp_path,
        """
        module dut(input clk,we,clear,input signed [3:0] row,input [2:0] data,output [2:0] q);
            reg [2:0] mem [4:2];
            always_ff @(posedge clk) begin
                mem[2] <= data;
                if(we) mem[row] <= mem[2];
                if(clear) mem[3] <= 0;
            end
            assign q=(row>=2 && row<=4) ? mem[row] : 3'h5;
        endmodule
    """,
    )
    g = prove(src, tmp_path / "proof")
    assert set(g.state_bits) == {f"mem[{i}][{k}]" for i in (2, 3, 4) for k in range(3)}
    assert all(t["result"] == "unsat" for t in g.guard_proofs)


def test_distinct_generated_wires_and_static_lanes(tmp_path):
    src = write(
        tmp_path,
        """
        module dut(input clk, input [5:0] d, input [1:0] i, output [1:0] q);
            wire [1:0] bus[0:2];
            reg [0:1] words[2:0];
            for(genvar j=0; j<3; j++) begin: unpack
                assign bus[j]=d[j*2+:2];
            end
            always @(posedge clk) begin
                for(int k=0;k<3;k++) words[k]<=bus[k];
                words[2][1]<=d[0];
            end
            assign q=i<3 ? words[i] : 0;
        endmodule
    """,
    )
    g = prove(src, tmp_path / "proof")
    assert len(g.state_bits) == 6
    assert g.next_bits["words[2][1]"] == g.inputs["d[0]"]


@pytest.mark.parametrize("span,labels", [("4:0", range(5)), ("2:6", range(2, 7))])
def test_indexed_lamp_update_preserves_unselected_bits(tmp_path, span, labels):
    src = write(
        tmp_path,
        f"""
        module dut(input clk,we,clear,d,input [2:0] i,output reg [{span}] lamps);
            always @(posedge clk) begin
                if(we) lamps[i]<=d;
                if(clear) lamps[2]<=0;
            end
        endmodule
    """,
    )
    g = prove(src, tmp_path / "proof")
    before = {f"lamps[{i}]": i & 1 for i in labels}
    for index, we, clear, value in product(range(8), range(2), range(2), range(2)):
        drive = {**bits("i", index, 3), "we": we, "clear": clear, "d": value}
        outputs, nxt = meminfer.evaluate(g, 1, drive, before)
        expected = before.copy()
        if we and index in labels:
            expected[f"lamps[{index}]"] = value
        if clear:
            expected["lamps[2]"] = 0
        assert outputs == before and nxt == expected


def test_downward_slice_lower_bound_cannot_truncate(tmp_path):
    src = write(
        tmp_path,
        """
        module dut(input [7:0] d,input [1:0] i,output [4:0] q);
            assign q=d[i-:5];
        endmodule
    """,
    )
    with pytest.raises(ValueError, match="dynamic index"):
        rtl.read_design(src, "dut", frontend="native")
    good = src.read_text(encoding="ascii").replace("[1:0] i", "[2:0] i")
    write(tmp_path, good.replace("q=d[i-:5]", "q=i>=4 ? d[i-:5] : 0"))
    g = prove(src, tmp_path / "proof")
    assert g.guard_proofs and all(entry["result"] == "unsat" for entry in g.guard_proofs)


@pytest.mark.parametrize("style", ["priority", "parallel"])
@pytest.mark.parametrize("signed,labels", [("", (0, 1, 2, 3)), ("signed", (0, 1, -2, -1))])
def test_unsized_case_labels_are_exhaustive_only_after_real_extension(
    tmp_path, style, signed, labels
):
    src = write(
        tmp_path,
        f"""
        module dut(input {signed} [1:0] sel, output logic [3:0] y);
            always_comb case(sel)
                {labels[0]}: y=1; {labels[1]}: y=2;
                {labels[2]}: y=4; {labels[3]}: y=8;
            endcase
        endmodule
    """,
    )
    g = prove(src, tmp_path / "proof", case_style=style)
    for value in range(4):
        out, _ = meminfer.evaluate(g, 1, bits("sel", value, 2), {})
        assert out == bits("y", 1 << value, 4)
    if signed:
        broken = src.read_text(encoding="ascii").replace("-2:", "2:").replace("-1:", "3:")
        write(tmp_path, broken)
        with pytest.raises(ValueError, match="incomplete"):
            rtl.read_design(src, "dut", frontend="native", case_style=style)
        with pytest.raises(ValueError, match="latch"):
            reference_rtl_native.compile_module(src, "dut")


@pytest.mark.parametrize(
    "source,reason",
    [
        ("module dut(input a,output q); always @* q=a; endmodule", "wire|variable"),
        (
            "module dut(input a,output q); wire bus[0:1]; always @* bus[0]=a; assign q=bus[0]; endmodule",
            "wire",
        ),
        ("module dut(input a,output q); wire [a&0:0] bus; assign q=a; endmodule", "static integer"),
        ("module dut(input a,output q); reg bank[0:a&0]; assign q=a; endmodule", "static integer"),
    ],
)
def test_illegal_writes_and_nonconstant_dimensions_fail_on_both_paths(tmp_path, source, reason):
    src = write(tmp_path, source)
    with pytest.raises(ValueError, match=reason):
        rtl.read_design(src, "dut", frontend="native")
    with pytest.raises(ValueError, match=reason):
        reference_rtl_native.compile_module(src, "dut")


@pytest.mark.parametrize(
    "body,reason",
    [
        ("assign q=bank[a];", "dynamic index"),
        ("assign q=a<4 ? bank[a] : 0;", "dynamic index"),
        ("assign q=bank[3];", "out of range"),
        ("assign q=bank;", "row index"),
        ("always @(posedge clk) bank[b]<=d; assign q=a<3?bank[a]:0;", "multiple drivers"),
        ("always_comb bank[b]=d; assign q=a<3?bank[a]:0;", "positive edge"),
        ("always @(posedge clk) bank[b][0]<=d[0]; assign q=a<3?bank[a]:0;", "compile-time"),
        ("reg [511:0] big [0:512]; assign q=0;", "array budget"),
    ],
)
def test_unsupported_or_unsafe_memory_declines(tmp_path, body, reason):
    src = write(
        tmp_path,
        f"""
        module dut(input clk,input [1:0] a,b,d,output [1:0] q);
            logic [1:0] bank[0:2];
            always_ff @(posedge clk) bank[a]<=d;
            {body}
        endmodule
    """,
    )
    with pytest.raises(ValueError, match=reason):
        rtl.read_design(src, "dut", frontend="native")


def test_inconclusive_dynamic_read_is_not_a_license_to_use_zero(tmp_path, monkeypatch):
    src = write(
        tmp_path,
        """
        module dut(input clk,d,input [1:0] a,output q);
            reg bank[0:2];
            always @(posedge clk) bank[a]<=d;
            assign q=a<3 ? bank[a] : 0;
        endmodule
    """,
    )
    monkeypatch.setattr(redproof, "guards", lambda nodes, tests: ["unknown"] * len(tests))
    with pytest.raises(ValueError, match="guard is inconclusive"):
        rtl.read_design(src, "dut", frontend="native")


def test_mask_priority_functions_and_explicit_events_are_checked_independently(tmp_path):
    src = write(
        tmp_path,
        """
        module dut(input [3:0] a,b, output reg [3:0] y, output reg [2:0] p);
            function automatic [3:0] bump(input [3:0] v);
                if(v[1]) return 4'd7;
                return v+1;
            endfunction
            always @(a or b) begin y=b; y^=bump(a); end
            always_comb casez(a)
                4'b1???: p=4;
                4'bz1??: p=3;
                4'b??1?: p=2;
                4'b???1: p=1;
                default: p=0;
            endcase
        endmodule
    """,
    )
    g = prove(src, tmp_path / "proof", case_style="parallel")
    for a in range(16):
        y, _ = meminfer.evaluate(g, 1, {**bits("a", a, 4), **bits("b", 5, 4)}, {})
        assert y == {**bits("p", a.bit_length(), 3), **bits("y", 5 ^ (7 if a & 2 else a + 1), 4)}
    write(tmp_path, src.read_text(encoding="ascii").replace("a or b", "b"))
    for check in (
        lambda: rtl.read_design(src, "dut", frontend="native"),
        lambda: reference_rtl_native.compile_module(src, "dut"),
    ):
        with pytest.raises(ValueError, match="missing sensitivity"):
            check()


@pytest.mark.parametrize("token", ["1'bx", "'z"])
def test_unreachable_unknown_needs_an_independent_proof(tmp_path, token):
    src = write(
        tmp_path,
        f"""
        module dut(input [1:0] s,output y);
            wire [1:0] t=s;
            assign y=s==0 ? 0 : t==1 ? 1 : s==2 ? 1 : t==3 ? 0 : {token};
        endmodule
    """,
    )
    g = prove(src, tmp_path / "proof")
    assert g.guard_proofs == [dict(check="unreachable X/Z", result="unsat", expr="lit")]
    write(tmp_path, src.read_text(encoding="ascii").replace("t==3", "t==2"))
    with pytest.raises(ValueError, match="reachable X/Z"):
        rtl.read_design(src, "dut", frontend="native")
    with pytest.raises(ValueError, match="reachable X/Z"):
        reference_rtl_native.compile_module(src, "dut")


@pytest.mark.parametrize("top", ["comet", "raster"])
def test_frontend_templates_without_comparison_tools(tmp_path, top):
    src = Path(__file__).resolve().parents[1] / "examples/frontend" / (top + ".sv")
    options = {"parameters": {"LANES": 1, "W": 4}} if top == "raster" else {}
    prove(src, tmp_path / "proof", top, case_style="parallel", **options)
