"""Reference tests use handwritten implementation graphs, never the RTL mapper."""

from functools import partial
import json
import shutil
from pathlib import Path

import pytest

from rededa.formal import prove as prove_with_engine

# These historical checks explicitly replay SMT2 with Z3 and inject Yosys failures.
prove = partial(prove_with_engine, proof_engine="yosys-z3")

z3 = pytest.importorskip("z3")
requires_yosys = pytest.mark.skipif(
    not shutil.which("yosys"), reason="formal reference needs local Yosys"
)
ROOT = Path(__file__).resolve().parents[1]


class Model:
    def __init__(self, clock=None):
        self.rows = {
            "nodes": {},
            "inputs": {},
            "outputs": {},
            "next": {},
            "state": {},
            "clock": clock,
        }

    def gate(self, op, *args):
        i = len(self.rows["nodes"]) + 1
        self.rows["nodes"][i] = (op, list(args))
        return i

    def primary(self, name):
        i = self.gate("IN")
        self.rows["inputs"][name] = i
        return i

    def register(self, name):
        i = self.gate("STATE")
        self.rows["state"][name] = i
        return i

    def output(self, name, lit):
        self.rows["outputs"][name] = lit


def source(tmp_path, body):
    path = tmp_path / "design.sv"
    path.write_text(body, encoding="utf8")
    return path


def replay(file):
    solver = z3.Solver()
    solver.from_file(str(file))
    return solver.check()


def identity():
    m = Model()
    m.output("y", m.primary("a"))
    return m


@requires_yosys
def test_ripple64_against_word_adder_and_wrong_carry(tmp_path):
    src = source(
        tmp_path,
        """module dut #(parameter W=4)(input [W-1:0] a,b,input cin,
                                output [W:0] y);
                      assign y=a+b+cin; endmodule""",
    )
    m = Model()
    c = m.primary("cin")
    for i in range(64):
        a = m.primary(f"a[{i}]")
        b = m.primary(f"b[{i}]")
        gen = m.gate("NAND", a, b)
        p = m.gate("NOR", m.gate("NOR", a, b), -gen)
        m.output(f"y[{i}]", -m.gate("XNOR", c, p))
        c = m.gate("OR", -gen, m.gate("AND", p, c))
    m.output("y[64]", c)
    dst = tmp_path / "signoff"
    r = prove(src, "dut", m.rows, dst, parameters={"W": 64})
    assert r["status"] == "PROVED", r
    assert r["symbolic_variables"] == 129
    assert len(r["partitions"]) == 9
    assert replay(dst / "proof.smt2") == z3.unsat
    # A failure only in the final partition must not inherit the previous pass.
    m.output("y[64]", -c)
    bad = prove(src, "dut", m.rows, dst, parameters={"W": 64})
    assert bad["status"] == "COUNTEREXAMPLE"
    assert bad["counterexample"]["mismatches"][0]["name"] == "y[64]"
    assert replay(dst / "counterexample.smt2") == z3.sat
    assert len(bad["partitions"]) == 9
    assert bad["physical_graph_sha256"] != r["physical_graph_sha256"]


@requires_yosys
def test_unique_counterexample_and_trace_after_json_roundtrip(tmp_path):
    # The faulty wire disagrees for just 1 word out of 2**40.
    src = source(
        tmp_path,
        "module dut(input [39:0] a,output y);assign y=(a==40'h8acc0ffd03);endmodule",
    )
    m = Model()
    for i in range(40):
        m.primary(f"a[{i}]")
    y = m.gate("FALSE")
    m.output("y", y)
    m.rows["positions"] = {y: [2, 81, -7]}
    out = tmp_path / "check"
    r = prove(src, "dut", json.loads(json.dumps(m.rows)), out)
    assert r["status"] == "COUNTEREXAMPLE", r
    cex = r["counterexample"]
    assert sum(cex["inputs"][f"a[{j}]"] << j for j in range(40)) == 0x8ACC0FFD03
    assert cex["trace"]["nodes"][0]["position"] == [2, 81, -7]
    assert cex["rtl"]["outputs"] == {"y": 1}
    assert cex["physical"]["outputs"] == {"y": 0}
    assert replay(out / "proof.smt2") == z3.sat
    assert json.loads((out / "counterexample.json").read_text()) == cex


