"""Clocked outer logic around one or more explicitly cut memory macros."""

import csv
import json
import shutil
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from examples.frontend.qualify import as_graph
from examples.macros import engine_trace as engine
from rededa import formal, macro_rtl
from rededa.hierarchy import GENERIC_ROM
from rededa.logic import Logic
from rededa.macrogen import GENERIC_RAM
from rededa.patterns import Oracle
from rededa.rtl import Graph

HERE = engine.HERE / "traces"


def split_engine():
    return macro_rtl.split(engine.SOURCE, engine.TOP, [], allow_registers=True)


def test_closed_loop_engine_cut_and_no_legacy_change():
    with pytest.raises(ValueError, match="flip-flops outside"):
        macro_rtl.split(engine.SOURCE, engine.TOP, [])
    d = split_engine()
    assert d.inputs == ["reset"] and d.clock == "clk" and len(d.outputs) == 4
    assert not d.graph.state_bits and not d.graph.next_bits and not d.graph.clock
    assert len(d.state_bits) == 40 and list(d.registers) == d.state_bits[-8:]
    assert (
        d.state_bits[0] == "store.mem[0][0]" and d.state_bits[31] == "store.mem[7][3]"
    )
    assert d.instances[0].words == engine.PROGRAM
    assert d.islands[0].reads == ["program_rom", "store"]
    for name, (qkey, dkey) in d.registers.items():
        assert (qkey, dkey) == ("$Q." + name, "$D." + name)
        assert d.graph.nodes[d.graph.inputs[qkey]] == ("IN", (qkey,))
        assert d.graph.make("IN", qkey) == d.graph.inputs[qkey]
        assert any(dkey in i.graph.outputs for i in d.islands)
        if name.startswith("led"):
            assert d.graph.outputs[name] == d.graph.inputs[qkey]
    assert d.islands[0].sources["$Q.step[2]"] == "step[2]"


def test_nested_register_and_rom_only(tmp_path):
    path = tmp_path / "lookup.sv"
    path.write_text("""module piped(input c, e, x, output reg z);
        wire r; rededa_rom #(.WIDTH(1),.DEPTH(2),.INIT(2'b01)) m(x,r);
        always @(posedge c) if(e) z<=r; endmodule
        module dut(input bus_clk,en,x,output q);
        wire alias_clk=bus_clk;
        piped u(alias_clk,en,x,q);
        endmodule""")
    d = macro_rtl.split(path, "dut", [], allow_registers=True)
    assert d.clock == "bus_clk" and d.registers == {"u.z": ("$Q.u.z", "$D.u.z")}
    assert d.instances[0].path == "u.m" and d.instances[0].clock is None
    assert d.state_bits == ["u.z"] and d.inputs == ["en", "x"]
    assert d.graph.outputs["q"] == d.graph.inputs["$Q.u.z"]


@pytest.mark.parametrize(
    "event,why",
    [
        ("posedge c2", "multiple clock"),
        ("negedge c", "sensitivity|positive"),
        ("posedge (c&x)", "clock"),
    ],
)
def test_state_clock_remains_a_single_primary_input(tmp_path, event, why):
    p = tmp_path / "dut.sv"
    p.write_text(f"""module dut(input c,c2,x,output reg z);
        wire v;
        rededa_sram #(.WIDTH(1),.DEPTH(2)) cell_0(c,x,z,x,v);
        always @({event}) z<=v;
        endmodule""")
    with pytest.raises(ValueError, match=why):
        macro_rtl.split(p, "dut", [], allow_registers=True)


def test_archived_48_edges_and_all_zero_start():
    with ZipFile(HERE / "memory_engine.evidence.zip") as z:
        edges, samples = engine.replay(z.read("simulation.log").decode())
    expect = json.loads((HERE / "memory_engine.expected.json").read_text())
    assert len(edges) == 48 and len(samples) == 144
    assert expect == [{"q": e["expected_q"], "out": e["expected"]} for e in edges]
    assert [s.drive for s in samples] == ["00", "01", "00"] * 48
    assert [e["led"] for e in edges] == list(
        engine.PROGRAM + tuple(v ^ 15 for v in engine.PROGRAM)
    ) * 3
    assert [e["we"] for e in edges] == ([1] * 8 + [0] * 8) * 3
    assert samples[0].expected_q == "0" * 40
    assert all(
        row["expected_q"][:32] == edges[7]["expected_q"][:32] for row in edges[8:]
    )


