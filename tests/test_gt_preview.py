"""GT timing oracles use direct device events and a separately compiled board."""

import base64
import json
from pathlib import Path
import pytest

from minechip import cli
from minechip.circuit_sim import Circuit
from rededa.verify.ticks import Device, Network
from rededa import formal, optimize, weave


def make(**cells):
    return Network(cells, probes={name: name for name in cells})


def trace(report, probe):
    changes = []
    for row in report["samples"]:
        value = row["signals"][probe]
        if not changes or value != changes[-1][1]:
            changes.append((row["gt"], value))
    return changes


@pytest.mark.parametrize("delay", [1, 2, 3, 4])
def test_diode_stretches_short_pulse_and_locked_output_survives_a_falling_input(delay):
    network = make(
        a=Device("source"), lock=Device("source"), r=Device("repeater", ("a",), ("lock",), delay)
    )
    r = network.run([(0, "a", 15), (1, "a", 0)], 20)
    assert trace(r, "r") == [(0, 0), (2 * delay, 15), (4 * delay, 0)]
    network = make(
        a=Device("source"), lock=Device("source"), r=Device("repeater", ("a",), ("lock",), delay)
    )
    r = network.run([(0, "a", 15), (10, "lock", 15), (11, "a", 0), (25, "lock", 0)], 38)
    assert trace(r, "r") == [(0, 0), (2 * delay, 15), (25 + 2 * delay, 0)]
    assert r["predicted_changes"] == 2


def test_burnout_counts_only_deactivations_within_the_last_60_gt():
    def toggle(period):
        torches = make(a=Device("source"), t=Device("torch", ("a",), initial=15))
        events = [(i * period + j, "a", v) for i in range(8) for j, v in [(0, 15), (3, 0)]]
        return torches.run(events, 240)

    burned = toggle(8)
    assert burned["warning_counts"]["TORCH_BURNOUT"] == 1
    event = next(w for w in burned["warnings"] if w["kind"] == "TORCH_BURNOUT")
    assert event["gt"] == 58 and event["recover_gt"] == 218
    assert trace(burned, "t")[-1] == (218, 15)
    assert "TORCH_BURNOUT" not in toggle(9)["warning_counts"]


def test_observer_busy_window_bulb_toggles_on_rises_and_lamp_has_off_delay():
    sim = make(
        a=Device("source"),
        observer=Device("observer", ("a",)),
        bulb=Device("bulb", ("observer",)),
        lamp=Device("lamp", ("bulb",)),
    )
    r = sim.run([(0, "a", 15), (1, "a", 0), (6, "a", 15)], 16)
    assert trace(r, "observer") == [(0, 0), (2, 15), (4, 0), (8, 15), (10, 0)]
    assert trace(r, "bulb") == [(0, 0), (2, 15), (8, 0)]
    assert trace(r, "lamp") == [(0, 0), (2, 15), (12, 0)]
    assert r["warning_counts"]["OBSERVER_BUSY"] == 1
    assert r["peak_changes_per_gt"] == 3


def test_strength_compare_subtract_and_hazard_at_probe():
    sim = make(
        a=Device("source"),
        b=Device("source"),
        sub=Device("subtract", ("a",), ("b",)),
        cmp=Device("compare", ("a",), ("b",)),
    )
    r = sim.run([(0, "a", 11), (0, "b", 4), (4, "b", 11), (8, "b", 12)], 14)
    assert trace(r, "sub") == [(0, 0), (2, 7), (6, 0)]
    assert trace(r, "cmp") == [(0, 0), (2, 11), (10, 0)]
    # Deliberately unbalanced cancellation of the same input.
    net = make(
        a=Device("source"),
        fast=Device("repeater", ("a",), delay_rt=1),
        slow=Device("repeater", ("a",), delay_rt=4),
        diff=Device("subtract", ("fast",), ("slow",)),
    )
    r = net.run([(0, "a", 15)], 12)
    assert trace(r, "diff") == [(0, 0), (4, 15), (10, 0)]
    assert any(w["kind"] == "GLITCH" and w["width_gt"] == 6 for w in r["warnings"])


