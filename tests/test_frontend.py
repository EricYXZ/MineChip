"""Cross-check elaboration, arithmetic, procedural semantics and fail-closed paths."""

import itertools
import random
import shutil
from pathlib import Path

import pytest

from rededa.check import reference
from rededa.rtl import read_design

ROOT = Path(__file__).resolve().parents[1]


def compile_text(tmp_path, text, **kwargs):
    p = tmp_path / "dut.sv"
    p.write_text(text, encoding="utf8")
    return read_design(p, "dut", **kwargs)


def evaluate(g, stimuli):
    """Batch vectors in Python integer lanes, independently of RTL lowering."""
    mask = (1 << len(stimuli)) - 1
    nodes = {1: mask}
    for name, i in {**g.inputs, **g.state_bits}.items():
        nodes[i] = sum(v[name] << j for j, v in enumerate(stimuli))

    def bit(v):
        return nodes[v] if v > 0 else nodes[-v] ^ mask

    for i, (op, args) in g.nodes.items():
        if i in nodes:
            continue
        if op == "XOR":
            nodes[i] = bit(args[0]) ^ bit(args[1])
        else:
            assert op == "OR"
            nodes[i] = 0
            for v in args:
                nodes[i] |= bit(v)

    def unpack(pins, j):
        return {name: bit(v) >> j & 1 for name, v in pins.items()}

    return [(unpack(g.outputs, j), unpack(g.next_bits, j)) for j in range(len(stimuli))]


def word(name, n, v):
    return {f"{name}[{i}]" if n > 1 else name: v >> i & 1 for i in range(n)}


def number(y, name, n):
    return sum(y[k] << i for i, k in enumerate(word(name, n, 0)))


def depth(g):
    levels = {}
    for i, (op, args) in g.nodes.items():
        levels[i] = 0 if op in ("TRUE", "IN") else 1 + max(levels[abs(v)] for v in args)
    return max(levels[abs(v)] for v in g.outputs.values())


ADD = """module dut #(parameter W=3)(input [W-1:0] a,b, input cin,
    output [W:0] y,output [W-1:0] d);
    assign y=a+b+cin;
    assign d=a-b;
endmodule"""


@pytest.mark.parametrize("adder", ["ripple", "prefix", "kogge-stone", "auto"])
@pytest.mark.parametrize("n", [1, 3, 7, 16, 29, 32, 64, 129])
def test_prefix_and_ripple(tmp_path, adder, n):
    g = compile_text(tmp_path, ADD, adder=adder, parameters={"W": n})
    mask = (1 << n) - 1
    rng = random.Random(800 + n)
    words = list(
        itertools.product([0, 1, mask, mask >> 1], [0, 1, mask, mask >> 1], [0, 1])
    )
    words.extend(
        (rng.getrandbits(n), rng.getrandbits(n), rng.getrandbits(1)) for _ in range(96)
    )
    result = evaluate(
        g, [{**word("a", n, a), **word("b", n, b), "cin": c} for a, b, c in words]
    )
    for (a, b, c), (out, _) in zip(words, result, strict=True):
        assert number(out, "y", n + 1) == a + b + c
        assert number(out, "d", n) == (a - b) & mask
    if n >= 32 and adder != "ripple":
        assert depth(g) <= 4 * n.bit_length() + 2


def test_prefix_reduces_large_critical_depth(tmp_path):
    graphs = [
        compile_text(tmp_path, ADD, adder=kind, parameters={"W": 64})
        for kind in ("ripple", "prefix", "kogge-stone")
    ]
    ripple, prefix, kogge = graphs
    assert depth(kogge) < depth(prefix) < depth(ripple) // 3
    assert len(prefix.nodes) < len(kogge.nodes)


@pytest.mark.parametrize("adder", ["ripple", "prefix"])
def test_multiplier_shifts_compare_and_reductions(tmp_path, adder):
    g = compile_text(
        tmp_path,
        """
      module dut(input [4:0] a,b,output [9:0] p,output [4:0] l,r,
                 output [7:0] flags,output [4:0] rem,quot);
        assign p=a*b;
        assign l=a<<b;
        assign r=a>>b;
        assign flags={a < b, a>=b, a>b, a<=b, a==b, a!=b, ^a, ~|b};
        assign rem=a%4;
        assign quot=b/4;
      endmodule
      """,
        adder=adder,
    )
    words = list(itertools.product(range(32), repeat=2))
    result = evaluate(g, [{**word("a", 5, a), **word("b", 5, b)} for a, b in words])
    for (a, b), (out, _) in zip(words, result, strict=True):
        flags = int(
            "".join(
                str(int(x))
                for x in [
                    a < b,
                    a >= b,
                    a > b,
                    a <= b,
                    a == b,
                    a != b,
                    a.bit_count() & 1,
                    b == 0,
                ]
            ),
            2,
        )
        assert number(out, "flags", 8) == flags
        assert number(out, "p", 10) == a * b
        assert number(out, "l", 5) == (a << b) & 31
        assert number(out, "r", 5) == a >> b
        assert number(out, "rem", 5) == a % 4
        assert number(out, "quot", 5) == b // 4


