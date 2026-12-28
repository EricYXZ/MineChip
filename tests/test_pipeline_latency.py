"""Retiming needs a temporal miter over unrelated power-up states and fresh input words."""

import json
from pathlib import Path

import pytest

from minechip.circuit_sim import Circuit
from minechip.compare import compare
from rededa import closure, gold, redproof, weave
from rededa.verify import latency


def read(path):
    return json.loads(path.read_bytes())


def compile_board(src, out, stages, **options):
    return weave.build(
        src,
        out=out,
        pipeline_stages=stages,
        display=False,
        physical={
            "effort": "fast",
            "clock_source": "ring",
            "cycle": "capture",
            "objective": "throughput",
        },
        **options,
    )


def test_aligned_stream_ascending_ranges_signed_edges_and_time_independent_samples(tmp_path):
    src = tmp_path / "phrases.sv"
    header = tmp_path / "mix.svh"
    header.write_text("`define MIX (a[0] ^ a[1])\n")
    src.write_text("""`include "mix.svh"
module phrases #(parameter MASK=1)(input wire [0:1] a, input wire b, output wire [0:1] y);
    assign y[0] = `MIX & b;
    assign y[1] = (a[0] ^ MASK[0]) | (a[1] & b);
endmodule""")
    out = tmp_path / "out"
    result = compile_board(src, out, 3, parameters={"MASK": 1})
    proof = read(out / "formal/equivalence.json")
    assert result["closure"]["status"] == "LAYOUT_PROVED"
    assert proof["latency"] == result["closure"]["pipeline"]
    assert proof["latency"]["physical_cycles"] == proof["latency"]["extra_cycles"] == 3
    assert proof["latency"]["source_cycles"] == 0
    assert proof["latency"]["status"] == "PROVED"
    assert len(result["report"]["pipeline"]["registers"]) == 3
    circuit = Circuit.load(out)
    expected = []
    q = "1" * len(circuit.graph.state)
    for n in (0, 6, 2, 5, 4, 7, 0, 3, 5, 1, 6, 4):
        a, b, c = (n >> 2) & 1, (n >> 1) & 1, n & 1
        step = circuit.evaluate({"a[0]": a, "a[1]": b, "b": c}, state=q, steps=1)
        expected.append({"y[0]": (a ^ b) & c, "y[1]": (a ^ 1) | (b & c)})
        q = step["state"]
        if len(expected) >= 3:
            assert step["outputs"] == expected[-3]
    header.write_text("no longer the original")
    assert closure.preflight(out)["pipeline"] == proof["latency"]

    source = gold.decode(read(out / "pipeline/formal/gold.json")["modules"]["phrases"], [])
    physical = read(out / "physical.json")
    for interval in (2, 4):
        left, right = latency.unroll(source, physical, 0, interval)
        result = redproof.prove(left, right, tmp_path / f"wrong-{interval}", top="phrases")
        assert result["status"] == "COUNTEREXAMPLE"
    physical["outputs"]["y[0]"] = physical["inputs"]["b"]
    left, right = latency.unroll(source, physical, 0, 3)
    assert (
        redproof.prove(left, right, tmp_path / "bypass", top="phrases")["status"]
        == "COUNTEREXAMPLE"
    )
    trace = out / "pipeline/latency/redproof.trace"
    trace.write_bytes(trace.read_bytes() + b"bad\n")
    with pytest.raises(ValueError):
        closure.preflight(out)


def test_retime_preserves_two_capture_contract_and_improves_board_period(tmp_path):
    example = Path(__file__).resolve().parents[1] / "examples/clocked/stream_retime.sv"
    original = compile_board(example, tmp_path / "original", None)
    balanced = compile_board(example, tmp_path / "balanced", "retime")
    contract = balanced["closure"]["pipeline"]
    assert (contract["source_cycles"], contract["physical_cycles"], contract["extra_cycles"]) == (
        2,
        2,
        0,
    )
    assert (
        balanced["report"]["cts"]["source"]["period_gt"]
        < original["report"]["cts"]["source"]["period_gt"]
    )
    assert balanced["report"]["blocks"] < original["report"]["blocks"]
    assert balanced["report"]["delay_rt"] < original["report"]["delay_rt"]
    assert balanced["report"]["formal"]["scope"] == "single_clock_induction"
    result = compare(tmp_path / "original", tmp_path / "balanced", matched_stream=True)
    assert result["stream"] == dict(
        source_cycles=2, before_cycles=2, after_cycles=2, input_words=64, compared_outputs=63
    )
    a = Circuit.load(tmp_path / "original")
    b = Circuit.load(tmp_path / "balanced")
    qa = qb = None
    for step in range(32):
        word = (step * 37 + 5) & 255
        switches = {name: word >> i & 1 for i, name in enumerate(a.graph.inputs)}
        x = a.evaluate(switches, state=qa, steps=1)
        y = b.evaluate(switches, state=qb, steps=1)
        qa, qb = x["state"], y["state"]
        if step:
            assert x["outputs"] == y["outputs"]


def test_auto_compares_actual_routed_periods_and_binds_its_choice(tmp_path):
    src = tmp_path / "mix.sv"
    src.write_text("module mix(input a,b,c,d, output y);assign y=(a^b)&(c^d);endmodule")
    out = tmp_path / "out"
    board = compile_board(src, out, "auto")
    selected = board["report"]["pipeline"]
    trials = selected["trials"]
    assert {t["stages"] for t in trials} >= {1, 2}
    assert board["report"]["cts"]["source"]["period_gt"] == min(
        t["period_gt"] for t in trials if "rejected" not in t
    )
    record = read(out / "report.json")
    record["pipeline"]["physical_cycles"] += 1
    (out / "report.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="pipeline"):
        closure.preflight(out)


@pytest.mark.parametrize(
    "body,reason",
    [
        ("always @(posedge clk) q<=q^a;", "feedback"),
        ("reg a1;always @(posedge clk) begin a1<=a;q<=a^a1;end", "ages"),
        ("initial q=1;always @(posedge clk)q<=a;", "preset"),
    ],
)
def test_refuse_feedback_unbalanced_delays_and_explicit_boot(tmp_path, body, reason):
    src = tmp_path / "wrong.sv"
    src.write_text(f"module wrong(input clk,a,output reg q);{body} endmodule")
    with pytest.raises(ValueError, match=reason):
        compile_board(src, tmp_path / "out", 2)
    assert not (tmp_path / "out/closure.json").exists()
