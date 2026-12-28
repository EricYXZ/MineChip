"""Typed macro cuts, schedule validation and all-state recomposition proofs."""

from __future__ import annotations

import itertools
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from examples.frontend.qualify import as_graph
from rededa import formal, macro_rtl, rom
from rededa.logic import Logic
from rededa.rtl import Graph

HERE = Path(__file__).resolve().parents[1] / "examples" / "macros" / "rtl"
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")
GENERIC = """module rededa_sram #(parameter integer DEPTH=16, WIDTH=8) (
    input wire clk, we, input wire [$clog2(DEPTH)-1:0] addr,
    input wire [WIDTH-1:0] din, output reg [WIDTH-1:0] dout
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    always @(posedge clk) if (we && addr < DEPTH) mem[addr] <= din;
    integer row;
    always @* begin
        dout = {WIDTH{1'b0}};
        for (row=0; row<DEPTH; row=row+1)
            if (addr == row) dout = mem[row];
    end
endmodule
"""
ONE = "rededa_sram #(.DEPTH(2),.WIDTH(1))"


def descriptor(name):
    config = HERE / (name + ".json")
    return json.loads(config.read_text(encoding="utf8")) if config.exists() else []


def example(name, **kwargs):
    return macro_rtl.split(HERE / (name + ".sv"), name, descriptor(name), **kwargs)


def fixture(tmp_path, text, macros=(), **kwargs):
    p = tmp_path / "dut.sv"
    p.write_text(text, encoding="utf8")
    return macro_rtl.split(p, "dut", macros, **kwargs)


def evaluate(g, signals):
    levels = {1: True}
    levels.update((node, bool(signals[name])) for name, node in g.inputs.items())

    def bit(i):
        return levels[abs(i)] ^ (i < 0)

    for node, (op, pins) in g.nodes.items():
        if node in levels:
            continue
        assert op in ("XOR", "OR")
        levels[node] = (
            bit(pins[0]) ^ bit(pins[1]) if op == "XOR" else any(map(bit, pins))
        )
    return {k: int(bit(node)) for k, node in g.outputs.items()}


def number(value, keys):
    return {k: (value >> i) & 1 for i, k in enumerate(keys)}


def test_bank_mux_and_write_select():
    d = example("banked_sram")
    assert d.clock == "bus_clk"
    assert d.inputs == [
        "write",
        *(f"addr[{i}]" for i in range(4)),
        *(f"din[{i}]" for i in range(4)),
    ]
    assert d.outputs == [f"dout[{i}]" for i in range(4)]
    assert len(d.state_bits) == 64 and d.state_bits[-1] == "bank1.mem[7][3]"
    a, b = d.instances
    assert a.clock == b.clock == d.clock
    assert list(d.graph.inputs) == [*d.inputs, *a.outputs.values(), *b.outputs.values()]
    assert list(d.graph.outputs) == [*d.outputs, *a.inputs.values(), *b.inputs.values()]
    assert not d.graph.clock and not d.graph.state_bits
    assert [i.reads for i in d.islands] == [["bank0", "bank1"], []]
    for addr, write, left, right in itertools.product(
        range(16), range(2), [0, 10, 15], [1, 5, 12]
    ):
        pins = number(write | (addr << 1) | (9 << 5), d.inputs)
        first = evaluate(d.islands[0].graph, pins)
        assert first["bank0.we"] == (write and addr < 8)
        assert first["bank1.we"] == (write and addr >= 8)
        for inst in (a, b):
            assert number(addr & 7, inst.addr).items() <= first.items()
            assert (
                number(9, [inst.inputs[f"din[{j}]"] for j in range(4)]).items()
                <= first.items()
            )
        pins.update(number(left, a.outputs.values()))
        pins.update(number(right, b.outputs.values()))
        second = evaluate(d.islands[1].graph, pins)
        assert second == number(right if addr & 8 else left, d.outputs)
        assert {**first, **second} == evaluate(d.graph, pins)