def test_signed_arithmetic(tmp_path):
    g = compile_text(
        tmp_path,
        """
    module dut(input signed [3:0] a,b,output signed [7:0] p,output signed [3:0] y,output less);
       assign p=a*b;
       assign y=a>>>b[1:0];
       assign less=a < b;
    endmodule""",
        adder="prefix",
    )
    words = list(itertools.product(range(-8, 8), repeat=2))
    result = evaluate(g, [{**word("a", 4, a), **word("b", 4, b)} for a, b in words])
    for (a, b), (out, _) in zip(words, result, strict=True):
        assert number(out, "p", 8) == (a * b) & 255
        assert number(out, "y", 4) == (a >> (b & 3)) & 15
        assert int(out["less"]) == int(a < b)


def test_multifile_parameters_generate_and_dff(tmp_path):
    (tmp_path / "inc").mkdir()
    (tmp_path / "inc/params.svh").write_text("`define BIAS 2'd1\n")
    leaf = tmp_path / "slice.sv"
    leaf.write_text("""`include "params.svh"
    module part(input clk,en,input [1:0] d,output logic [1:0] q);
    always_ff @(posedge clk)
      if (en) q<=d + `BIAS;
    endmodule
    """)
    root = tmp_path / "dut.sv"
    root.write_text("""module dut #(parameter N=1)(input clk,en,input [N*2-1:0] x,output [N*2-1:0] y);
      for(genvar i=0;i<N;i=i+1) begin : slices
        `ifdef ENABLE
          part cell_i(.clk(clk),.en(en),.d(x[i*2+:2]),.q(y[i*2+:2]));
        `else
          assign y[i*2+:2]=0;
        `endif
      end
    endmodule""")
    g = read_design(
        [leaf, root],
        "dut",
        parameters={"N": 4},
        include_dirs=[tmp_path / "inc"],
        defines=["ENABLE"],
    )
    assert g.clock == "clk" and "clk" not in g.inputs
    assert list(g.state_bits) == [
        f"slices[{j}].cell_i.q[{b}]" for j in range(4) for b in range(2)
    ]
    prev = {k: j & 1 for j, k in enumerate(g.state_bits)}
    cases = [{**prev, **word("x", 8, 0b11100100), "en": v} for v in range(2)]
    hold, step = evaluate(g, cases)
    assert hold[1] == prev
    assert number(step[0], "y", 8) == 0xAA
    assert list(step[1].values()) == [1, 0, 0, 1, 1, 1, 0, 0]


@pytest.mark.parametrize("style", ["priority", "parallel"])
def test_ssa_case_and_old_state(tmp_path, style):
    g = compile_text(
        tmp_path,
        """
       module dut(input clk, reset, input [1:0] op, input [3:0] d,
                  output logic [3:0] q, r, output logic [3:0] y);
       always_comb begin
         y=0;
         for(int j=0;j<4;j+=1) y[j]=d[3-j];
         case(op)
            0: y += q;
            1,2: y ^= r;
            default: y = ~y;
         endcase
       end
       always_ff @(posedge clk) begin
          if(op[0]) begin q<=y; r<=q; end
          if(op[1]) q<=r;
          if(reset) begin q<=0; r<=0; end
       end
       endmodule
    """,
        case_style=style,
    )
    assert set(g.state_bits) == set(word("q", 4, 0)) | set(word("r", 4, 0))
    for op, reset in itertools.product(range(4), range(2)):
        inputs = {
            "reset": reset,
            **word("op", 2, op),
            **word("d", 4, 12),
            **word("q", 4, 5),
            **word("r", 4, 7),
        }
        ((out, nxt),) = evaluate(g, [inputs])
        y = [8, 4, 4, 12][op]
        assert number(out, "y", 4) == y
        assert number(nxt, "q", 4) == (
            0 if reset else 7 if op & 2 else y if op & 1 else 5
        )
        assert number(nxt, "r", 4) == (0 if reset else 5 if op & 1 else 7)


