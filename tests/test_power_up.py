"""Power-on constants must agree in both elaborators, the proof and the parked image."""

import json
from pathlib import Path

import pytest

from minechip.circuit_sim import Circuit
from rededa import anvil, delivery, formal, gold, lvs, native_hdl, reference_rtl_native, weave


def parse(tmp_path, code):
    source = tmp_path / "regfile.sv"
    source.write_text(code)
    graph = native_hdl.elaborate(source, "regfile")
    compiled = reference_rtl_native.compile_module([source], "regfile")
    reference = gold.decode(compiled, graph.state_bits)
    assert graph.initial_state == reference.initial_state
    return graph.initial_state


def test_disjoint_slices_hierarchical_parameters_and_pruned_registers(tmp_path):
    code = """module leaf #(parameter N=3) (input clk, output reg [0:3] q);
                reg unused = 1'b1;
                initial begin
                    if (N) q[0:1] = N;
                    q[2:3] = 2'b10;
                end
                always @(posedge clk) begin q <= ~q; unused <= ~unused; end
              endmodule
              module regfile(input clk, output [0:3] y, output logic status = '1);
                leaf #(.N(1)) u(.clk(clk), .q(y));
                always @(posedge clk) status <= ~status;
              endmodule"""
    assert parse(tmp_path, code) == {
        "u.q[3]": 0,
        "u.q[2]": 1,
        "u.q[1]": 1,
        "u.q[0]": 0,
        "status": 1,
    }


@pytest.mark.parametrize(
    "body",
    [
        "initial q = a; always @(posedge clk) q<=a;",
        "initial q = a & 0; always @(posedge clk) q<=a;",
        "initial q = 'x; always @(posedge clk) q<=a;",
        "initial q = 1'bz; always @(posedge clk) q<=a;",
        "initial q <= 1; always @(posedge clk) q<=a;",
        "initial q=1; initial q=0; always @(posedge clk) q<=a;",
        "initial q = 1; always @* q=a;",
        "initial q = 1;",
    ],
)
def test_both_frontends_refuse_ambiguous_or_dynamic_boot(tmp_path, body):
    source = tmp_path / "regfile.sv"
    source.write_text(f"module regfile(input clk,a, output reg q); {body} endmodule")
    with pytest.raises(ValueError):
        native_hdl.elaborate(source, "regfile")
    with pytest.raises(ValueError):
        reference_rtl_native.compile_module([source], "regfile")


def read(folder, name):
    return json.loads((folder / name).read_bytes())


@pytest.mark.parametrize("path", ["wall", "column"])
def test_physical_start_and_inductive_proof(tmp_path, path):
    folder = tmp_path / "built"
    source = tmp_path / "preset.sv"
    source.write_text("""module preset(input clk, input d, output reg [1:0] q);
        initial q[0] = 1'b1;
        always @(posedge clk) q <= {q[0],d};
    endmodule""")
    data = weave.build(
        source,
        out=folder,
        return_path=path,
        physical={"effort": "fast", "clock_source": "ring"},
    )
    assert data["closure"]["status"] == "LAYOUT_PROVED"
    proof = read(folder, "formal/equivalence.json")
    layout, physical = read(folder, "layout.json"), read(folder, "physical.json")
    initial = {"q[0]": 1}
    assert proof["initial_state"] == physical["initial_state"] == layout["initial_state"] == initial
    assert proof["scope"] == "single_clock_induction"
    assert layout["idle_state"] == {"q[0]": 1, "q[1]": 0} == layout["idle_outputs"]
    record = read(folder, "exports/implementation.json")
    assert record["power_on"] == dict(
        registers=layout["idle_state"], outputs=layout["idle_outputs"]
    )
    assert record["state"] == "parked-layout"
    assert delivery.audit(folder)["status"] == "PASS"
    simulator = Circuit.load(folder)
    assert simulator.evaluate()["outputs"] == layout["idle_outputs"]
    assert simulator.evaluate(state="00")["outputs"] == {"q[0]": 0, "q[1]": 0}
    assert simulator.evaluate(steps=1)["outputs"] == {"q[0]": 0, "q[1]": 1}
    assert simulator.evaluate({"d": 1}, state="00", steps=1)["outputs"] == layout["idle_state"]
    assert simulator.ticks(steps=1)["final_outputs"] == simulator.evaluate(steps=1)["outputs"]
    assert read(folder, "osc.json")["expected"][0]["out"] == "01"
    assert read(folder, "vectors.json")[0][1] == "10"
    assert read(folder, "states.json")[0] == "10"
    assert "init 10" in (folder / "test.txt").read_text().splitlines()
    assert (folder / "place.mcfunction").read_text().count("# @settle") == 2

    blocks, entities, *_ = delivery._snapshot(dict(layout))
    reg = layout["registers"]["q[0]"]
    event = next(e for e in layout["events"] if e["destination"] == reg["q"])
    assert "lit=true" in blocks[tuple(event["receiver"])]
    assert "open=true" in blocks[tuple(event["source"])]
    assert "locked=true" in blocks[tuple(reg["slave"])]
    assert "powered=true" in blocks[tuple(reg["slave"])]
    assert "lit=true" in blocks[tuple(layout["outputs"]["q[0]"])]
    extraction = lvs.Extractor(layout, blocks)
    assert extraction.extract().graph["initial_state"] == initial
    contact = extraction.reg["q[0]"]["q"]
    assert anvil._parse(blocks[contact])[0] == "comparator"
    assert int(entities[contact]["OutputSignal"]) == 15
    blocks[tuple(event["receiver"])] = "waxed_copper_bulb[lit=false,powered=false]"
    with pytest.raises(ValueError, match="FF.INIT"):
        lvs.extract(layout, blocks)

    for changed in ({"q[0]": 0}, {"q[0]": True}, {"q[1]": 1}, {}):
        actual = {**physical, "initial_state": changed}
        failure = formal.prove(source, "preset", actual, tmp_path / "tampered")
        assert failure["status"] == "UNKNOWN" and "initial" in failure["reason"]


def test_preset_example_is_a_real_rotator(tmp_path):
    source = Path(__file__).resolve().parents[1] / "examples/clocked/preset_ring.sv"
    folder = tmp_path / "built"
    weave.build(source, out=folder, physical={"effort": "fast", "clock_source": "ring"})
    circuit = Circuit.load(folder)
    for steps, expected in [(0, 0x5A), (1, 0xB4), (2, 0x69), (8, 0x5A)]:
        lamps = circuit.evaluate(steps=steps)["outputs"]
        assert sum(lamps[f"leds[{i}]"] << i for i in range(8)) == expected
