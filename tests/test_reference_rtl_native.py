"""The native source verifier must also work without installed Python packages."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

from rededa import gold, reference_rtl_native as reference
from rededa import reference_rtl_parse as sv

ROOT = Path(__file__).resolve().parents[1]


def test_isolated_serv_proof_with_no_site_packages(tmp_path):
    # Fresh interpreter. Even an accidental import hidden by pytest's module
    # cache, or a successful subprocess fallback, must fail this test.
    code = r"""
import json
import sys
from pathlib import Path

def forbid(event, args):
    if event in ("subprocess.Popen","os.system"):
        raise AssertionError("external command in native proof")
sys.addaudithook(forbid)
root, out = map(Path, sys.argv[1:])
sys.path.insert(0, str(root / "src"))
from rededa import rtl,formal,redproof

manifest=json.loads((root/"examples/frontend/evidence/serv-source.json").read_bytes())
files=[root/"examples/serv"/name for name in manifest["source_sha256"]]
top="serv_falling_compact"
files.append(root/"examples/falling"/(top+".sv"))
g=rtl.read_design(files,top,frontend="native",case_style="parallel",parameters={"W":4})
states=set(g.state_bits.values())
model={
 "inputs":g.inputs,"outputs":g.outputs,"state":g.state_bits,"next":g.next_bits,
 "clock":g.clock,"nodes":{
    k:("STATE" if k in states else "IN",[]) if op=="IN" else (op,list(args))
    for k,(op,args) in g.nodes.items()
 }
}
r=formal.prove(files,top,model,out,parameters={"W":4},proof_engine="redproof-native")
assert r["status"]=="PROVED",r.get("reason",r)
assert redproof.replay(out/"gold.json",model,out,top=top)["status"]=="PROVED"
assert not ({"pyslang","z3","pysat","numpy"} & sys.modules.keys())
print(json.dumps({"bits":r["checked_bits"],"q":len(states),"lamps":len(g.outputs)}))
"""
    run = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code, str(ROOT), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert run.returncode == 0, run.stderr
    sizes = json.loads(run.stdout)
    assert sizes["lamps"] == 24 and sizes["q"] > 200
    assert sizes["bits"] == sizes["q"] + 24
    assert not (tmp_path / "gold.ys").exists()


def write(folder, body):
    file = folder / "top.sv"
    file.write_text(body, encoding="utf-8")
    return file


def test_parser_node_precedence_and_locations(tmp_path):
    src = write(
        tmp_path,
        """
        module top #(parameter W=4, H=W+1) (
            input [W-1:0] a,b,input en,output [H-1:0] result
        );
        // { ( ] # and other non-code must be ignored.
        assign result = en && a[0] ? a + b * 2 : {1'b0, b ^ {W{en}}};
        endmodule
    """,
    )
    top = sv.parse_modules(src)["top"]
    assert [p.name for p in top.parameters] == ["W", "H"]
    assert top.ports[0].packed == top.ports[1].packed
    assert top.ports[2].packed is None and top.ports[3].direction == "output"
    (assign,) = top.items
    assert assign.rhs.op == "?:"
    test, yes, no = assign.rhs.args
    assert test.op == "&&" and test.args[1].op == "[]"
    assert yes.op == "+" and yes.args[1].op == "*"
    assert no.op == "concat" and no.args[1].args[1].op == "repeat"
    assert "top.sv:6:" in assign.where


def test_preprocessor_branches_and_nested_object_macros(tmp_path):
    src = write(
        tmp_path,
        """
        \x60define WIDTH 4
        \x60ifdef OTHER
        \x60include "ignored_missing.svh"
        \x60elsif ENABLE
        \x60ifndef HIDDEN
        \x60define BITS \x60WIDTH
        \x60endif
        \x60else
        invalid HDL
        \x60endif
        module top(input [\x60BITS-1:0] x, output [\x60BITS-1:0] y);
          assign y=x;
        endmodule
    """,
    )
    data = reference.compile_module(src, "top", defines=["ENABLE"])
    model = gold.decode(data, ())
    assert len(model.inputs) == 4 and list(model.inputs.values()) == list(model.outputs.values())


@pytest.mark.parametrize(
    "text,reason",
    [
        ('\x60include "../other.sv"', "unsafe relative"),
        ("\x60define F(x) (x)\nmodule top(); endmodule", "object-like"),
        ("\x60define F \x60F\nmodule top(); wire q=\x60F; endmodule", "recursive macro"),
        ("\x60ifdef OFF\nmodule top(); endmodule", "unclosed"),
        ("module top(); endmodule module top(); endmodule", "duplicate module"),
        ("module top(); wire x; wire x; endmodule", "multiple declarations"),
        ("module top(); missing u(); endmodule", "missing RTL definition"),
        ("module top(); top u(); endmodule", "recursive"),
        ("module top(input d,output q); wire [d&0:0] r; assign q=d; endmodule", "static integer"),
        (
            "module top(input d,output q); assign q=d; assign q=0; endmodule",
            "multiple reference drivers",
        ),
        ("module top(input a,output reg q); always @* q<=a; endmodule", "nonblocking"),
        (
            "module top(input clk,d,output reg q); always @(posedge clk) q=d; endmodule",
            "nonblocking",
        ),
        (
            "module top(input a,b,output reg [1:0] q); always @(posedge a) q[1]<=b; always @(posedge b) q[0]<=a; endmodule",
            "multiple clocks",
        ),
        ("module top(input a,output q); wire absent; assign q=absent; endmodule", "undriven"),
        ("module top(input a,output q); assign q=~q; endmodule", "cycle"),
        ("module top(input a,output q); assign q=a; /*", "unterminated"),
    ],
)
def test_native_rejects_ambiguous_and_incomplete_inputs(tmp_path, text, reason):
    src = write(tmp_path, text)
    with pytest.raises(ValueError, match=reason):
        reference.compile_module(src, "top")


def test_native_reference_intercepts_corrupted_next_state(tmp_path):
    from rededa import redproof

    src = write(
        tmp_path,
        """
        module top(input clk,en, output reg q);
          always @(posedge clk) q<=q & en;
        endmodule
    """,
    )
    module = reference.compile_module(src, "top")
    faulty = {
        "clock": "clk",
        "inputs": {"en": 1},
        "state": {"q": 2},
        "outputs": {"q": 2},
        "next": {"q": 3},
        "nodes": {1: ("IN", []), 2: ("STATE", []), 3: ("FALSE", [])},
    }
    result = redproof.prove(module, faulty, tmp_path, top="top")
    assert result["status"] == "COUNTEREXAMPLE"
    witness = result["counterexample"]
    assert witness["inputs"] == {"en": 1} and witness["state"] == {"q": 1}


def test_native_sram_recognizer_reads_port_roles_and_rejects_changes(tmp_path):
    from rededa import sram_bind

    src = ROOT / "examples/memory/sram/byte_store.sv"
    options = dict(parameters={"AW": 3, "DW": 5}, include_dirs=(), defines=())
    result = sram_bind.bind(src, src.stem, **options)
    assert result["depth"] == 8 and result["width"] == 5
    assert result["inputs"][:2] == ["store", "location[0]"]
    assert result["inputs"][-1] == "write_clock"
    assert result["state"][-1] == "bytes[7][4]"
    broken = write(tmp_path, src.read_text(encoding="utf8").replace("if (store)", "if (!store)"))
    with pytest.raises(ValueError, match="native 1RW SRAM"):
        sram_bind.bind(broken, src.stem, **options)


def test_odd_depth_native_sram_and_cold_plan(tmp_path, monkeypatch):
    from rededa import sram, closure

    for name in ("pyslang", "z3", "pysat"):
        monkeypatch.setitem(sys.modules, name, None)
    result = sram.build(5, 3, tmp_path, frontend="native", display=False)
    sealed = closure.certify(tmp_path)
    assert result["formal"]["proof_engine"] == "redproof-native"
    assert result["formal"]["checked_bits"] == 18
    assert sealed["status"] == "LAYOUT_PROVED" and sealed["memory_coverage"]["storage_bits"] == 15
