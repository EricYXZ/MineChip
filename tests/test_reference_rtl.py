"""Source-only reference semantics and independent RedProof cross-checks."""

from __future__ import annotations

import json
from itertools import product
from pathlib import Path
import shutil
import subprocess

import pytest

from rededa import gold, reference_rtl, reference_rtl_native

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def source(tmp_path, body):
    path = tmp_path / "dut.sv"
    path.write_text(body, encoding="utf-8")
    return path


@pytest.fixture(params=[reference_rtl, reference_rtl_native], ids=["slang", "native"])
def decode(request):
    def compile_source(path, top="dut", **kwargs):
        module = request.param.compile_module(path, top, **kwargs)
        return gold.decode(module, module["netnames"])

    return compile_source


def simulate(ref, *, unknown=0, **words):
    """Independent two-valued evaluator for small hand-written oracles."""
    wires = {"0": 0, "1": 1, "x": unknown}

    def split(name):
        if name.endswith("]"):
            bus, bit = name[:-1].rsplit("[", 1)
            return bus, int(bit)
        return name, 0

    for name, pin in {**ref.inputs, **ref.state}.items():
        bus, bit = split(name)
        wires[pin] = (words[bus] >> bit) & 1
    for pin, op, args in ref.gates:
        if op == "MUX":
            wires[pin] = wires[args[wires[args[2]]]]
        elif op == "NOT":
            wires[pin] = wires[args[0]] ^ 1
        else:
            a, b = map(wires.__getitem__, args)
            wires[pin] = {"AND": a & b, "OR": a | b, "XOR": a ^ b}[op]

    def join(group):
        values = {}
        for name, pin in group.items():
            bus, bit = split(name)
            values[bus] = values.get(bus, 0) | wires[pin] << bit
        return values

    return join(ref.outputs), join(ref.next_state)


def graph(g):
    states = set(g.state_bits.values())
    return {
        "inputs": g.inputs,
        "outputs": g.outputs,
        "state": g.state_bits,
        "next": g.next_bits,
        "clock": g.clock,
        "nodes": {
            k: ("STATE" if k in states else "IN", []) if op == "IN" else (op, list(inputs))
            for k, (op, inputs) in g.nodes.items()
        },
    }


def no_tools(monkeypatch):
    def blocked(*a, **kw):
        pytest.fail(f"unexpected external program {a!r}")

    monkeypatch.setattr(shutil, "which", lambda *a, **kw: None)
    monkeypatch.setattr(subprocess, "run", blocked)
    monkeypatch.setattr(subprocess, "Popen", blocked)


