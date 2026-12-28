from pathlib import Path

import pytest

from rededa.__main__ import compile_design
from rededa.check import extract

ROOT = Path(__file__).resolve().parents[1]


def compile_text(tmp_path, text):
    v = tmp_path / "dut.sv"
    v.write_text(text)
    return compile_design(v, "dut", tmp_path / "results")


@pytest.mark.parametrize(
    "top,n", [("full_adder", 8), ("add2", 32), ("alu", 64), ("add4", 512)]
)
def test_rtl_vs_extracted_layout(tmp_path, top, n):
    l, vec, r, _ = compile_design(ROOT / "examples" / f"{top}.sv", top, tmp_path)
    assert r["coverage"] == "exhaustive" and len(vec) == n
    assert r["max_dust"] <= 15 and r["game"]["status"] == "NOT_RUN"
    assert len(l.stages) > 1
    if top == "full_adder":
        assert all(b == format(a.count("1"), "02b")[::-1] for a, b in vec)
        assert r["panel"] and r["stages"] == 2


def test_sequential_trace(tmp_path):
    l, vec, r, _ = compile_design(ROOT / "examples/counter.sv", "counter", tmp_path)
    assert r["transitions"] == 16
    assert list(l.inputs) == ["reset", "en", "clk"]
    value = clk = 0
    for (reset, en, c), out in vec:
        if not clk and int(c):
            value = 0 if int(reset) else (value + int(en)) % 4
        assert value == int(out[::-1], 2)
        clk = int(c)
    assert value == 0 and clk == 0
    assert l.blocks[(9, l.stages[-1]["y"] - 1, -2)] == "smooth_quartz"
    assert l.blocks[(8, 64, 1)].startswith("repeater[facing=south")
    # Damage the top of a completed return stair.
    from rededa.sequential import verify_bank

    l.blocks[(9, l.stages[-1]["y"] - 1, -2)] = "glass"
    with pytest.raises(ValueError, match="descent"):
        verify_bank(l)


@pytest.mark.parametrize(
    "expr",
    [
        "{a,1'b1,1'b0,a}",
        "{~&a,~|a,~^a,&a}",
        "{2'b00,(a==b),(a!=b)}",
        "a ? b : 4'b1010",
        "(a & b) | (a ^ b)",
        "a - b",
    ],
)
def test_expressions(tmp_path, expr):
    _, vec, _, _ = compile_text(
        tmp_path,
        "module dut(input [3:0] a,b,output [3:0] y); assign y=" + expr + "; endmodule",
    )
    assert len(vec) == 256


def test_pin_alias_and_constant(tmp_path):
    _, v, _, _ = compile_text(
        tmp_path,
        "module dut(input a,output [3:0] y); assign y={a,1'b1,1'b0,a}; endmodule",
    )
    assert v == [("0", "0010"), ("1", "1011")]


def test_open_and_wrong_direction(tmp_path):
    l, v, r, _ = compile_text(
        tmp_path, "module dut(input a,output y);assign y=~a;endmodule"
    )
    p = next(p for p, b in l.blocks.items() if b.startswith("repeater"))
    b = l.blocks.pop(p)
    with pytest.raises(ValueError):
        extract(l, v)
    l.blocks[p] = b.replace("north", "south").replace("east", "west")
    with pytest.raises(ValueError):
        extract(l, v)


@pytest.mark.parametrize(
    "body",
    [
        "assign y=a*y;",
        "assign y=1'bx;",
        "always_latch if (a) y<=1;",
        "always @(negedge a) y<=a;",
        "assign y=y^a;",
    ],
)
def test_fail_closed(tmp_path, body):
    with pytest.raises(ValueError):
        compile_text(
            tmp_path, "module dut(input a,output logic y);" + body + "endmodule"
        )