@requires_yosys
def test_next_state_mismatch_unreachable_from_zero(tmp_path):
    # For every trace from zero q stays zero. A simulation restricted to such
    # traces would miss the faulty feedback arc when q=1.
    src = source(
        tmp_path,
        "module dut(input clk,en,output logic q);always_ff @(posedge clk) q<=q&en;endmodule",
    )
    m = Model("clk")
    en = m.primary("en")
    q = m.register("q")
    m.output("q", q)
    m.rows["next"]["q"] = m.gate("AND", q, en)
    out = tmp_path / "check"
    assert prove(src, "dut", m.rows, out)["status"] == "PROVED"
    m.rows["next"]["q"] = m.gate("FALSE")
    bad = prove(src, "dut", m.rows, out)
    assert bad["status"] == "COUNTEREXAMPLE", bad
    cex = bad["counterexample"]
    assert cex["state"] == {"q": 1}
    assert cex["inputs"] == {"en": 1}
    assert cex["mismatches"][0]["endpoint"] == "next_state"
    assert cex["rtl"]["outputs"] == cex["physical"]["outputs"]
    assert replay(out / "counterexample.smt2") == z3.sat


@requires_yosys
def test_counter_state_induction(tmp_path):
    m = Model("clk")
    rst, en = m.primary("reset"), m.primary("en")
    q0, q1 = m.register("q[0]"), m.register("q[1]")
    m.output("q[0]", q0)
    m.output("q[1]", q1)
    m.rows["next"]["q[0]"] = m.gate("AND", -rst, m.gate("XOR", q0, en))
    m.rows["next"]["q[1]"] = m.gate(
        "AND", -rst, m.gate("XOR", q1, m.gate("AND", q0, en))
    )
    r = prove(ROOT / "examples/counter.sv", "counter", m.rows, tmp_path / "good")
    assert r["status"] == "PROVED", r
    assert r["state_bits"] == 2 and r["checked_bits"] == 4
    assert r["scope"] == "single_clock_induction"
    assert replay(tmp_path / "good" / "proof.smt2") == z3.unsat
    m.rows["outputs"]["q[0]"] = q1
    bad = prove(ROOT / "examples/counter.sv", "counter", m.rows, tmp_path / "bad")
    assert bad["status"] == "COUNTEREXAMPLE"
    assert bad["counterexample"]["mismatches"][0]["name"] == "q[0]"


@requires_yosys
def test_multifile_internal_register_aliases_and_parameters(tmp_path):
    hdr = tmp_path / "headers"
    hdr.mkdir()
    (hdr / "op.vh").write_text("\x60define NEXT(in) (~in)\n")
    xa = tmp_path / "stage.sv"
    xa.write_text("""\x60include "op.vh"
module stage #(parameter W=2)(input clk,input [W-1:0] d,output logic [W-1:0] q);
  always_ff @(posedge clk) q<=\x60NEXT(d);
endmodule""")
    xb = source(
        tmp_path,
        """module dut #(parameter W=2)(input clk,input [W-1:0] a,output [W-1:0] y);
\x60ifdef PIPE
    stage #(.W(W)) u0(.clk(clk),.d(a),.q(y));
\x60else
    assign y=a;
\x60endif
endmodule""",
    )
    m = Model("clk")
    for i in range(8):
        q = m.register(f"u0.q[{i}]")
        m.output(f"y[{i}]", q)
        m.rows["next"][f"u0.q[{i}]"] = -m.primary(f"a[{i}]")
    r = prove(
        [xa, xb],
        "dut",
        m.rows,
        tmp_path / "proof",
        parameters={"W": 8},
        include_dirs=[hdr],
        defines=["PIPE"],
    )
    assert r["status"] == "PROVED", r
    assert r["state_bits"] == 8