def test_reference_uses_no_synthesis_function_or_external_program(tmp_path, monkeypatch, decode):
    from rededa import frontend, rtl

    no_tools(monkeypatch)
    monkeypatch.setattr(frontend, "elaborate", lambda *a, **kw: pytest.fail("used synthesizer"))
    monkeypatch.setattr(rtl, "read_design", lambda *a, **kw: pytest.fail("used RTL graph"))
    ref = decode(EXAMPLES / "full_adder.sv", "full_adder")
    for a, b, c in product(range(2), repeat=3):
        out, nxt = simulate(ref, a=a, b=b, cin=c)
        assert out == {"sum": (a + b + c) % 2, "cout": (a + b + c) // 2}
        assert nxt == {}


def test_arithmetic_sign_extension_and_shift_widths(tmp_path, decode):
    ref = decode(
        source(
            tmp_path,
            """
        module dut(input signed [3:0] a,b, output signed [7:0] p, wide,
                   output signed [3:0] shift, output [3:0] flags);
          assign p = a*b;
          assign wide = a+b;
          assign shift = a >>> b[1:0];
          assign flags = {a<=b,a<b,a>b,a>=b};
        endmodule
    """,
        )
    )
    for a, b in product(range(-8, 8), repeat=2):
        out, _ = simulate(ref, a=a, b=b)
        assert out["p"] == (a * b) & 255
        assert out["wide"] == (a + b) & 255
        assert out["shift"] == (a >> (b & 3)) & 15
        assert out["flags"] == ((a <= b) << 3 | (a < b) << 2 | (a > b) << 1 | (a >= b))


def test_reductions_division_and_wide_constant(tmp_path, decode):
    ref = decode(
        source(
            tmp_path,
            """
        module dut #(parameter [95:0] V=96'h800000000000000000000001)
          (input [5:0] a, output [5:0] q,r,flags, output [95:0] mask);
          assign q = a/6'd10;
          assign r = a%6'd10;
          assign flags = {&a, ~&a, |a, ~|a, ^a, ~^a};
          assign mask = V ^ {16{a}};
        endmodule
    """,
        )
    )
    for a in range(64):
        out, _ = simulate(ref, a=a)
        assert (out["q"], out["r"]) == divmod(a, 10)
        parity = a.bit_count() % 2
        expected = (a == 63, a != 63, a > 0, a == 0, parity, 1 - parity)
        assert out["flags"] == sum(int(v) << (5 - i) for i, v in enumerate(expected))
        assert out["mask"] == (1 << 95 | 1) ^ sum(a << (6 * j) for j in range(16))


def test_multifile_macros_generate_and_old_q(tmp_path, decode):
    inc = tmp_path / "include"
    inc.mkdir()
    (inc / "offset.svh").write_text("`define OFFSET 2'd1\n")
    leaf = tmp_path / "leaf.sv"
    leaf.write_text("""
        `include "offset.svh"
        module leaf(input clk,en,input [1:0] d,output logic [1:0] q);
          always_ff @(posedge clk) begin
            if(en) q <= d + `OFFSET;
            if(en && d[0]) q[0] <= q[1];
          end
        endmodule
    """)
    top = source(
        tmp_path,
        """
        module dut #(parameter N=1)(input clk,en,input [N*2-1:0] x, output [N*2-1:0] y);
          for(genvar i=0; i<N; i=i+1) begin: lanes
            `ifdef WITH_LEAF
              leaf u(.clk(clk),.en(en),.d(x[i*2+:2]),.q(y[i*2+:2]));
            `else
              assign y[i*2+:2] = 0;
            `endif
          end
        endmodule
    """,
    )
    kwargs = dict(parameters={"N": 4}, defines=["WITH_LEAF"], include_dirs=[inc])
    ref = decode([leaf, top], **kwargs)
    assert ref.clock == "clk" and len(ref.state) == 8
    state = {f"lanes[{j}].u.q": 3 - j for j in range(4)}
    out, hold = simulate(ref, x=0b11100100, en=0, **state)
    assert hold == state and out["y"] == 0b00011011
    _, step = simulate(ref, x=0b11100100, en=1, **state)
    assert step == {"lanes[0].u.q": 1, "lanes[1].u.q": 3, "lanes[2].u.q": 3, "lanes[3].u.q": 0}


def test_static_loop_compound_assignments_and_priority(tmp_path, decode):
    ref = decode(
        source(
            tmp_path,
            """
        module dut(input clk, input [1:0] op, input [3:0] d,
                   output logic [3:0] q,r,y);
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
            if (op[0]) begin q <= y; r <= q; end
            if (op[1]) q <= r;
          end
        endmodule
    """,
        )
    )
    for op in range(4):
        out, nxt = simulate(ref, op=op, d=12, q=5, r=7)
        value = (8, 4, 4, 12)[op]
        assert out["y"] == value
        assert nxt == {"q": 7 if op & 2 else value if op & 1 else 5, "r": 5 if op & 1 else 7}


def test_reversed_packed_range_and_dynamic_part(tmp_path, decode):
    ref = decode(
        source(
            tmp_path,
            """
        module dut(input [0:7] a,input [2:0] i,output [2:0] y,z);
          assign y = i<=5 ? a[i+:3] : 3'b0;
          assign z = i>=2 ? a[i-:3] : 3'b0;
        endmodule
    """,
        )
    )
    assert list(ref.inputs)[:8] == [f"a[{j}]" for j in reversed(range(8))]
    for i, unknown in product(range(8), range(2)):
        value = 0x96
        out, _ = simulate(ref, a=value, i=i, unknown=unknown)
        expect = lambda j: sum(((value >> (j + k)) & 1) << (2 - k) for k in range(3))
        assert out == {"y": expect(i) if i <= 5 else 0, "z": expect(i - 2) if i >= 2 else 0}


def test_memory_dynamic_write_uses_old_state_and_guard(tmp_path, decode):
    ref = decode(
        source(
            tmp_path,
            """
        module dut(input clk,we,input [1:0] wr,rd,input [2:0] d,output [2:0] y);
           reg [2:0] mem[0:2];
           assign y=rd<3 ? mem[rd] : 3'b0;
           always @(posedge clk) if (we && wr<3) mem[wr]<=d;
        endmodule
    """,
        )
    )
    state = {f"mem[{j}]": j + 2 for j in range(3)}
    for wr, rd, we, unknown in product(range(4), range(4), range(2), range(2)):
        out, nxt = simulate(ref, wr=wr, rd=rd, we=we, d=7, unknown=unknown, **state)
        assert out["y"] == (rd + 2 if rd < 3 else 0)
        expected = state.copy()
        if we and wr < 3:
            expected[f"mem[{wr}]"] = 7
        assert nxt == expected


@pytest.mark.parametrize(
    "body,reason",
    [
        ("always @(negedge clk) q<=d;", "positive edge"),
        ("always @(posedge clk or posedge d) q<=d;", "event control"),
        ("always @(posedge (clk & d)) q<=d;", "scalar clock"),
        ("always @(posedge clk) q<=clk;", "clock used as data"),
        ("always_comb if(d) q=1;", "latch"),
        ("always_comb q=~q;", "cycle"),
        ("initial q=1;", "initial"),
        ("always_comb q=d?1'bx:1'b0;", "X/Z"),
        ("always_comb begin for(int i=0;i<d;i++) q=i[0]; end", "static integer"),
    ],
)
def test_unsupported_or_unsafe_rtl_never_passes(tmp_path, body, reason, decode):
    path = source(tmp_path, f"module dut(input clk,d,output logic q); {body} endmodule")
    with pytest.raises(ValueError, match=reason):
        decode(path)


@pytest.mark.parametrize("name", ["hex_font16", "display64"])
@pytest.mark.parametrize("engine", ["redproof", "redproof-native"])
def test_independent_rom_inference_and_image_equivalence(tmp_path, monkeypatch, name, engine):
    from rededa import rom

    no_tools(monkeypatch)
    root = EXAMPLES / "memory/rom"
    image = root / ("display64.hex" if name == "display64" else "hex_font16.mem")
    table = rom.infer(root / (name + ".sv"), name, proof_engine=engine)
    assert table.words == tuple(rom.read_mem(image, 32 if name == "display64" else 8))


@pytest.mark.parametrize(
    "body,reason",
    [
        ("(input a,b,output q); assign q=a|b;", "one input bus"),
        ("(input a,output reg q); always @(posedge a) q<=~q;", "stateless"),
        ("(input [199:0] a,output q); assign q=^a;", "address width"),
        ("(input [7:0] a,output [64:0] q); assign q={65{^a}};", "table exceeds"),
        ("(input [1:0] a,output y); reg [31:0] mem[0:4095]; assign y=mem[a][0];", "memory exceeds"),
    ],
)
@pytest.mark.parametrize("engine", ["redproof", "redproof-native"])
def test_native_rom_rejects_unbounded_or_stateful_input(
    tmp_path, monkeypatch, body, reason, engine
):
    from rededa import rom

    no_tools(monkeypatch)
    path = source(tmp_path, "module dut" + body + " endmodule")
    with pytest.raises(ValueError, match=reason):
        rom.infer(path, "dut", proof_engine=engine)


@pytest.mark.parametrize("kind", ["rom", "sram"])
@pytest.mark.parametrize("engine", ["redproof", "redproof-native"])
def test_native_array_proof_and_signoff_need_no_executables(tmp_path, monkeypatch, kind, engine):
    from rededa import closure, rom, sram

    no_tools(monkeypatch)
    if kind == "rom":
        rom.build_rtl(
            EXAMPLES / "memory/rom/hex_font16.sv",
            "hex_font16",
            tmp_path,
            display=False,
            proof_engine=engine,
        )
    else:
        frontend = "native" if engine == "redproof-native" else "slang"
        sram.build(4, 4, tmp_path, display=False, proof_engine=engine, frontend=frontend)
    signed = closure.certify(tmp_path)
    assert signed["status"] == "LAYOUT_PROVED"
    assert signed["formal"]["checked_bits"] == (8 if kind == "rom" else 20)
    assert not (tmp_path / "formal/gold.ys").exists()


@pytest.mark.parametrize("frontend", ["native", "slang"])
def test_mixed_signedness_does_not_leak_into_unsigned_context(tmp_path, frontend):
    from rededa import redproof, rtl

    path = source(
        tmp_path,
        """
        module dut(input [2:0] a, input signed [3:0] b, output [4:0] y,z,w,v,m);
          assign y=a+b;
          assign z=b;
          assign w=(a+b)>>>1;
          assign v=a[0]?a:b;
          assign m=b>>>1;
        endmodule
    """,
    )
    # Cover the direct sign extension, the unsigned mixed expression,
    # its logical shift, and a shift whose left operand remains signed.
    compiler = reference_rtl if frontend == "native" else reference_rtl_native
    module = compiler.compile_module(path, "dut")
    ref = gold.decode(module, ())
    for a, b in product(range(8), range(16)):
        sb = b - 16 if b & 8 else b
        out, _ = simulate(ref, a=a, b=b)
        assert out == {
            "y": a + b,
            "z": sb & 31,
            "w": (a + b) >> 1,
            "v": a if a & 1 else b,
            "m": (sb >> 1) & 31,
        }
    g = rtl.read_design(path, "dut", frontend=frontend)
    result = redproof.prove(module, graph(g), tmp_path / "mixed", top="dut")
    assert result["status"] == "PROVED", result.get("reason", result)


@pytest.mark.parametrize(
    "top,width", [("serv_falling", 4), ("serv_falling", 1), ("serv_falling_compact", 4)]
)
@pytest.mark.parametrize(
    "compiler,frontend",
    [(reference_rtl, "slang"), (reference_rtl_native, "slang"), (reference_rtl_native, "native")],
    ids=["slang-reference", "independent-parser", "all-native"],
)
def test_serv_reference_and_firmware_board_all_state(
    tmp_path, monkeypatch, top, width, compiler, frontend
):
    from rededa import redproof, rtl

    no_tools(monkeypatch)
    manifest = json.loads((EXAMPLES / "frontend/evidence/serv-source.json").read_bytes())
    paths = [EXAMPLES / "serv" / name for name in manifest["source_sha256"]]
    paths.append(EXAMPLES / "falling" / (top + ".sv"))
    assert len(paths) == 18
    args = {"parameters": {"W": width}}
    # Build the reference before any synthesis graph or state list exists.
    module = compiler.compile_module(paths, top, **args)
    g = rtl.read_design(paths, top, frontend=frontend, case_style="parallel", **args)
    model = graph(g)
    ref = gold.decode(module, g.state_bits.keys())
    assert len(ref.inputs) == 8 and len(ref.outputs) == 24 and len(ref.state) > 200
    result = redproof.prove(module, model, tmp_path, top=top, timeout_ms=30000)
    assert result["status"] == "PROVED", result.get("reason", result)
    assert result["checked_bits"] == 24 + len(g.state_bits)
    replay = redproof.replay(module, model, tmp_path, top=top, timeout_ms=30000)
    assert replay["status"] == "PROVED"
