"""Processor checks from the source and saved evidence only. Never start a client."""

from __future__ import annotations

import csv
import json
import shutil
from collections import Counter
from pathlib import Path

import pytest

from examples.processor import behavioral_check as cpu
from examples.processor import machine

ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / "build" / "v2" / cpu.TOP
RESEARCH = ROOT / "build" / "research" / "cpu_wall"
ICARUS = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("iverilog", "vvp")), reason="Icarus unavailable"
)
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="Yosys unavailable")
SCAN = [1, 2, 4, 8, 16, 32, 64, 128, 127, 63, 31, 15, 7, 3, 1, 0]


def save(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def test_isa_reference_has_a_bare_array_cut_without_macro_names():
    graph = cpu.specification()
    assert tuple(graph["state"]) == tuple(graph["next"]) == cpu.STATE
    assert len(cpu.STATE) == 140 and len(graph["outputs"]) == 8
    assert [cpu.STATE[i] for i in (0, 63, 64, 127, 128, 131, 132, 139)] == [
        "rf[0][0]",
        "rf[7][7]",
        "dmem[0][0]",
        "dmem[7][7]",
        "pc[0]",
        "pc[3]",
        "led[0]",
        "led[7]",
    ]
    assert all(".mem" not in name for name in graph["state"])
    assert graph["clock"] == "clk" and list(graph["inputs"]) == ["reset"]


@pytest.mark.parametrize("cycles", [1, 2, 3, 64, 188, 225])
def test_generated_manual_reset_and_cold_state(cycles):
    manual = cpu.execute(cpu.manual_drives(cycles))
    assert len(manual.samples) == cycles * 3 + 2
    assert manual.edges == cycles
    assert manual.reset_edges == sorted({0, cycles - 1})
    assert manual.last.led == manual.last.pc == 0
    cold = cpu.cold_read(["00", "10", "10", "00"], manual, cpu.Interface())
    assert cold.edges == 0 and cold.last == manual.last
    if cycles == 188:
        assert [v for _, v in manual.writes] == SCAN * 2
        assert manual.last.q("micro8s").count("1") == 19
        assert list(manual.last.ram) == SCAN[:8]
        assert manual.writes[0] == (6, 1)
    if cycles >= 3:
        assert (
            manual.last.regs[0]
            == cpu.execute(cpu.manual_drives(cycles)[:-5] + ["00"]).last.regs[0]
        )


def test_automatic_uses_a_new_initial_state_and_keeps_every_output():
    result = cpu.autonomous(186)
    assert (
        len(result.samples) == 558 and result.reset_edges == [] and result.edges == 186
    )
    assert [v for _, v in result.writes] == SCAN * 2
    assert result.writes[0] == (5, 1)
    assert cpu.rising(result) == json.loads(
        (cpu.SOURCE.parent / "micro8s.expected.json").read_bytes()
    )
    assert result.samples[0] == ("00", "0" * 8, "0" * 140)


def test_adjacent_resets_are_real_edges_and_high_level_holds_do_not_clock():
    words = ["00", "01", "01", "00", "10", "11", "11", "10", "10", "11", "10", "00"]
    result = cpu.execute(words)
    assert result.edges == 3 and result.reset_edges == [1, 2]
    assert result.last == machine.State((1, 0, 0, 0, 0, 0, 0, 0))
    assert (
        result.samples[1] == result.samples[2]
        and result.samples[5] == result.samples[6]
    )
    for stimuli in (["01", "00"], ["00", "11", "10", "00"], ["10", "11", "00"], ["XX"]):
        with pytest.raises(ValueError):
            cpu.execute(stimuli)
    with pytest.raises(ValueError, match="cold read"):
        cpu.cold_read(["00", "01", "00"], result, cpu.Interface())


def test_batched_physical_replay_checks_each_lamp_and_d_even_at_batch_boundary():
    pins = cpu.Interface()
    state = {k: i for i, k in enumerate(pins.state, 3)}
    graph = {
        "inputs": {"reset": 2},
        "state": state,
        "next": state.copy(),
        "outputs": {k: state[k] for k in pins.outputs},
        "nodes": {
            1: ("TRUE", ()),
            2: ("IN", ()),
            **{n: ("STATE", ()) for n in state.values()},
        },
    }
    # A reset edge crosses the 1024-wide batch boundary. This minimal test
    # circuit suffices for the zero-state hold but not for incrementing PC.
    trial = cpu.execute(["00"] * 1023 + ["10", "11", "10", "00"])
    trials = [("boundary", trial)]
    assert cpu.replay_physical(graph, pins, trials) == {
        "samples": 1027,
        "edge_transitions": 1,
    }
    graph["next"]["rf[1][7]"] = 1
    with pytest.raises(ValueError, match="boundary sample 1023"):
        cpu.replay_physical(graph, pins, trials)
    graph["next"] = state
    graph["outputs"]["led[5]"] = -state["led[5]"]
    with pytest.raises(ValueError, match="physical outputs"):
        cpu.replay_physical(graph, pins, trials)


def test_bad_state_sets_and_duplicate_lamp_names_are_rejected():
    with pytest.raises(ValueError, match="Q bit"):
        cpu.Interface(("rf.mem[0][0]", *cpu.STATE[1:]))
    with pytest.raises(ValueError, match="LED"):
        cpu.Interface(cpu.STATE, ("led[1]", *cpu.OUTPUTS[1:]))


def test_word_enables_cover_only_the_destination_and_never_write_during_reset():
    trial = cpu.execute(cpu.manual_drives(188))
    words = list(cpu._word_select(trial))
    assert len(words) == len(set(words))
    assert Counter(name.partition("[")[0] for _, name in words) == {
        "rf": 848,
        "dmem": 128,
        "pc": 752,
        "led": 1504,
    }
    assert {name for i, name in words if i == 2 or i == 563} == set(cpu.STATE[-12:])
    assert {name for i, name in words if i == 5} == set(cpu.STATE[-12:] + cpu.STATE[:8])


def test_wrong_physical_row_cannot_pass_when_led_appears_correct(tmp_path):
    interface = cpu.Interface()
    trial = cpu.execute(cpu.manual_drives(2))
    save(
        tmp_path / "layout.json",
        {
            "registers": {
                name: {"q": [j, 3, 7]} for j, name in enumerate(interface.state)
            }
        },
    )

    def write(name, rows):
        with (tmp_path / name).open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    write(
        "placed_timing.csv",
        [
            {"start_tick": i * 64, "sample_tick": i * 64 + 62}
            for i in range(len(trial.samples))
        ],
    )
    events = []
    for i, name in cpu._word_select(trial):
        j = interface.state.index(name)
        for dt, locked in [(10, "false"), (26, "true")]:
            events.append(
                {
                    "vector": i,
                    "tick": i * 64 + dt,
                    "kind": f"Q{j}",
                    "detail": f"{j}, 3, 7 Block{{minecraft:repeater}}[locked={locked},powered=false]",
                }
            )
    write("placed_events.csv", events)
    assert cpu._write_windows(tmp_path, "placed", interface, trial, 16) == {
        "pc": 8,
        "led": 16,
    }
    write(
        "placed_events.csv",
        events
        + [
            {
                "vector": 2,
                "tick": 138,
                "kind": "Q0",
                "detail": "0, 3, 7 Block{minecraft:repeater}[locked=false,powered=false]",
            }
        ],
    )
    with pytest.raises(ValueError, match="unselected register"):
        cpu._write_windows(tmp_path, "placed", interface, trial, 16)
    events[-1]["tick"] += 1
    write("placed_events.csv", events)
    with pytest.raises(ValueError, match="wrong write window"):
        cpu._write_windows(tmp_path, "placed", interface, trial, 16)


@ICARUS
def test_bare_icarus_uses_all_140_probes_in_nonstandard_order(tmp_path):
    interface = cpu.Interface(tuple(reversed(cpu.STATE)), tuple(reversed(cpu.OUTPUTS)))
    words = cpu.manual_drives(64)
    manual = cpu.execute(words, interface)
    cold = cpu.cold_read(["00", "10", "00"], manual, interface)
    auto = cpu.autonomous(186, interface)
    assert cpu.simulate(tmp_path, manual, cold, auto, interface) == {
        "manual_then_idle": 197,
        "automatic": 558,
    }
    assert [v for _, v in auto.writes] == SCAN * 2
    assert cpu.rising(auto)[5]["out"] == "00000001"
    assert "models.sv" not in {p.name for p in tmp_path.iterdir()}


@YOSYS
def test_all_registers_and_outputs_against_unconstrained_isa(tmp_path):
    pytest.importorskip("z3")
    result = cpu.prove(tmp_path)
    assert result["status"] == "PROVED" and result["checked_bits"] == 148
    assert result["state_bits"] == 140 and result["data_bits"] == 1
    manifest = json.loads((tmp_path / "rtl" / "manifest.json").read_bytes())
    assert len(manifest["roots"]) == 1 and len(manifest["units"]) == 1


@YOSYS
def test_incorrect_alu_cannot_pass_independent_proof(tmp_path):
    pytest.importorskip("z3")
    modified = tmp_path / "bad.sv"
    text = cpu.SOURCE.read_text(encoding="utf8")
    modified.write_text(text.replace("a + b", "a ^ b"), encoding="utf8")
    assert modified.read_text() != text
    result = cpu.prove(tmp_path / "miter", source=modified)
    assert result["status"] == "COUNTEREXAMPLE"


def _manual_project(tmp_path, cycles=64):
    interface = cpu.Interface(cpu.STATE[64:] + cpu.STATE[:64], cpu.OUTPUTS[::-1])
    vectors = cpu.execute(cpu.manual_drives(cycles), interface)
    layout = {
        "top": cpu.TOP,
        "clock": "clk",
        "inputs": {"reset": [0, 1, 2], "clk": [3, 4, 5]},
        "registers": {k: {"q": [i, 0, 0]} for i, k in enumerate(interface.state)},
        "outputs": {k: [j, 1, 1] for j, k in enumerate(interface.outputs)},
    }
    save(tmp_path / "layout.json", layout)
    save(tmp_path / "vectors.json", [[drive, led] for drive, led, _ in vectors.samples])
    save(tmp_path / "states.json", [q for _, _, q in vectors.samples])
    body = [
        "in 0 1 2",
        "in 3 4 5",
        *[f"out {j} 1 1" for j in range(8)],
        "clock 3 4 5",
        *[f"state {i} 0 0" for i in range(140)],
        *["test " + " ".join(row) for row in vectors.samples],
    ]
    (tmp_path / "test.txt").write_text("\n".join(body), encoding="ascii")
    report = {"vectors": len(vectors.samples), "clock_edges": cycles}
    recipe = {"cycles": cycles, "limit": 512, "trace": None}
    return report, recipe, interface


def test_wrong_q_binding_or_wrong_reset_cannot_hide_behind_led_match(tmp_path):
    r, c, pins = _manual_project(tmp_path)
    trial = cpu._manual(tmp_path, r, c, pins, True)
    assert trial.reset_edges == [0, 63]
    states = tmp_path / "states.json"
    values = json.loads(states.read_bytes())
    values[0] = "1" * 140
    save(states, values)
    with pytest.raises(ValueError, match="manual Q"):
        cpu._manual(tmp_path, r, c, pins, True)
    r, c, pins = _manual_project(tmp_path)
    probe = tmp_path / "test.txt"
    probe.write_text(probe.read_text().replace("state 0 0 0", "state 1 0 0"))
    with pytest.raises(ValueError, match="probe correspondence"):
        cpu._manual(tmp_path, r, c, pins, True)
    r, c, pins = _manual_project(tmp_path)
    sequence = json.loads((tmp_path / "vectors.json").read_bytes())
    for i in (1, 2, 3):
        sequence[i][0] = "0" + sequence[i][0][1]
    save(tmp_path / "vectors.json", sequence)
    with pytest.raises(ValueError, match="reset schedule"):
        cpu._manual(tmp_path, r, c, pins, True)


def test_automatic_ledger_is_checked_against_isa_before_bank_timing(tmp_path):
    auto = cpu.autonomous(12)
    observations = []
    for i, entry in enumerate(cpu.rising(auto)):
        observations.append(
            {
                "edge": i,
                "status": "PASS",
                "inputs": "00",
                "clock": "0",
                "expected_q": entry["q"],
                "observed_q": entry["q"],
                "expected": entry["out"],
                "observed": entry["out"],
            }
        )
    observations[-1]["observed_q"] = "0" * 140
    with (tmp_path / "run-trace.csv").open("w", encoding="ascii", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(observations[0]))
        w.writeheader()
        w.writerows(observations)
    with pytest.raises(ValueError, match="autonomous measurements"):
        cpu._ring_observed(tmp_path, auto)


def test_optional_research_project_explicit_trace_is_not_auto_generation():
    if not (RESEARCH / "report.json").is_file():
        pytest.skip("optional external-trace project missing")
    _, m, c, a, s = cpu.project(RESEARCH)
    assert (
        s["stimulus"] == "external trace"
        and not m.reset_edges
        and a.edges == 186
        and c.edges == 0
    )
    with pytest.raises(ValueError, match="without a trace"):
        cpu.project(RESEARCH, require_generated=True)


def test_optional_production_project_with_automatic_stimulus():
    if not (PROJECT / "report.json").is_file():
        pytest.skip("optional behavioral build is unavailable")
    _, m, c, a, s = cpu.project(PROJECT, require_generated=True)
    assert s["stimulus"] == "generated"
    assert m.reset_edges == [0, m.edges - 1] and c.edges == 0 and a.edges == 186
    assert s["physical_replay"] == {
        "samples": len(m.samples) + len(c.samples) + len(a.samples),
        "edge_transitions": m.edges + a.edges,
    }
    assert all(row[2] == m.samples[-1][2] for row in c.samples)


def test_optional_archived_manual_waveforms_are_not_a_cold_pass():
    from examples.macros.triple_trace import verify_take

    path = ROOT / "build" / "research" / "cpu-wall-phase-observation"
    if not (path / "report.json").is_file():
        pytest.skip("optional earlier waveform capture unavailable")
    interface, manual, _, _, _ = cpu.project(path, require_generated=True)
    for label in ("placed", "reloaded"):
        assert verify_take(path, label, manual.samples)["rising_edges"] == 188
        assert cpu._write_windows(path, label, interface, manual, 16) == {
            "pc": 752,
            "led": 1504,
            "rf": 848,
            "dmem": 128,
        }
    if cpu._json(path / "report.json")["game"]["status"] != "PASS":
        with pytest.raises(ValueError, match="missing signed game release"):
            cpu.project(path, measured=True, require_generated=True)


def test_optional_game_measurements():
    if (
        not (PROJECT / "report.json").is_file()
        or cpu._json(PROJECT / "report.json")["game"]["status"] != "PASS"
    ):
        pytest.skip("optional game evidence is unavailable")
    _, m, c, a, s = cpu.project(PROJECT, measured=True, require_generated=True)
    assert s["observed"]["reloaded"]["samples"] == len(m.samples)
    assert s["observed"]["ring"]["edges"] == a.edges
    assert s["observed"]["retained"]["samples"] == len(c.samples)