def test_register_file_and_index(tmp_path):
    g = compile_text(
        tmp_path,
        """
       module dut(input clk,we,input [1:0] rd,wr,input [3:0] data,output [3:0] y);
       logic [3:0] r [0:3];
       assign y=r[rd];
       always_ff @(posedge clk) if(we) r[wr]<=data;
       endmodule""",
    )
    for i, j, we in itertools.product(range(4), range(4), range(2)):
        inputs = {
            **word("rd", 2, i),
            **word("wr", 2, j),
            **word("data", 4, 12),
            "we": we,
        }
        for addr in range(4):
            inputs.update(word(f"r[{addr}]", 4, addr))
        ((out, nxt),) = evaluate(g, [inputs])
        assert number(out, "y", 4) == i
        for a in range(4):
            assert number(nxt, f"r[{a}]", 4) == (12 if we and a == j else a)


def test_dead_state_and_dead_input(tmp_path):
    g = compile_text(
        tmp_path,
        """module dut(input clk,a,b,output logic y);
       logic dead,x;
       always_ff @(posedge clk) begin x<=a; y<=x; dead<=b; end
       endmodule""",
    )
    assert g.dead_state == ["dead"]
    assert g.unused_inputs == ["b"]
    assert set(g.state_bits) == {"x", "y"}
    assert set(g.inputs) == {"a", "b"}
    assert g.next_bits == {"y": g.state_bits["x"], "x": g.inputs["a"]}


def test_guards_are_proved(tmp_path):
    g = compile_text(
        tmp_path,
        """
    module dut(input [1:0] s, input [7:0] a, output [3:0] r, output y);
      wire [2:0] i=(s==2) ? 3'd4 : {1'b0,s};
      assign r=a[i+:4];
      assign y=(s==0)? 1'b0:(s==1)? 1'b1:(s==2)? 1'b1:(s==3)? 1'b0:1'bx;
    endmodule""",
    )
    assert len(g.guard_proofs) == 2
    assert all(p["result"] == "unsat" for p in g.guard_proofs)
    out = evaluate(g, [{**word("s", 2, i), **word("a", 8, 0xD3)} for i in range(4)])
    assert [number(y, "r", 4) for y, _ in out] == [3, 9, 13, 10]
    assert [y["y"] for y, _ in out] == [0, 1, 1, 0]


def test_function_gate_and_explicit_sensitivity(tmp_path):
    g = compile_text(
        tmp_path,
        """
    module dut(input [2:0] a,b, output reg [2:0] y,output p);
      function automatic [2:0] fn(input [2:0] v);
        if(v[0]) return 3'd1;
        return v+1;
      endfunction
      always @(a or b) begin y=b; y^=fn(a); end
      nand gate1(p,a[0],b[2]);
    endmodule""",
    )
    words = list(itertools.product(range(8), repeat=2))
    output = evaluate(g, [{**word("a", 3, a), **word("b", 3, b)} for a, b in words])
    for (a, b), (out, _) in zip(words, output, strict=True):
        assert number(out, "y", 3) == b ^ (1 if a & 1 else a + 1)
        assert out["p"] == int(not (a & 1 and b & 4))


@pytest.mark.parametrize(
    "source,error",
    [
        ("always_latch if(a)y=b;", "expected always"),
        ("always_comb if(a)y=b;", "loop or incomplete"),
        ("always @(a) y=b;", "missing sensitivity"),
        ("always @(negedge clk) y<=a;", "sensitivity|edge"),
        ("always @(posedge clk or posedge a) y<=b;", "sensitivity|edge"),
        ("wire gclk=clk&b; always_ff @(posedge gclk) y<=a;", "clock"),
        ("always_ff @(posedge clk) y<=b|clk;", "clock used as data"),
        (
            "always_ff @(posedge clk) y<=x; logic x; always_ff @(posedge b)x<=a;",
            "multiple clock|before",
        ),
        ("assign y=a?1'b1:1'bx;", "reachable X/Z"),
        ("assign y=m[i];", "dynamic index"),
        ("assign y=y^b;", "loop"),
        ("initial y=1'b1;", "initial"),
        ("always_comb begin y=a; for(int j=0; j<10; j++) y=y^b; end", "max_unroll"),
    ],
)
def test_reject(tmp_path, source, error):
    with pytest.raises(ValueError, match=error):
        compile_text(
            tmp_path,
            f"module dut(input a,b,clk,input [2:0] i,input [4:0] m,output logic y); {source} endmodule",
            max_unroll=4,
        )


