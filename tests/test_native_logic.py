"""The native front end must compile RTL, not recognize fixture filenames."""

import json
from pathlib import Path
import pytest

from rededa import rtl, formal, weave
from examples.frontend.qualify import as_graph

ROOT = Path(__file__).resolve().parents[1]


def compile_rtl(tmp_path, source, **opts):
    file = tmp_path / "spec.sv"
    file.write_text(source, encoding="utf-8")
    graph = rtl.read_design(file, "spec", frontend="native", **opts)
    return file, graph


def values(graph, inputs, current=None):
    params = {**inputs, **(current or {})}
    bits = {}

    def get(node):
        return bits[abs(node)] ^ (node < 0)

    for i, (op, ins) in graph.nodes.items():
        if op == "IN":
            value = bool(params[ins[0]])
        elif op == "TRUE":
            value = True
        elif op == "OR":
            value = any(map(get, ins))
        elif op == "XOR":
            value = get(ins[0]) != get(ins[1])
        else:
            raise AssertionError(op)
        bits[i] = value
    return [[int(get(v)) for v in table.values()] for table in (graph.outputs, graph.next_bits)]


def test_nonblocking_reads_old_state_last_write_and_named_generate(tmp_path):
    _, g = compile_rtl(
        tmp_path,
        """
    module cellbit(input clk,d,force_on,output reg q);
      always @(posedge clk) begin
        q <= d;
        if (force_on) q <= 1'b1;
      end
    endmodule
    module spec(input clk,a,b,output [1:0] q);
      generate for (genvar j=0;j<2;j++) begin: lane
        cellbit u(.clk(clk),.d(q[1-j]),.force_on(j==1 ? b : a),.q(q[j]));
      end endgenerate
    endmodule""",
    )
    assert set(g.state_bits) == {"lane[0].u.q", "lane[1].u.q"}
    assert list(g.inputs) == ["a", "b"]
    for x in range(16):
        bits = [x >> k & 1 for k in range(4)]
        out, d = values(g, dict(zip(g.inputs, bits[:2])), dict(zip(g.state_bits, bits[2:])))
        assert out == bits[2:]
        assert d == [bits[3] | bits[0], bits[2] | bits[1]]


@pytest.mark.parametrize("style", ["priority", "parallel"])
def test_decoder_no_phantom_latch(tmp_path, style):
    _, g = compile_rtl(
        tmp_path,
        """
    module spec(input [1:0] a, output reg [3:0] y);
     always @* case (a)
        2'd0: y=1; 2'd1: y=2; 2'd2: y=4; 2'd3: y=8;
     endcase
    endmodule""",
        case_style=style,
    )
    for i in range(4):
        out, _ = values(g, {"a[0]": i & 1, "a[1]": i >> 1})
        assert out == [int(j == i) for j in range(4)]


def test_context_carry_and_reversed_ranges(tmp_path):
    _, g = compile_rtl(
        tmp_path,
        """
    module spec(input [0:3] a, input [5:2] b, input c, output [4:0] y);
      assign y=a+b+c;
    endmodule""",
    )
    assert list(g.inputs)[:4] == ["a[3]", "a[2]", "a[1]", "a[0]"]
    for k in range(512):
        v = dict(zip(g.inputs, (k >> i & 1 for i in range(9))))
        bits, _ = values(g, v)
        assert sum(x << i for i, x in enumerate(bits)) == (k & 15) + (k >> 4 & 15) + (k >> 8)


def test_native_static_loop_primitive(tmp_path):
    _, g = compile_rtl(
        tmp_path,
        """
    module spec(input [3:0] a, output reg [3:0] y, output check_o);
      always_comb for (int i=0;i<4;i++) y[i]=a[3-i];
      xor g(check_o,a[0],a[1],a[2],a[3]);
    endmodule""",
    )
    for k in range(16):
        a = [k >> i & 1 for i in range(4)]
        assert values(g, dict(zip(g.inputs, a)))[0] == a[::-1] + [sum(a) % 2]


@pytest.mark.parametrize(
    "source",
    [
        "module spec(input a,output reg q);always @* if(a) q=1;endmodule",
        "module spec(input a,output reg q);always_ff @(*) q=a;endmodule",
        "module spec(input a,output q);assign q=~q;endmodule",
        "module spec(input a,output q);assign q=1'bx;endmodule",
        "module spec(input a,output q);assign q=a;assign q=0;endmodule",
        "module spec(input clk,output reg q);always @(posedge clk) q<=clk;endmodule",
        "module spec(input a,b,output reg x,y);always @(posedge a) x<=y;always @(posedge b) y<=x;endmodule",
        "module spec(input [2:0] a,input [1:0] i,output y);assign y=a[i];endmodule",
        "module spec(input a,output b);assign b=missing;endmodule",
        "module spec(input a,output b);assign b=a[2];endmodule",
    ],
)
def test_native_rejects_unsupported_or_unsafe(tmp_path, source):
    with pytest.raises(ValueError):
        compile_rtl(tmp_path, source)


def test_native_no_external_mapper_or_array_fallback(tmp_path):
    source = ROOT / "examples/full_adder.sv"
    with pytest.raises(ValueError, match="native mapper"):
        weave.build(
            source,
            frontend="native",
            offline=True,
            out=tmp_path / "abc",
            physical={"mapper": "portfolio"},
        )
    with pytest.raises(ValueError, match="no memory instances"):
        weave.build(source, frontend="native", offline=True, out=tmp_path / "hard", macro="chip")


def test_unmodified_core_sources_and_native_binding(tmp_path):
    from examples.falling import generate

    g = rtl.read_design(
        generate.sources(compact=True), generate.COMPACT, frontend="native", case_style="parallel"
    )
    assert len(g.state_bits) == 260 and list(g.outputs) == [f"led[{i}]" for i in range(24)]
    assert any(item["result"] == "unsat" for item in g.guard_proofs)
    assert all(name in g.inputs for name in ("prog", "reset", "slot[0]", "nibble[3]"))
    assert "cpu" in {name.split(".")[-1] for name in g.instances}
    proof = formal.prove(
        generate.sources(compact=True),
        generate.COMPACT,
        as_graph(g),
        tmp_path / "formal",
        proof_engine="redproof-native",
    )
    assert proof["status"] == "PROVED" and proof["checked_bits"] == 284
    assert (
        json.loads((tmp_path / "formal/equivalence.json").read_bytes())["reference_engine"]
        == "minechip-native"
    )
