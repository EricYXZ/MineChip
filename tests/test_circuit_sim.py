"""Real RTL -> blocks -> extracted DAG -> interactive lever and clock requests."""

import itertools
import json
from pathlib import Path

import pytest

from minechip.circuit_sim import Circuit, main
from rededa import lvs, weave


def _compile(source, out):
    weave.build(
        source,
        out=out,
        offline=True,
        frontend="native",
        proof_engine="redproof-native",
        macro="logic",
        physical={"topology": "matrix", "effort": "fast", "mapper": "factor"},
        limit=16,
    )
    return Circuit.load(out)


def test_real_adder_extracted_from_blocks(tmp_path, capsys):
    out = tmp_path / "试验台"
    adder = _compile(Path(__file__).parents[1] / "examples/full_adder.sv", out)
    layout = json.loads((out / "layout.json").read_bytes())
    physical = lvs.extract(layout)
    capsys.readouterr()
    assert adder.bound and adder.contacts == {**layout["inputs"], **layout["outputs"]}
    for a, b, cin in itertools.product(range(2), repeat=3):
        drive = {"a": a, "b": b, "cin": cin}
        total = a + b + cin
        result = adder.evaluate(drive)
        assert result["outputs"] == {"sum": total % 2, "cout": total // 2}
        assert result["outputs"] == physical.values(drive)["outputs"]
        assert result["state"] == "" and result["clock"] is None
    with pytest.raises(ValueError, match="组合电路"):
        adder.evaluate(steps=1)
    assert main([str(out), "--inputs", '{"a":1,"cin":1}']) == 0
    assert json.loads(capsys.readouterr().out)["outputs"] == {"sum": 0, "cout": 1}
    assert main([str(out), "--inputs", '{"a":2}']) == 2
    assert "0 或 1" in capsys.readouterr().err
    with (out / "layout.json").open("ab") as file:
        file.write(b" ")
    with pytest.raises(ValueError, match="layout.json"):
        Circuit.load(out)


def test_real_shift_register_keeps_setup_separate_from_rising_edge(tmp_path, capsys):
    rtl = tmp_path / "shift.sv"
    rtl.write_text(
        """
        module shift(input wire board_clk, reset, data, output logic [1:0] q);
            always_ff @(posedge board_clk)
                if (reset) q <= 2'b00;
                else q <= {q[0], data};
        endmodule
        """,
        encoding="ascii",
    )
    out = tmp_path / "board"
    circuit = _compile(rtl, out)
    capsys.readouterr()
    setup = circuit.evaluate({"data": 1})
    assert setup["clock"] == "board_clk" and "board_clk" not in setup["inputs"]
    assert setup["outputs"] == {"q[0]": 0, "q[1]": 0}
    first = circuit.evaluate({"data": 1}, state=setup["state"], steps=1)
    assert first["outputs"] == {"q[0]": 1, "q[1]": 0}
    assert (
        main(
            [
                str(out),
                "--bits",
                "00",
                "--state",
                first["state"],
                "--design",
                first["design"],
                "--steps",
                "1",
            ]
        )
        == 0
    )
    second = json.loads(capsys.readouterr().out)
    assert second["outputs"] == {"q[0]": 0, "q[1]": 1}
    reset = {"reset": 1}
    held = circuit.evaluate(reset, state=second["state"])
    assert held["outputs"] == second["outputs"]
    assert circuit.evaluate(reset, state=held["state"], steps=1)["state"] == "00"
    assert circuit.evaluate({"data": 1}, steps=2)["state"] == "11"
    assert circuit.evaluate()["state"] == "00"
    with pytest.raises(ValueError, match="网表已变化"):
        circuit.evaluate(state=first["state"], design="other")
    with pytest.raises(ValueError, match="拉杆"):
        circuit.evaluate({"board_clk": 1})
    with pytest.raises(ValueError, match="2 位"):
        circuit.evaluate(state="1x")
    with (out / "physical.json").open("ab") as file:
        file.write(b" ")
    with pytest.raises(ValueError, match="physical.json"):
        Circuit.load(out)


def test_missing_or_ambiguous_graph_does_not_synthesize_fake_outputs(tmp_path, capsys):
    assert main([str(tmp_path)]) == 2
    assert "physical.json" in capsys.readouterr().err
    graph = {"nodes": {"1": ["BUF", [1]]}, "outputs": {"lamp": 1}}
    path = tmp_path / "physical.json"
    path.write_text(json.dumps(graph))
    with pytest.raises(ValueError, match="单板钟"):
        Circuit.load(tmp_path)
    graph.update(nodes={"1": ["STATE", []]}, state={"q": 1}, next={"q": 1}, clock=["a", "b"])
    path.write_text(json.dumps(graph))
    with pytest.raises(ValueError, match="单板钟"):
        Circuit.load(tmp_path)
    graph.update(clock="clk")
    path.write_text(json.dumps(graph))
    circuit = Circuit.load(tmp_path)
    assert not circuit.bound and circuit.evaluate(state="1", steps=1)["outputs"] == {"lamp": 1}
    for steps in (-1, 257, True):
        with pytest.raises(ValueError, match="拍数"):
            circuit.evaluate(steps=steps)
    for bad in ("null", '{"x":1,"x":0}', "[]"):
        assert main([str(tmp_path), "--inputs", bad]) == 2
        assert not capsys.readouterr().out
