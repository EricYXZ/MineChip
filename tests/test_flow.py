import json
from pathlib import Path

import pytest

from minechip import cli
from rededa import closure, lvs, weave

ROOT = Path(__file__).resolve().parents[1]


def compile_rtl(path, top, out):
    report = weave.compile_chip([path], top, out, display=False)
    layout = json.loads((out / "layout.json").read_bytes())
    vectors = [tuple(row) for row in json.loads((out / "vectors.json").read_bytes())]
    assert layout["format"] == report["format"] == "weave/3"
    assert report["formal"]["status"] == "PROVED"
    assert closure.preflight(out, derive=True)["timing"]["status"] == "PASS"
    return layout, vectors, report, lvs.extract(layout)


def compile_text(tmp_path, text):
    v = tmp_path / "dut.sv"
    v.write_text(text)
    return compile_rtl(v, "dut", tmp_path / "results")


@pytest.mark.parametrize(
    "top,n", [("full_adder", 8), ("add2", 32), ("alu", 64), ("add4", 512)]
)
def test_rtl_vs_extracted_layout(tmp_path, top, n):
    layout, vec, r, actual = compile_rtl(ROOT / "examples" / f"{top}.sv", top, tmp_path)
    assert r["coverage"] == "exhaustive" and len(vec) == n
    assert r["max_dust"] == 0 and r["game"]["status"] == "NOT_RUN"
    assert len(layout["stages"]) > 1
    for data, value in vec:
        inputs = dict(zip(layout["inputs"], map(int, data), strict=True))
        outputs = actual.values(inputs)["outputs"]
        assert "".join(str(outputs[k]) for k in layout["outputs"]) == value
    if top == "full_adder":
        assert all(b == format(a.count("1"), "02b")[::-1] for a, b in vec)
        assert r["formal"]["checked_bits"] == 2


def test_sequential_trace(tmp_path):
    layout, vec, r, _ = compile_rtl(ROOT / "examples/counter.sv", "counter", tmp_path)
    assert r["transitions"] == 16
    assert list(layout["inputs"]) == ["reset", "en", "clk"]
    value = clk = 0
    for (reset, en, c), out in vec:
        if not clk and int(c):
            value = 0 if int(reset) else (value + int(en)) % 4
        assert value == int(out[::-1], 2)
        clk = int(c)
    assert value == 0 and clk == 0
    assert r["clock_skew_rt"] == 0 and r["clocked_bits"] == 2
    # Break the actual post-capture return while retaining the route metadata.
    blocks = lvs.layout_blocks(layout)
    path = next(e for e in layout["events"] if e["kind"] in ("column", "wall"))
    blocks[tuple(path["source"])] = "glass"
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, blocks)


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
    layout, _, _, _ = compile_text(
        tmp_path, "module dut(input a,output y);assign y=~a;endmodule"
    )
    blocks = lvs.layout_blocks(layout)
    p = next(p for p, b in blocks.items() if b.startswith("repeater"))
    b = blocks.pop(p)
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, blocks)
    direction = lvs.parse(b)[1]["facing"]
    opposite = {"north": "south", "south": "north", "west": "east", "east": "west"}
    blocks[p] = b.replace(direction, opposite[direction])
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, blocks)


@pytest.mark.parametrize("flags", [["--legacy"], ["--panel=yes"], ["--engine", "yosys"]])
def test_removed_physical_entry_points_fail_before_any_build(tmp_path, flags):
    out = tmp_path / "unused"
    with pytest.raises(SystemExit) as failure:
        cli.main([str(ROOT / "examples/add2.sv"), *flags, "--out", str(out)])
    assert failure.value.code == 2 and not out.exists()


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