def test_limits_and_incomplete_horizon():
    same = make(a=Device("source")).run([(0, "a", 0)], 50)
    assert [s["gt"] for s in same["samples"]] == [0, 50]
    r = make(a=Device("source"), r=Device("repeater", ("a",))).run([(0, "a", 15)], 1)
    assert r["warning_counts"] == {"PENDING": 1} and r["pending"] == 1
    with pytest.raises(ValueError, match="signal strength"):
        make(a=Device("source")).run([(0, "a", 16)], 1)
    with pytest.raises(ValueError, match="duplicate"):
        make(a=Device("source")).run([(0, "a", 3), (0, "a", 9)], 5)
    with pytest.raises(ValueError, match="driver"):
        make(a=Device("repeater", ("missing",)))


def test_failing_proof_keeps_debug_geometry_separate_from_release(tmp_path, monkeypatch):
    src = tmp_path / "inverter.sv"
    src.write_text("module inverter(input a, output y); assign y=~a; endmodule")
    reference = tmp_path / "wrong.sv"
    reference.write_text("module inverter(input a, output y); assign y=a; endmodule")
    prove = formal.prove

    def mismatched(files, *args, **kwargs):
        return prove([reference], *args, **kwargs)

    monkeypatch.setattr(formal, "prove", mismatched)
    out = tmp_path / "debug"
    with pytest.raises(ValueError, match="COUNTEREXAMPLE"):
        weave.compile_chip([src], "inverter", out, optimize.Options(effort="fast"))
    debug = json.loads((out / "debug-layout.json").read_bytes())
    trace = json.loads((out / "formal/counterexample.json").read_bytes())["trace"]
    positions = {tuple(b[:3]) for b in debug["blocks"]}
    assert trace and all(tuple(t["position"]) in positions for t in trace if "position" in t)
    assert not (out / "layout.json").exists()
    assert not (out / "closure.json").exists() and not (out / "exports").exists()


def test_wired_counter_manual_pulses_and_ring_are_independent_of_expected_vectors(tmp_path, capsys):
    rtl = Path(__file__).resolve().parents[1] / "examples/clocked/bcd_counter.sv"
    assert cli.main(
        [str(rtl), "--clock-source", "ring", "--effort", "fast", "--out", str(tmp_path)]
    ) in (0, None)
    capsys.readouterr()
    board = Circuit.load(tmp_path)
    layout = json.loads((tmp_path / "layout.json").read_bytes())
    before = (tmp_path / "closure.json").read_bytes()
    mapping = json.loads((tmp_path / "source-map.json").read_bytes())
    assert mapping["format"] == "minechip/rtl-locations-1"
    index = {tuple(row[:3]): row[3] for row in mapping["points"]}
    q = mapping["sources"][index[tuple(layout["outputs"]["q[2]"])]]
    assert q["signal"] == "q[2]" and q["file"] == rtl.name and q["line"] == 3
    stable = board.evaluate(steps=5, levels_3d=True)
    high = base64.b64decode(stable["levels"]["high"])
    active = {
        tuple(row[:3]) for i, row in enumerate(layout["blocks"]) if high[i // 8] & (1 << (i % 8))
    }
    for key, q in layout["outputs"].items():
        assert (tuple(q) in active) == bool(stable["outputs"][key])
    report = board.ticks(steps=5)
    assert report["scope"] == "offline-prediction" and not report["pending"]
    assert (
        report["final_outputs"] == stable["outputs"] == {"q[0]": 1, "q[1]": 0, "q[2]": 1, "q[3]": 0}
    )
    assert report["peak_changes_per_gt"] > 0 and report["predicted_changes"] > 100
    assert board.ticks({"reset": 1}, state=stable["state"], steps=1)[
        "final_outputs"
    ] == dict.fromkeys(stable["outputs"], 0)
    root = layout["oscillator"]["root"]
    program = tmp_path / "events.json"
    program.write_text('[{"gt":10,"inputs":{"RUN":1}}]')
    assert (
        cli.main(
            [
                "simulate",
                str(tmp_path),
                "--gt",
                "--stimulus",
                str(program),
                "--until",
                "1000",
                "--probe",
                *map(str, root),
            ]
        )
        == 0
    )
    observed = json.loads(capsys.readouterr().out)
    rises = [t for t, v in trace(observed, ",".join(map(str, root))) if v]
    assert len(rises) >= 3 and rises[2] - rises[1] == layout["oscillator"]["period_gt"]
    assert (tmp_path / "closure.json").read_bytes() == before
