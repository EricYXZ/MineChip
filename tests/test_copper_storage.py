"""Capture-window and state preservation checks for externally clocked storage cells."""

from itertools import product
import json

import pytest

from minechip.circuit_sim import Circuit
from rededa import closure, delivery, evidence_audit, lvs, weave


@pytest.mark.parametrize(
    "cell,pins,condition,ceiling",
    [
        ("TFF", "", "q<=~q;", 15),
        ("TFFE", ",en", "if(en) q<=~q;", 40),
        ("DFF", ",d", "q<=d;", 100),
        ("DFFE", ",en,d", "if(en) q<=d;", 120),
    ],
)
def test_one_capture_for_all_setup_high_hold_and_release_patterns(
    tmp_path, cell, pins, condition, ceiling
):
    source = tmp_path / "ff.sv"
    source.write_text(
        f"module ff(input clk{pins},output reg q);always @(posedge clk) {condition} endmodule"
    )
    out = tmp_path / "out"
    opts = {"clock_gating": True} if cell.endswith("E") else {"mapper": "bulb"}
    board = weave.build(source, out=out, physical=opts)
    summary = board["report"]
    assert summary["blocks"] <= ceiling
    assert summary["core"]["storage"] == cell
    assert summary["materials"]["waxed_copper_bulb"] == 1 and "observer" not in summary["materials"]
    assert board["closure"]["status"] == "LAYOUT_PROVED"
    assert board["closure"]["timing"]["clock_model"] == "copper_bulb"
    layout = json.loads((out / "layout.json").read_bytes())
    circuit = Circuit.load(out)
    data = list(circuit.graph.inputs)
    check = board["closure"]["timing"]["gate_check"]
    assert check["cases"] == 2 ** (2 * len(data) + 1)
    assert check["writes"] + check["suppressed"] == check["cases"]
    assert check["gate_delay_gt"] == (2 if cell == "TFF" else 8)
    gate = layout["registers"]["q"]["gate"]
    gate_name = ",".join(map(str, gate))
    state_pin = layout["registers"]["q"]["q"]
    state_name = ",".join(map(str, state_pin))
    period = summary["period_gt"]
    for bits in product((0, 1), repeat=2 * len(data) + 1):
        controls = dict(zip(data, bits))
        high = dict(zip(data, bits[len(data) :]))
        q = bits[-1]
        expected = controls.get("d", q ^ 1) if controls.get("en", 1) else q
        assert circuit.evaluate(controls, state=str(q), steps=1)["outputs"]["q"] == expected
        result = circuit.ticks(
            state=str(q),
            probes=[gate, state_pin],
            stimulus=[
                dict(gt=0, inputs=controls),
                dict(gt=period, inputs={"clk": 1}),
                dict(gt=2 * period, inputs=high),
                dict(gt=3 * period, inputs={"clk": 0}),
            ],
            until=4 * period,
        )
        assert result["final_outputs"]["q"] == expected and result["pending"] == 0
        pulse = [row["signals"][gate_name] for row in result["samples"]]
        values = [row["signals"][state_name] for row in result["samples"]]
        transitions = lambda seq: sum(a != b for a, b in zip(seq, seq[1:]))
        assert transitions(pulse) == 2 * (q != expected)
        assert transitions(values) == int(q != expected)
    assert (
        delivery.export(out, rotate=270, dest=tmp_path / "rotated")["transform_lvs"]["status"]
        == "PASS"
    )
    cases = [
        (v[0], v[1], q)
        for v, q in zip(
            json.loads((out / "vectors.json").read_bytes()),
            json.loads((out / "states.json").read_bytes()),
            strict=True,
        )
    ]
    prediction = evidence_audit.Circuit(layout).predict(cases, ("0" * (len(data) + 1), "0", "0"))
    assert sum(any(key == "Q0" for t, key in prediction.events(i)) for i in range(len(cases))) > 0
    damaged = lvs.layout_blocks(layout)
    damaged[tuple(state_pin)] = "waxed_copper_bulb[lit=true]"
    with pytest.raises(lvs.RuleError, match="FF.INIT"):
        lvs.extract(layout, damaged)
    if cell != "TFF":
        damaged = lvs.layout_blocks(layout)
        lock = tuple(summary["clock_paths"]["q"]["lock_driver"])
        damaged[lock] = damaged[lock].replace("delay=1", "delay=4")
        with pytest.raises(lvs.RuleError, match="BULB.WINDOW"):
            lvs.extract(layout, damaged)


def test_preset_bulb_survives_external_and_ring_clocks(tmp_path):
    source = tmp_path / "top.sv"
    source.write_text(
        "module top(input clk, output reg q = 1'b1); always @(posedge clk) q<=~q; endmodule"
    )
    out = tmp_path / "on"
    weave.build(source, out=out, physical={"mapper": "bulb"})
    circuit = Circuit.load(out)
    assert circuit.evaluate()["state"] == "1"
    assert circuit.ticks(steps=3)["final_outputs"] == {"q": 0}
    assert closure.preflight(out)["timing"]["clock_sinks"] == 1
    with pytest.raises(ValueError, match="active-high"):
        weave.build(source, out=tmp_path / "missing", physical={"clock_gating": True})
    ring = weave.build(
        source, out=tmp_path / "ring", physical={"mapper": "bulb", "clock_source": "ring"}
    )["report"]
    assert ring["formal"]["initial_state"] == {"q": 1}
    assert ring["predicted"]["oscillator"]["recovery"] == "PASS"
    assert ring["core"]["copper_bits"] == ["q"]
    source.write_text(
        "module top(input clk,d,output reg [1:0] q);always @(posedge clk) q<={q[0],d}; endmodule"
    )
    row = weave.build(source, out=tmp_path / "multiple", physical={"mapper": "bulb"})["report"]
    assert len(row["core"]["copper_bits"]) == row["registers"] == 2
    assert row["formal"]["status"] == "PROVED"
