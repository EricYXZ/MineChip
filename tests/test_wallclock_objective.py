"""PPA selection uses measured cost units and an independently replayable GT profile."""

from pathlib import Path
import json
import pytest

from rededa import closure, weave
from rededa.synth import wallclock

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_equal_tps_is_not_assumed_across_different_activity_loads():
    model = dict.fromkeys((*wallclock.BASE, *wallclock.WEIGHTS.values()), 1)
    model.update(model="fixture", base_ns_per_gt=1000)
    light = dict.fromkeys((*wallclock.WEIGHTS, "chunks", "block_entities", "peak_per_gt"), 0)
    a = wallclock.estimate(light, 200, model)
    b = wallclock.estimate(dict(light, neighbor_calls=180_000, peak_per_gt=300), 120, model)
    assert b["nominal_hz"] > a["nominal_hz"]
    assert b["estimated_hz"] < a["estimated_hz"]
    assert b["estimated_hz"] == pytest.approx(1e9 / 300000)
    assert a["bottleneck"] == "static" and b["bottleneck"] == "dynamic"
    assert a["measured_hz"] is None and b["measured_tps"] is None
    assert b["relative_cost"] == 180000
    slow = {k: (v * 2 if k.endswith("_gt") or k.endswith("_ns") else v) for k, v in model.items()}
    c = wallclock.estimate(dict(light, neighbor_calls=180_000, peak_per_gt=300), 120, slow)
    assert c["relative_cost"] == b["relative_cost"] and c["estimated_hz"] == b["estimated_hz"] / 2


def test_compare_both_clock_technologies_and_replay_extracted_counts(tmp_path):
    out = tmp_path / "routes"
    board = weave.build(
        EXAMPLES / "clocked/bcd_counter.sv",
        out=out,
        return_path="wall",
        physical=dict(
            objective="wallclock",
            effort="fast",
            clock_span=69,
            cycle="capture",
            clock_source="ring",
        ),
    )
    rows = json.loads((out / "candidates.json").read_bytes())
    ok = [row for row in rows if "score" in row]
    assert {r["clock_line"] for r in ok} == {"rail", "pads"}
    (winner,) = [r for r in ok if r.get("selected")]
    assert winner["score"] == min(r["wallclock"]["cycle_ms"] for r in ok)
    assert winner["wallclock"] == board["closure"]["wallclock"]
    assert winner["wallclock"]["period_gt"] == board["report"]["cts"]["source"]["period_gt"]
    assert winner["wallclock"]["measured_hz"] is None
    assert closure.preflight(out)["wallclock"] == winner["wallclock"]
    path = out / "report.json"
    tamper = json.loads(path.read_bytes())
    tamper["wallclock"]["peak_per_gt"] += 1
    path.write_text(json.dumps(tamper))
    with pytest.raises(ValueError, match="wallclock"):
        closure.preflight(out)


def test_peak_changes_constraint_excludes_the_spiky_fast_return(tmp_path):
    physical = dict(effort="fast", objective="wallclock", cycle="capture", clock_source="ring")
    out = tmp_path / "capped"
    board = weave.build(
        EXAMPLES / "counter.sv", out=out, physical={**physical, "max_peak_per_gt": 15}
    )
    rows = json.loads((out / "candidates.json").read_bytes())
    measured = [item["peak_per_gt"] for item in rows if "peak_per_gt" in item]
    assert measured and min(measured) <= 15
    assert all(row.get("rejected") or row["peak_per_gt"] <= 15 for row in rows)
    assert board["report"]["wallclock"]["peak_per_gt"] <= 15
    assert closure.preflight(out)["constraints"]["rules"]["max_peak_per_gt"]["slack"] >= 0
    with pytest.raises(ValueError, match="peak_per_gt"):
        weave.build(
            EXAMPLES / "counter.sv",
            out=tmp_path / "none",
            physical={**physical, "max_peak_per_gt": min(measured) - 1},
        )


def test_sprint_observation_excludes_pause_and_rejects_a_hole(tmp_path):
    board = {"game": {"status": "PASS"}, "autonomous": {"status": "PASS", "period_gt": 100}}
    path = tmp_path / "osc-wallclock.csv"
    rows = ["gt,segment,mode,start_ns,tick_ns"]
    for segment, offset in enumerate((0, 10000)):
        for t in range(24):
            rows.append(f"{t + offset},{segment},oscillator,{(t + offset) * 100000},80000")
    path.write_text("\n".join(rows))
    observed = wallclock.observe(tmp_path, board, {"period_gt": 100})
    assert observed["measured_tps"] == 10000 and observed["measured_hz"] == 100
    assert observed["measurement"]["ticks"] == 46
    rows.pop(9)
    path.write_text("\n".join(rows))
    with pytest.raises(ValueError, match="discontinuous"):
        wallclock.measured(tmp_path, board)
    assert wallclock.summary(tmp_path, {"clocks": ["a", "b"], "period_gt": 100}) is None


def test_long_trials_require_a_bounded_explicit_sprint_limit(tmp_path):
    path = tmp_path / "wallclock.csv"
    with path.open("w", encoding="ascii", newline="") as f:
        f.write("gt,segment,mode,start_ns,tick_ns\n")
        for tick in range(250001):
            f.write(f"{tick},0,oscillator,{tick * 500000},10\n")
    with pytest.raises(ValueError, match="invalid sprint sample"):
        wallclock._sprint(path)
    with pytest.raises(ValueError, match="truncated"):
        wallclock._sprint(path, limit=250001)
    for invalid in (249999, 1000001, True):
        with pytest.raises(ValueError, match="invalid trace limit"):
            wallclock._sprint(path, limit=invalid)
    sample = wallclock._sprint(path, limit=1000000)
    assert sample["ticks"] == 250000 and sample["measured_tps"] == 2000
