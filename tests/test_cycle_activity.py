"""The wall-clock search must count complete GT cycles on actual placements."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import lvs, optimize, rtl, weave
from rededa.verify.cycle_activity import predict, predict_layout

BASE = Path(__file__).resolve().parents[1] / "examples"


def compile_layout(tmp_path, src, **options):
    out = tmp_path / "build"
    weave.build(BASE / src, out=out, physical={"effort": "fast", **options})
    layout = json.loads((out / "layout.json").read_bytes())
    report = json.loads((out / "report.json").read_bytes())
    return layout, lvs.extract(layout), report["period_gt"]


def test_adjacent_diode_reassertion_precedes_downstream_falling_edge():
    from rededa.verify.ticks import Device, Network

    def samples(priority):
        devices = {
            "a": Device("source", initial=15),
            "b": Device("source", initial=15),
            "delayed": Device("torch", ("b",)),
            "first": Device("repeater", ("a", "delayed"), initial=15, prioritize=priority),
            "last": Device("repeater", ("first",), initial=15),
        }
        trial = Network(devices, probes={"out": "last"})
        result = trial.run([(0, "a", 0), (0, "b", 0)], 8)
        return [row["signals"]["out"] for row in result["samples"]]

    # At GT 4, first is scheduled to reassert while last is due to fall.
    # The adjacent upstream diode wins. A normal-priority path glitches.
    assert samples(True) == [15, 15]
    assert samples(False) == [15, 0, 15, 15]


def test_actual_rail_contacts_and_source_edges_match_meter(tmp_path):
    layout, physical, gt = compile_layout(tmp_path, "long_input.sv", io="rail", input_span=69)
    initial = json.dumps(layout)
    stats = predict_layout(layout, physical, gt, edges=1)
    assert stats["cycles"] == 1 and stats["profile_gt"] == gt
    # Java 26.4, a 69-block one-bit link, one complete low-to-high transition.
    assert stats["rail_updates"] == 99
    assert stats["observer_changes"] == 12 and stats["bulb_changes"] == 2
    assert stats["block_entity_updates"] == 1 and stats["block_entities"] == 1
    assert stats["dust_updates"] == stats["dust_neighbor_calls"] == 0
    assert stats["state_changes"] == 121 and stats["neighbor_calls"] == 2594
    assert stats["peak_per_gt"] == 20 and not stats["pending"]
    chip = SimpleNamespace(**{**layout, "blocks": lvs.layout_blocks(layout)})
    assert predict(chip, physical, gt, edges=1) == stats
    assert json.dumps(layout) == initial
    with pytest.raises(ValueError, match="1..256"):
        predict_layout(layout, physical, gt, edges=False)
    physical.stats["delay_rt"] += 1
    with pytest.raises(ValueError, match="does not match"):
        predict_layout(layout, physical, gt)


def test_bulb_power_release_is_a_real_write_even_when_lit_is_unchanged(tmp_path):
    layout, physical, gt = compile_layout(
        tmp_path, "clocked/bulb_toggle.sv", mapper="bulb", clock_source="external"
    )
    stats = predict_layout(layout, physical, gt)
    assert stats["clock_edges"] == stats["cycles"] == 8
    assert stats["profile_gt"] == 8 * 3 * gt
    assert stats["input_changes"] == 2 and stats["bulb_changes"] == 2
    # Java 26.4 records 6 writes on the rising edge, 3 on the falling edge.
    assert stats["state_changes"] == 9 and stats["neighbor_calls"] == 80
    assert stats["peak_per_gt"] == 2 and not stats["burnout_count"]


def test_running_ring_preload_excluded_and_replay_preserves_preset():
    path = BASE / "clocked/preset_ring.sv"
    graph = rtl.read_design(path, "preset_ring")
    opts = optimize.Options(effort="fast", clock_source="ring")
    _, chip, physical = optimize.search(graph, weave.load_process(weave.PDK), opts, [])
    period = chip.oscillator["period_gt"]
    before = predict(chip, physical, period)
    assert before["clock_edges"] == before["cycles"] == 8
    assert before["profile_gt"] == period * 8 and before["input_changes"] == 0
    assert before["state_changes"] > 0 and before["block_entity_updates"] > 0
    from rededa.pnr.presets import apply

    placed = apply(chip, graph.initial_state)
    assert predict(chip, placed, period) == before