@requires_yosys
def test_generated_register_memory_and_mux(tmp_path):
    src = source(
        tmp_path,
        """module dut(input clk,wr,input [1:0] addr,input [3:0] d,output [3:0] y);
      logic [3:0] mem[0:3];
      always_ff @(posedge clk) if(wr) mem[addr]<=d;
      assign y=mem[addr];
      endmodule""",
    )
    m = Model("clk")
    wr = m.primary("wr")
    addr = [m.primary(f"addr[{i}]") for i in range(2)]
    selects = [
        m.gate("AND", *[a if k >> j & 1 else -a for j, a in enumerate(addr)])
        for k in range(4)
    ]
    for i in range(4):
        d = m.primary(f"d[{i}]")
        q = [m.register(f"mem[{j}][{i}]") for j in range(4)]
        for j, r in enumerate(q):
            m.rows["next"][f"mem[{j}][{i}]"] = m.gate(
                "MUX", r, d, m.gate("AND", wr, selects[j])
            )
        m.output(
            f"y[{i}]",
            m.gate(
                "OR", *(m.gate("AND", r, s) for r, s in zip(q, selects, strict=True))
            ),
        )
    r = prove(src, "dut", m.rows, tmp_path / "proof")
    assert r["status"] == "PROVED", r
    assert r["checked_bits"] == 20 and r["state_bits"] == 16


@requires_yosys
@pytest.mark.parametrize(
    "rtl,reason",
    [
        ("always_ff @(negedge clk) q<=a;", "unsupported RTL cell"),
        ("always_ff @(posedge clk) q<=clk&a;", "clock used as data"),
        ("always_ff @(posedge (clk&a)) q<=a;", "primary clock"),
        (
            "always_ff @(posedge clk or negedge a) if(!a) q<=0;else q<=1;",
            "unsupported RTL cell",
        ),
        ("initial q=0;always_ff @(posedge clk) q<=a;", "initialization"),
    ],
)
def test_unsupported_sequential_semantics_never_pass(tmp_path, rtl, reason):
    src = source(tmp_path, f"module dut(input clk,a,output logic q);{rtl} endmodule")
    m = Model("clk")
    m.output("q", m.register("q"))
    m.rows["next"]["q"] = m.primary("a")
    r = prove(src, "dut", m.rows, tmp_path / "proof")
    assert r["status"] == "UNKNOWN" and reason in r["reason"], r


@requires_yosys
def test_undefined_or_conditional_z_not_coerced_to_zero(tmp_path):
    src = source(
        tmp_path, "module dut(input a,output y);assign y=a ? 1'bx:1'b0;endmodule"
    )
    m = identity()
    r = prove(src, "dut", m.rows, tmp_path / "proof")
    assert r["status"] == "UNKNOWN" and "X/Z" in r["reason"], r


@requires_yosys
def test_wrong_clock_name_and_incomplete_correspondence(tmp_path):
    src = source(
        tmp_path,
        "module dut(input clk,a,output logic q);always_ff @(posedge clk) q<=a;endmodule",
    )
    m = Model("bad_clk")
    m.output("q", m.register("q"))
    m.rows["next"]["q"] = m.primary("a")
    r = prove(src, "dut", m.rows, tmp_path / "proof")
    assert r["status"] == "UNKNOWN" and "clock mismatch" in r["reason"]
    m.rows["clock"] = "clk"
    m.rows["state"]["bad"] = m.rows["state"].pop("q")
    m.rows["next"]["bad"] = m.rows["next"].pop("q")
    r = prove(src, "dut", m.rows, tmp_path / "proof")
    assert r["status"] == "UNKNOWN" and "no RTL DFF" in r["reason"]