@pytest.mark.parametrize("style", ["priority", "parallel"])
def test_comet_program(style):
    g = read_design(ROOT / "examples/frontend/comet.sv", "comet", case_style=style)
    q = 0
    trace = []
    for _ in range(45):
        ((out, nxt),) = evaluate(g, [{**word("q", 11, q), "run": 1, "reset": 0}])
        assert number(out, "q", 11) == q
        q = number(nxt, "q", 11)
        trace.append((q >> 8, q & 255))
    assert trace[0] == trace[44] == (1, 1)
    assert trace[13] == (2, 128)
    assert trace[27] == (4, 1)
    assert trace[29] == (6, 0xFE)
    assert trace[42:44] == [(7, 127), (0, 127)]
    assert len(set(trace[:44])) == 44
    for reset in (0, 1):
        ((_, d),) = evaluate(g, [{**word("q", 11, 0x734), "run": 0, "reset": reset}])
        assert number(d, "q", 11) == (0 if reset else 0x734)


@pytest.mark.skipif(
    not shutil.which("iverilog"),
    reason="Icarus Verilog is optional for this cross-check",
)
@pytest.mark.parametrize("style", ["priority", "parallel"])
def test_rtl_oracle(tmp_path, style):
    p = tmp_path / "dut.sv"
    p.write_text("""module dut(input [3:0] a,b, input [1:0] op, output logic [7:0] y);
    always_comb case(op)
        0: y=a*b;
        1: y={a,b}>>a[2:0];
        2: y=(a==b) ? {b,b} : ({a,b} + a);
        3: y=((a^b) < (a|b)) ? ({a,b}-1'b1) : 8'h01;
    endcase
    endmodule""")
    g = read_design(p, "dut", case_style=style, adder="prefix")
    out = tmp_path / "sim"
    out.mkdir()
    vecs = reference(p, "dut", g.ports, out, 1024)
    data = evaluate(g, [dict(zip(g.inputs, map(int, a), strict=True)) for a, _ in vecs])
    for (_, b), (y, _) in zip(vecs, data, strict=True):
        assert "".join(map(str, y.values())) == b


@pytest.mark.parametrize(
    "program,n,writes",
    [
        ("pulse", 405, [(70, 165), (237, 182), (404, 199)]),
        ("fib", 609, [(138, 13), (373, 21), (608, 34)]),
    ],
)
def test_saved_serv_trace(program, n, writes):
    import json
    from hashlib import sha256

    from examples.frontend.serv_trace.generate import switch_samples

    root = ROOT / "examples" / "frontend" / "serv_trace" / program
    meta = json.loads((root / "summary.json").read_text())
    rows = json.loads((root / "edges.json").read_text())
    assert meta["edges_sha256"] == sha256((root / "edges.csv").read_bytes()).hexdigest()
    assert n == len(rows) == meta["rising_edges"]
    assert len(meta["q_order"]) == 149 and rows[0]["q_before"] == "0" * 149
    assert all(a["q_after"] == b["q_before"] for a, b in itertools.pairwise(rows))
    assert [
        (r["edge"], r["before"]["o_dbus_dat"])
        for r in rows
        if r["inputs"]["i_dbus_ack"]
    ] == writes
    vectors = list(switch_samples(rows, meta))
    assert len(vectors) == 3 * n
    for row, (low, pre), (high, post), (fall, held) in zip(
        rows, vectors[::3], vectors[1::3], vectors[2::3], strict=True
    ):
        assert low == fall == row["input_bits"] + "0"
        assert high == row["input_bits"] + "1"
        assert pre == row["before_bits"] and post == held == row["expected_bits"]
        assert len(high) == 105 and len(held) == 197


def test_priority_casez(tmp_path):
    g = compile_text(
        tmp_path,
        """
        module dut(input [3:0] a,output logic [2:0] y);
          always_comb casez(a)
            4'b1???: y=4;
            4'b?1??: y=3;
            4'b??1?: y=2;
            4'b???1: y=1;
            default: y=0;
          endcase
        endmodule
    """,
        case_style="parallel",
    )
    out = evaluate(g, [word("a", 4, i) for i in range(16)])
    assert [number(row, "y", 3) for row, _ in out] == [
        i.bit_length() for i in range(16)
    ]
