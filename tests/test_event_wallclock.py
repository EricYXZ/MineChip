"""Independent-clock rates are reported per-domain, with no synthetic board period."""

from pathlib import Path
import json

import pytest

from minechip import eventboard
from rededa import weave


BASE = Path(__file__).resolve().parents[1] / "examples" / "clocked"


def test_trial_place_select_and_replay_a_clock_bank(tmp_path):
    source = BASE / "bulb_bank.sv"
    out = tmp_path / "choice"
    r = weave.build(
        source,
        out=out,
        physical={"objective": "wallclock", "clock_source": "ring", "clock_gating": True},
    )["report"]
    search = r["wallclock_search"]
    assert search["policy"] == "minimum_cycle_ms"
    assert len(search["candidates"]) == 2 and all(
        c["status"] == "PASS" for c in search["candidates"]
    )
    best = min(search["candidates"], key=lambda c: c["cycle_ms"])
    assert best["storage"] == search["winner"]
    assert best["blocks"] == r["blocks"]
    assert r["wallclock"]["cycle_ms"] == best["cycle_ms"]
    assert r["wallclock"]["period_gt"] == r["clock_sources"]["clk"]["period_gt"]
    assert r["wallclock"]["measured_hz"] is None
    assert eventboard.verify(out)[2]["wallclock"] == r["wallclock"]
    cap = min(c["peak_per_gt"] for c in search["candidates"])
    limited = eventboard.compile_board(
        source,
        tmp_path / "bounded",
        objective="wallclock",
        clock_source="ring",
        max_peak_per_gt=cap,
    )
    assert limited["peak_per_gt"] <= cap
    assert any(c["status"] == "REJECTED" for c in limited["wallclock_search"]["candidates"])
    saved = json.loads((out / "design.json").read_bytes())
    saved["optimization"]["calibration"]["base_ns_per_gt"] *= 1.25
    (out / "design.json").write_text(json.dumps(saved))
    with pytest.raises(ValueError, match="differs"):
        eventboard.verify(out)


def test_asynchronous_domain_reports_and_fixed_mapping(tmp_path):
    source = BASE / "soc_mailbox.sv"
    out = tmp_path / "independent"
    r = eventboard.compile_board(
        source, out, objective="wallclock", clock_source="ring", copper=True
    )
    assert "wallclock" not in r
    assert r["wallclock_search"]["policy"] == "fixed_report"
    assert r["wallclock_search"]["winner"] == "bulb"
    assert len(r["wallclock_domains"]) == 2
    for clock, cost in r["wallclock_domains"].items():
        assert cost["period_gt"] == r["clock_sources"][clock]["period_gt"]
        assert cost["scope"] == "other clocks stopped"
        assert cost["events"]["state_changes"] > 0
        assert cost["sample_count"] == 8
    assert eventboard.verify(out)[2]["wallclock_domains"] == r["wallclock_domains"]


def test_peak_limit_and_unclocked_latch_diagnostics(tmp_path):
    with pytest.raises(ValueError, match="peak_per_gt budget exceeded"):
        eventboard.compile_board(
            BASE / "bulb_bank.sv", tmp_path / "no", objective="wallclock", max_peak_per_gt=0
        )
    with pytest.raises(ValueError, match="edge-triggered"):
        eventboard.compile_board(BASE / "event_latch.sv", tmp_path / "latch", objective="wallclock")


def test_assembly_waits_before_installing_level_restoring_bulbs(tmp_path):
    from rededa.verify.events import Extracted

    out = tmp_path / "guard"
    eventboard.compile_board(BASE / "event_counter.sv", out, internal_span=69, reset_span=69)
    net = Extracted(json.loads((out / "layout.json").read_bytes()))
    sections = (out / "place.mcfunction").read_text().split("# @settle")
    assert len(sections) == 3
    for link in net.links.values():
        x, y, z = link["bulb"]
        assert f"setblock {x} {y} {z} minecraft:waxed_copper_bulb" in sections[1]
        for sensor in link["segments"]:
            x, y, z = sensor["observer"]
            assert f"setblock {x} {y} {z} minecraft:observer" in sections[0]