def test_hierarchy_parameter_overrides_and_width_one():
    d = example("generated_banks", parameters={"WIDTH": 1, "BANK_BITS": 3})
    assert len(d.instances) == 8 and len(d.state_bits) == 40
    assert [m.path for m in d.instances] == [f"lanes[{i}].cell_i.ram" for i in range(8)]
    assert all(
        m.width == 1 and m.depth == 5 and m.clock == "clock_in" for m in d.instances
    )
    assert d.state_bits[-1] == "lanes[7].cell_i.ram.mem[4]"
    assert d.instances[4].outputs == {"dout": "lanes[4].cell_i.ram.dout"}
    assert d.outputs == ["result"]
    for bank in range(8):
        values = number(1 | (bank << 4), d.inputs)
        values.update(
            {
                next(iter(m.outputs.values())): int(i == bank)
                for i, m in enumerate(d.instances)
            }
        )
        terminals = evaluate(d.graph, values)
        assert terminals["result"] == 1
        assert [terminals[m.inputs["we"]] for m in d.instances] == [
            int(i == bank) for i in range(8)
        ]


def test_mixed_shapes_stages_and_read_dependencies():
    d = example("indirect")
    assert [(m.depth, m.width) for m in d.instances] == [(4, 3), (7, 5)]
    assert len(d.state_bits) == 47
    assert [i.level for i in d.islands] == [0, 1, 2]
    assert [i.reads for i in d.islands] == [["pointers"], ["values"], []]
    assert list(d.islands[1].graph.outputs) == d.instances[1].addr
    assert set(d.islands[0].sources.values()) == {None}
    assert set(d.islands[1].sources.values()) == {"pointers"}
    assert set(d.islands[2].sources.values()) == {"pointers", "values"}
    assert len(d.graph.inputs) == len(d.inputs) + 8


def test_three_shapes_concurrent_rom_and_sram():
    d = example("rom_to_ram")
    assert d.clock == "sysclk"
    lut, ram = d.instances
    assert lut.kind == "rom" and lut.clock is None and not lut.state
    assert ram.kind == "sram" and ram.state["mem[12][6]"] == "scratch.mem[12][6]"
    assert len(ram.addr) == 4 and len(ram.state) == 91
    assert d.islands[0].reads == ["lut", "scratch"]
    assert set(d.islands[1].sources.values()) == {None, "lut", "scratch"}
    assert not set(d.graph.inputs) & set(d.graph.outputs)


def test_required_pin_abi_and_nonconsecutive_external_ranges(tmp_path):
    macros = [
        {
            "module": "lut",
            "kind": "ROM",
            "depth": 4,
            "width": 1,
            "inputs": ["addr[0]", "addr[1]"],
            "outputs": ["data"],
        }
    ]
    d = fixture(
        tmp_path, "module dut(input [4:5] a, output y); lut u(a,y); endmodule", macros
    )
    assert d.clock is None and d.inputs == ["a[5]", "a[4]"]
    assert d.graph.outputs["u.addr[0]"] == d.graph.inputs["a[5]"]
    assert d.graph.outputs["y"] == d.graph.inputs["u.data"]
    assert d.state_bits == []


def test_feedback_into_write_port_but_not_clock(tmp_path):
    d = fixture(
        tmp_path,
        f"""module dut(input bus_clk, we, mask, output q);
        wire c=bus_clk; {ONE} m(c,we & q,1'b0,q^mask,q);
        endmodule""",
    )
    assert d.clock == "bus_clk"
    assert d.state_bits == ["m.mem[0]", "m.mem[1]"]
    assert d.graph.outputs["m.addr"] == -1
    assert d.islands[0].reads == ["m"] and not d.islands[0].graph.inputs
    assert list(d.islands[1].graph.inputs) == ["we", "mask", "m.dout"]
    for q, mask, we in itertools.product(range(2), repeat=3):
        pins = {"we": we, "mask": mask, "m.dout": q}
        assert evaluate(d.graph, pins) == {
            "q": q,
            "m.addr": 0,
            "m.we": we & q,
            "m.din": q ^ mask,
        }