@pytest.mark.skipif(
    not (shutil.which("iverilog") and shutil.which("vvp")), reason="requires Icarus"
)
def test_real_icarus_reset_with_nonzero_store(tmp_path):
    engine.generate(tmp_path, 48, 5)
    with (tmp_path / "memory_engine.edges.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[5]["we"] == "0" and rows[5]["reset"] == "1"
    assert rows[5]["step"] == rows[5]["led"] == "0"
    assert rows[5]["expected_q"][:32] == rows[4]["expected_q"][:32]
    assert rows[6]["step"] == rows[6]["led"] == "1"


def recompose(d):
    g = Graph()
    g.clock = d.clock
    g.inputs = {k: g.make("IN", k) for k in d.inputs}
    g.state_bits = {k: g.make("IN", k) for k in d.state_bits}
    values = {**g.inputs, **{q: g.state_bits[k] for k, (q, _) in d.registers.items()}}
    instances = {m.path: m for m in d.instances}
    decoder = {}
    for stage in d.islands:
        flat = stage.graph
        signal = {1: 1, **{n: values[k] for k, n in flat.inputs.items()}}

        def lit(n, signal=signal):
            return signal[abs(n)] if n > 0 else -signal[abs(n)]

        for n, (kind, args) in flat.nodes.items():
            if n not in signal:
                signal[n] = g.make(kind, *map(lit, args))
        values.update({name: lit(literal) for name, literal in flat.outputs.items()})
        for path in stage.reads:
            m = instances[path]
            decoder[path] = [
                g.make(
                    "AND",
                    *(
                        values[k] if row >> i & 1 else -values[k]
                        for i, k in enumerate(m.addr)
                    ),
                )
                for row in range(m.depth)
            ]
            for bit, pin in enumerate(m.outputs.values()):
                terms = []
                for row, decode in enumerate(decoder[path]):
                    if m.kind == "rom":
                        value = 1 if m.words[row] >> bit & 1 else -1
                    else:
                        value = g.state_bits[m.state[f"mem[{row}][{bit}]"]]
                    terms.append(g.make("AND", decode, value))
                values[pin] = g.make("OR", *terms)
    logic = Logic(g, "ripple")
    for m in d.instances:
        for i, k in enumerate(m.state.values()):
            row, bit = divmod(i, m.width)
            select = g.make("AND", decoder[m.path][row], values[m.inputs["we"]])
            g.next_bits[k] = logic.mux(
                select, values[m.inputs[f"din[{bit}]"]], g.state_bits[k]
            )
    g.next_bits.update((k, values[x]) for k, (_, x) in d.registers.items())
    g.outputs = {k: values[k] for k in d.outputs}
    return as_graph(g)


@pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")
def test_composed_dff_ram_rom_all_state_and_every_edge(tmp_path):
    pytest.importorskip("z3")
    models = tmp_path / "models.sv"
    models.write_text(GENERIC_ROM + "\n" + GENERIC_RAM)
    d = split_engine()
    proof = formal.prove(
        [engine.SOURCE, models], d.top, recompose(d), tmp_path / "formal"
    )
    assert proof["status"] == "PROVED", proof.get("reason")
    assert proof["checked_bits"] == 44
    pins = SimpleNamespace(
        inputs=d.inputs,
        outputs=d.outputs,
        state=dict.fromkeys(d.state_bits),
        clock=d.clock,
    )
    oracle = Oracle(tmp_path, d.top, pins)
    with (HERE / "memory_engine.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    program = oracle.drive([row["drive"] for row in rows])
    assert program.edges == 48
    assert program.states == [row["expected_q"] for row in rows]
    assert program.vectors == [(row["drive"], row["expected"]) for row in rows]
