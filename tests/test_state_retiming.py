"""Inductive correspondence, real feedback cuts, physical memories and tamper checks."""

import json
from pathlib import Path

import pytest

from minechip.circuit_sim import Circuit
from rededa import closure, gold, redproof, weave
from rededa.verify import retiming

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _build(out, name, stages, **kwargs):
    return weave.build(
        EXAMPLES / name,
        out=out,
        pipeline_stages=stages,
        display=False,
        physical={"effort": "fast"},
        **kwargs,
    )


@pytest.mark.parametrize("stages", ["auto", "retime", "retime+2"])
def test_feedback_presets_hold_and_independent_post_inputs(tmp_path, stages):
    out = tmp_path / "board"
    board = _build(out, "clocked/feedback_retime.sv", stages)
    proof = board["closure"]["pipeline"]
    assert proof["scope"] == "inductive_register_correspondence"
    assert proof["extra_cycles"] == (2 if stages == "retime+2" else 0)
    plan = board["report"]["pipeline"]
    if stages == "auto":
        assert {row["schedule"] for row in plan["trials"]} == {"boundary", "backward", "complement"}
    else:
        assert plan["enables"] == {"q": "write"} and plan["moved_gates"] == 1
    circuit = Circuit.load(out)
    state = None
    history = [1]
    for j in range(32):
        a, b, c, en = ((j >> i) & 1 for i in (0, 1, 2, 3))
        step = circuit.evaluate(dict(a=a, b=b, c=c, write=en), state=state, steps=1)
        state = step["state"]
        history.append(((history[-1] & a) ^ (b | c)) if en else history[-1])
        if len(history) > proof["extra_cycles"]:
            assert step["outputs"]["q"] == history[-1 - proof["extra_cycles"]]
    ref = gold.elaborate(
        EXAMPLES / "clocked/feedback_retime.sv",
        "feedback_retime",
        ["q"],
        tmp_path / "independent",
        proof_engine="redproof-native",
    )
    raw = json.loads((out / "physical.json").read_bytes())
    raw["outputs"]["q"] = raw["inputs"]["b"]
    left, right = retiming.miter(ref, raw, plan)
    assert (
        redproof.prove(left, right, tmp_path / "negative", top="feedback_retime")["status"]
        == "COUNTEREXAMPLE"
    )
    report = board["report"]
    report["pipeline"]["correspondence"]["q"]["invert"] ^= True
    (out / "report.json").write_text(json.dumps(report))
    with pytest.raises(ValueError):
        closure.preflight(out)


@pytest.mark.parametrize(
    "name,stages,memories",
    [
        ("inline_lookup", "auto", ["rom"]),
        ("inline_memory", 2, ["rom", "rom", "sram"]),
        ("dual_port_ram", 2, ["sram_1r1w"]),
        ("three_port_ram", 1, ["sram_2r1w"]),
        ("sweep", "retime", ["sram"]),
    ],
)
def test_memory_writes_remain_on_same_edge_as_source(tmp_path, name, stages, memories):
    out = tmp_path / "assembled"
    board = _build(out, "macros/rtl/" + name + ".sv", stages)
    proof = board["closure"]["pipeline"]
    plan = board["report"]["pipeline"]
    assert plan["memories"] == memories and plan["write_latency_change"] == 0
    assert proof["status"] == "PROVED" and proof["extra_cycles"] == (
        stages if isinstance(stages, int) else int(stages == "auto")
    )
    assert proof["checked_bits"] == proof["state_bits"] + len(Circuit.load(out).graph.outputs)
    assert board["report"]["macro_instances"] == len(memories)
    assert closure.preflight(out)["pipeline"] == proof