def test_includes_defines_timescales_and_plain_logic(tmp_path):
    (tmp_path / "width.svh").write_text("\x60define WL 3\n")
    d = fixture(
        tmp_path,
        """\x60timescale 10ns/1ns
        \x60include "width.svh"
        module dut(input sys, we, a, input [2:0] d,output [2:0] q);
        rededa_sram #(.WIDTH(\x60WL),.DEPTH(\x60ROWS)) m(sys,we,a,d,q);
        endmodule""",
        defines={"ROWS": 2},
        include_dirs=[tmp_path],
    )
    assert d.instances[0].depth == 2 and d.instances[0].width == 3
    simple = fixture(
        tmp_path, "module dut(input a, b, output y);assign y= a^b; endmodule"
    )
    assert not simple.instances and len(simple.islands) == 1
    assert evaluate(simple.graph, {"a": 0, "b": 1}) == {"y": 1}


@pytest.mark.parametrize(
    "port,why",
    [
        ("clk & we,we,a,d,q", "clock"),
        ("~clk,we,a,d,q", "clock"),
        ("clk,we,a,clk,q", "clock used as data"),
        ("clk,we,a,,q", "unconnected"),
        (",we,a,d,q", "unconnected"),
        ("clk,we,q,d,q", "address loop"),
        ("clk,we,~q,d,q", "address loop"),
        ("q,we,a,d,q", "clock"),
    ],
)
def test_bad_pin_and_loop_rejections(tmp_path, port, why):
    with pytest.raises(ValueError, match=why):
        fixture(
            tmp_path,
            f"module dut(input clk,we,a,d,output q); {ONE} u({port}); endmodule",
        )


def test_indirect_loop_reports_both_paths(tmp_path):
    with pytest.raises(ValueError, match="macro address loop.*left.*right"):
        fixture(
            tmp_path,
            f"""module dut(input clk,we,d,output q);
        wire v;
        {ONE} left(clk,we,v,d,q);
        {ONE} right(clk,we,q,d,v);
        endmodule""",
        )


def test_two_clocks_sequential_shell_and_shared_wire_rejected(tmp_path):
    src = f"""module dut(input c1,c2,a,d,output p,q);
        {ONE} left(c1,1'b1,a,d,p);{ONE} right(c2,1'b1,a,d,q);
        endmodule"""
    with pytest.raises(ValueError, match="multiple clock"):
        fixture(tmp_path, src)
    with pytest.raises(ValueError, match="flip-flops outside"):
        fixture(
            tmp_path,
            "module dut(input c,d,output reg q);always @(posedge c) q<=d;endmodule",
        )
    with pytest.raises(ValueError, match="multiple drivers"):
        fixture(tmp_path, src.replace("1'b1,a,d,q", "1'b1,a,d,p"))


def test_catalog_validation():
    s = {
        "module": "tiny",
        "kind": "sram",
        "depth": 2,
        "width": 1,
        "inputs": ["we", "addr", "din", "clk"],
        "outputs": ["dout"],
    }
    assert "module tiny" in macro_rtl.blackboxes([s])
    for invalid in (
        {"width": 0},
        {"depth": 1},
        {"kind": "other"},
        {"module": "x; endmodule"},
        {"outputs": ["dout[0]"]},
        {"inputs": ["addr", "we", "din"]},
    ):
        with pytest.raises(ValueError):
            macro_rtl.blackboxes([{**s, **invalid}])
    with pytest.raises(ValueError, match="duplicate"):
        macro_rtl.blackboxes([s, s])