@requires_yosys
def test_unavailable_tool_and_timeout_cannot_leave_success(tmp_path, monkeypatch):
    src = source(tmp_path, "module dut(input a,output y);assign y=a;endmodule")
    out = tmp_path / "proof"
    p = identity().rows
    assert prove(src, "dut", p, out)["status"] == "PROVED"
    assert prove(src, "dut", p, out, timeout_ms=0)["status"] == "UNKNOWN"
    assert not (out / "proof.smt2").exists()
    monkeypatch.setattr(shutil, "which", lambda _: None)
    r = prove(src, "dut", p, out)
    assert r["status"] == "UNKNOWN" and "unavailable" in r["reason"]
    assert json.loads((out / "equivalence.json").read_text()) == r


@pytest.mark.parametrize(
    "rows",
    [
        {"nodes": []},
        {"nodes": {1: ["BUF", [1]]}, "outputs": {"y": 1}},
        {"nodes": {1: ["OR", []]}, "outputs": {"y": 1}},
        {"nodes": {1: ["BUF", [2]]}, "outputs": {"y": 1}},
        {"nodes": {1: ["IN", []]}, "inputs": {"a": 1, "b": 1}, "outputs": {"y": 1}},
        {"nodes": {1: ["IN", []]}, "inputs": {"a": 1}, "outputs": {}},
        {"nodes": {1: ["IN", []]}, "inputs": {"a": 1}, "outputs": {"y": True}},
        {"nodes": {1: ["ALIEN", []]}, "outputs": {"y": 1}},
        {
            "nodes": {1: ["STATE", []]},
            "state": {"q": 1},
            "outputs": {"y": 1},
            "clock": "clk",
        },
    ],
)
def test_malformed_dag_rejected_before_solver(tmp_path, rows):
    r = prove(tmp_path / "not-read.sv", "dut", rows, tmp_path / "proof")
    assert r["status"] == "UNKNOWN" and "reason" in r
    assert "FileNotFoundError" not in r["reason"]


@requires_yosys
def test_constants_aliases_and_dead_state(tmp_path):
    src = source(
        tmp_path,
        """module dut(input clk, input [3:0] a, output [4:0] y);
       logic unused, keep;
       always_ff @(posedge clk) begin
          unused <= a[3];
          keep <= a[1];
       end
       assign y={1'b0,keep,a[2],1'b1,keep};
    endmodule""",
    )
    m = Model("clk")
    bits = [m.primary(f"a[{j}]") for j in range(4)]
    m.rows["next"]["keep"] = bits[1]
    q = m.register("keep")
    one = m.gate("TRUE")
    for j, pin in enumerate([q, one, bits[2], q, -one]):
        m.output(f"y[{j}]", pin)
    r = prove(src, "dut", m.rows, tmp_path / "good")
    assert r["status"] == "PROVED", r
    assert r["checked_bits"] == 6 and r["state_bits"] == 1
    m.output("y[4]", one)
    r = prove(src, "dut", m.rows, tmp_path / "bad")
    assert r["status"] == "COUNTEREXAMPLE", r
    assert r["counterexample"]["mismatches"][0]["name"] == "y[4]"


def test_anonymous_generate_matching_requires_unique_bit():
    from rededa.gold import decode

    m = {
        "ports": {
            "clk": {"direction": "input", "bits": [2]},
            "d": {"direction": "input", "bits": [3]},
            "q": {"direction": "output", "bits": [4]},
        },
        "netnames": {"u.genblk1.pipe.reg": {"bits": [4]}},
        "cells": {
            "f": {"type": "$_DFF_P_", "connections": {"C": [2], "D": [3], "Q": [4]}}
        },
    }
    g = decode(m, ["u.pipe.reg"])
    assert g.alias_matches == {"u.pipe.reg": "u.genblk1.pipe.reg"}
    m["netnames"]["u.genblk2.pipe.reg"] = {"bits": [5]}
    m["cells"]["g"] = {
        "type": "$_DFF_P_",
        "connections": {"C": [2], "D": [4], "Q": [5]},
    }
    with pytest.raises(ValueError, match="ambiguous"):
        decode(m, ["u.pipe.reg", "u.genblk2.pipe.reg"])
    exact = decode(m, ["u.genblk1.pipe.reg", "u.genblk2.pipe.reg"])
    assert len(exact.state) == 2 and not exact.alias_matches


