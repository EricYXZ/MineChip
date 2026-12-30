"""Keep the fast feedback remap bounded, deterministic and replayable."""

import json
from pathlib import Path

import pytest

from rededa import checkpoint, weave
from minechip.circuit_sim import Circuit
from minechip.compare import compare


def test_same_grid_trial_budget_improves_the_bcd_fixture_and_keeps_the_program(tmp_path):
    source = Path(__file__).resolve().parents[1] / "examples/clocked/bcd_counter.sv"

    def compile_board(name, **options):
        out = tmp_path / name
        data = weave.build(
            source, out=out, physical={"effort": "fast", "clock_source": "ring", **options}
        )
        assert data["closure"]["status"] == "LAYOUT_PROVED"
        assert data["report"]["formal"]["proof_engine"] == "redproof-native"
        return data["report"]

    old = compile_board("before", mapper="cut4d")
    new = compile_board("after")
    for file in ("vectors.json", "states.json", "process.json", "input.sv"):
        assert (tmp_path / "before" / file).read_bytes() == (tmp_path / "after" / file).read_bytes()
    attempts = [
        json.loads((tmp_path / p / "candidates.json").read_bytes()) for p in ("before", "after")
    ]
    # A single fixed-frame schedule replaces the early/late pair.
    assert len(attempts[0]) == len(attempts[1]) == 1
    assert attempts[0][0]["grid"] == attempts[1][0]["grid"]
    assert all(rows[0]["schedule"] == "weave3" for rows in attempts)
    for metric in ("area", "blocks", "volume", "delay_rt", "period_gt"):
        assert new[metric] < old[metric]
    assert new["cts"]["source"]["period_gt"] < old["cts"]["source"]["period_gt"]
    assert new["core"]["cover_screen"]["gates_after"] < new["core"]["cover_screen"]["gates_before"]
    trace = Circuit.load(tmp_path / "after").ticks(steps=10)
    assert (
        trace["predicted_changes"]
        < Circuit.load(tmp_path / "before").ticks(steps=10)["predicted_changes"]
    )
    assert not any(trace["final_outputs"].values())
    comparison = compare(tmp_path / "before", tmp_path / "after", matched=True)
    assert comparison["delta"]["blocks"] == new["blocks"] - old["blocks"]
    assert comparison["delta"]["measured_peak"] is None
    assert comparison["after"]["metrics"]["board_period_gt"] == new["cts"]["source"]["period_gt"]
    assert comparison["after"]["metrics"]["manual_wait_gt"] == new["period_gt"]
    assert sum(comparison["material_delta"].values()) == comparison["delta"]["blocks"]
    (tmp_path / "before/vectors.json").write_text("[]")
    with pytest.raises(ValueError, match="vectors.json"):
        compare(tmp_path / "before", tmp_path / "after", matched=True)
    route = tmp_path / "after/route.json"
    assert checkpoint.settings(route)["tight_spine"] is True
    replay = compile_board("replay", floorplan=str(route))
    assert replay["blocks"] == new["blocks"]
    assert (tmp_path / "after/physical.json").read_bytes() == (
        tmp_path / "replay/physical.json"
    ).read_bytes()
    config = json.loads(route.read_bytes())
    config["front"] = False
    alternate = tmp_path / "invalid-route.json"
    alternate.write_text(json.dumps(config))
    with pytest.raises(ValueError, match="clock spine"):
        checkpoint.settings(alternate)