def stitch(d, descriptors):
    """Independent formal-test fixture. Expand only the typed cut interface."""
    images = {m["module"]: m["words"] for m in descriptors if m["kind"] == "rom"}
    cells = {inst.path: inst for inst in d.instances}
    g = Graph()
    g.clock = d.clock
    logic = Logic(g, "ripple")
    g.inputs = {pin: g.make("IN", pin) for pin in d.inputs}
    g.state_bits = {pin: g.make("IN", pin) for pin in d.state_bits}
    values = dict(g.inputs)
    select = {}
    for island in d.islands:
        dag = island.graph
        remap = {1: 1, **{n: values[k] for k, n in dag.inputs.items()}}

        def mapped(node, remap=remap):
            return remap[abs(node)] if node > 0 else -remap[abs(node)]

        for n, (op, args) in dag.nodes.items():
            if n in remap:
                continue
            remap[n] = g.make(op, *map(mapped, args))
        values.update((k, mapped(node)) for k, node in dag.outputs.items())
        for path in island.reads:
            m = cells[path]
            # Build only legal rows. Unmatched addresses read zero.
            enable = [
                g.make(
                    "AND",
                    *(
                        values[k] if i >> bit & 1 else -values[k]
                        for bit, k in enumerate(m.addr)
                    ),
                )
                for i in range(m.depth)
            ]
            select[path] = enable
            state = [g.state_bits[k] for k in m.state.values()]
            for bit, out in enumerate(m.outputs.values()):
                terms = []
                for i, decode in enumerate(enable):
                    if m.kind == "sram":
                        value = state[i * m.width + bit]
                    else:
                        value = 1 if (images[m.module][i] >> bit) & 1 else -1
                    terms.append(g.make("AND", decode, value))
                values[out] = g.make("OR", *terms)
    for m in d.instances:
        if m.kind == "rom":
            continue
        din = [
            values[k]
            for pin, k in m.inputs.items()
            if pin == "din" or pin.startswith("din[")
        ]
        for index, key in enumerate(m.state.values()):
            row, bit = divmod(index, m.width)
            write = g.make("AND", values[m.inputs["we"]], select[m.path][row])
            g.next_bits[key] = logic.mux(write, din[bit], g.state_bits[key])
    g.outputs = {key: values[key] for key in d.outputs}
    return as_graph(g)


@YOSYS
def test_generated_blackboxes_are_yosys_compatible(tmp_path):
    top = "banked_sram"
    shutil.copyfile(HERE / f"{top}.sv", tmp_path / "wrapper.sv")
    (tmp_path / "boxes.sv").write_text(macro_rtl.blackboxes([]))
    (tmp_path / "check.ys").write_text(
        "read_verilog -sv boxes.sv wrapper.sv\nhierarchy -check -top banked_sram\n"
        "proc\nwrite_json hierarchy.json\n"
    )
    result = subprocess.run(
        [shutil.which("yosys"), "-s", "check.ys"],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    modules = json.loads((tmp_path / "hierarchy.json").read_text())["modules"]
    for bank in ("bank0", "bank1"):
        cell = modules[top]["cells"][bank]
        assert cell["type"] == "rededa_sram"
        assert int(cell["parameters"]["DEPTH"], 2) == 8
        assert int(cell["parameters"]["WIDTH"], 2) == 4


@YOSYS
@pytest.mark.parametrize(
    "top", ["banked_sram", "rom_to_ram", "generated_banks", "indirect"]
)
def test_recomposed_islands_against_uncut_reference(tmp_path, top):
    pytest.importorskip("z3")
    d = example(top)
    desc = descriptor(top)
    reference = GENERIC
    for inst in desc:
        if inst["kind"] == "rom":
            reference += rom.verilog(inst["words"], inst["width"], top=inst["module"])
        else:
            reference += GENERIC.replace("rededa_sram", inst["module"]).replace(
                "DEPTH=16, WIDTH=8", f"DEPTH={inst['depth']}, WIDTH={inst['width']}"
            )
    models = tmp_path / "behavior.sv"
    models.write_text(reference, encoding="utf8")
    files = [models, HERE / (top + ".sv")]
    proof = formal.prove(files, top, stitch(d, desc), tmp_path / "proof")
    assert proof["status"] == "PROVED", proof.get("reason")
    assert proof["checked_bits"] == len(d.outputs) + len(d.state_bits)
    if top == "banked_sram":
        # Both banks now use the same write select. An output-only miter could
        # miss the fault because the current Q read path is unchanged.
        outputs = d.islands[0].graph.outputs
        outputs["bank1.we"] = outputs["bank0.we"]
        bad = formal.prove(files, top, stitch(d, desc), tmp_path / "defect")
        assert bad["status"] == "COUNTEREXAMPLE", bad.get("reason")
        cex = bad["counterexample"]
        assert cex["rtl"]["outputs"] == cex["physical"]["outputs"]
        assert cex["rtl"]["next_state"] != cex["physical"]["next_state"]