def test_reference_stages_only_literal_readmem_assets(tmp_path):
    import hashlib

    from rededa.gold import _stage_sources

    (tmp_path / "data").mkdir()
    mem = tmp_path / "data" / "init.memb"
    mem.write_bytes(b"0\n1\n")
    (tmp_path / "private.mem").write_text("This file is unrelated.")
    src = source(
        tmp_path,
        """// $readmemh("missing.hex", m);
        /* $readmemb("private.mem", m); */
        module dut(input a,output y);
            localparam NOTE = "$readmemh";
            reg m[0:1];
            initial $readmemb ( "data/init.memb", m );
            assign y=m[a];
        endmodule
        """,
    )
    out = tmp_path / "formal"
    out.mkdir()
    _, digest = _stage_sources(src, out, (), ())
    manifest = json.loads((out / "gold.assets.json").read_text())
    assert len(manifest) == 1
    row = manifest[0]
    assert row["literal"] == "data/init.memb"
    assert row["sha256"] == hashlib.sha256(mem.read_bytes()).hexdigest()
    assert (out / row["file"]).read_bytes() == mem.read_bytes()
    assert row["file"] in (out / "gold.sv").read_text()
    assert not list(out.glob("*.mem"))
    mem.write_bytes(b"1\n0\n")
    assert digest != _stage_sources(src, out, (), ())[1]


@pytest.mark.parametrize(
    "argument",
    [
        '"../elsewhere.hex"',
        '"D:/secret.mem"',
        '"/tmp/other.mem"',
        '"image.txt"',
        "VARIABLE",
    ],
)
def test_reference_refuses_nonlocal_or_dynamic_image_files(tmp_path, argument):
    from rededa.gold import _stage_sources

    src = source(tmp_path, f"module dut; initial $readmemh({argument}, m); endmodule")
    with pytest.raises(ValueError, match="readmem"):
        _stage_sources(src, tmp_path, (), ())


def test_reference_rejects_image_link_escape(tmp_path):
    from rededa.gold import _stage_sources

    project = tmp_path / "rtl"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "words.mem").write_text("0 1")
    linked = project / "data"
    try:
        linked.symlink_to(outside, target_is_directory=True)
    except OSError:
        # A Windows junction exercises the same canonicalization when
        # unprivileged directory symlinks are disabled.
        winapi = pytest.importorskip("_winapi")
        winapi.CreateJunction(str(outside), str(linked))
    src = source(
        project, 'module dut; initial $readmemh("data/words.mem", mem); endmodule'
    )
    with pytest.raises(ValueError, match="outside"):
        _stage_sources(src, tmp_path, (), ())


def test_reference_limits_readmem_file_size_before_copy(tmp_path):
    from rededa.gold import _stage_sources

    src = source(tmp_path, 'module dut; initial $readmemh("large.mem", mem); endmodule')
    with (tmp_path / "large.mem").open("wb") as fp:
        fp.truncate(4 * 1024**2 + 1)
    with pytest.raises(ValueError, match="oversize"):
        _stage_sources(src, tmp_path, (), ())
    assert not list(tmp_path.glob("gold_mem*"))


@requires_yosys
def test_changing_readmem_changes_proof_even_with_unchanged_source(tmp_path):
    src = source(
        tmp_path,
        """module dut(input a,output y);
           reg m[0:1]; initial $readmemb("contents.mem",m);
           assign y=m[a];
           endmodule""",
    )
    data = tmp_path / "contents.mem"
    data.write_text("0 1")
    ok = prove(src, "dut", identity().rows, tmp_path / "before")
    assert ok["status"] == "PROVED", ok
    data.write_text("0 0")
    changed = prove(src, "dut", identity().rows, tmp_path / "after")
    assert changed["status"] == "COUNTEREXAMPLE", changed
    assert changed["counterexample"]["inputs"] == {"a": 1}
    assert changed["rtl_sha256"] != ok["rtl_sha256"]
