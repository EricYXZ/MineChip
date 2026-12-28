"""2R1W addressing and observed-state replay. No game launch is needed."""

from __future__ import annotations

import csv
import json
import shutil
from dataclasses import replace
from itertools import product
from pathlib import Path

import pytest

from examples.macros import triple_trace as trace
from rededa import lvs, macro_rtl, macrogen, multiport

ICARUS = pytest.mark.skipif(
    not all(shutil.which(name) for name in ("iverilog", "vvp")),
    reason="Icarus is unavailable",
)


def test_frozen_workload_all_triples_and_collisions(tmp_path):
    data = trace.workload()
    assert trace.coverage(data) == {
        "samples": 1874,
        "rising_edges": 624,
        "enabled_address_triples": 512,
        "valid_changed_triples": 320,
        "disabled_edges": 72,
        "invalid_writes": 192,
        "isolated_up": 15,
        "isolated_down": 15,
        "cold_samples": 65,
        "cold_pairs": 64,
        "retained_words": [3, 6, 1, 4, 7],
    }
    trace.verify_files(trace.TRACES, data)
    assert trace.generate(tmp_path) == (1874, [3, 6, 1, 4, 7])
    for source, regenerated in zip(
        trace.paths(trace.TRACES), trace.paths(tmp_path), strict=True
    ):
        assert source.read_bytes() == regenerated.read_bytes()
    with pytest.raises(ValueError, match="fresh output"):
        trace.generate(tmp_path)
    assert (
        data.main[-1]
        == data.cold[0]
        == data.cold[-1]
        == ("0" * 14, "110110", "110011100001111")
    )
    changed = set()
    triples = set()
    disabled = set()
    for i in range(2, len(data.main) - 1, 3):
        setup, edge, fall = data.main[i - 1 : i + 2]
        we, w, r0, r1, din, clock = trace.decode(edge[0], data)
        assert clock == 1 and setup[0] == fall[0] == edge[0][:-1] + "0"
        assert edge[1:] == fall[1:]
        if we:
            triples.add((w, r0, r1))
            if w >= data.depth:
                assert din and setup[1:] == edge[1:]
            elif setup[2] != edge[2]:
                changed.add((w, r0, r1))
                for port, address in enumerate((r0, r1)):
                    lo = port * 3
                    old = setup[1][lo : lo + 3]
                    new = edge[1][lo : lo + 3]
                    assert (new != old) == (address == w)
                    if address == w:
                        assert new == trace.bits(din, 3)
        else:
            assert setup[1:] == edge[1:]
            disabled.add((w, r0, r1))
    assert triples == set(product(range(8), repeat=3))
    assert changed == set(product(range(5), range(8), range(8)))
    assert {(r, r, r) for r in range(8)} <= disabled
    for r0, r1 in product(range(8), repeat=2):
        row = data.cold[8 * r0 + r1]
        assert trace.decode(row[0], data) == (0, 0, r0, r1, 0, 0)
        words = (*data.final, 0, 0, 0)
        assert row[1] == trace.bits(words[r0], 3) + trace.bits(words[r1], 3)


@pytest.mark.parametrize(
    "depth,width", [(2, 1), (3, 1), (4, 5), (5, 3), (7, 8), (8, 8), (8, 16)]
)
def test_parameterized_hierarchy_and_size_bound(depth, width):
    data = trace.workload(depth, width)
    design = macro_rtl.split(
        trace.SOURCE,
        trace.TOP,
        [],
        parameters={"DEPTH": depth, "WIDTH": width},
        allow_registers=True,
    )
    assert (
        design.clock == "clk"
        and design.inputs == data.inputs
        and design.outputs == data.outputs
    )
    assert design.state_bits == data.state
    assert len(design.instances) == 1 and design.instances[0].kind == "sram_2r1w"
    stats = trace.coverage(data)
    assert stats["samples"] + stats["cold_samples"] <= 2000
    assert stats["enabled_address_triples"] == 1 << (3 * data.aw)
    assert stats["isolated_up"] == stats["isolated_down"] == depth * width


@pytest.mark.parametrize("depth,width", [(1, 1), (5, 0), (True, 1), (9, 1), (8, 99)])
def test_bad_or_over_budget_configs_are_explicitly_rejected(depth, width):
    with pytest.raises(ValueError):
        trace.workload(depth, width)


@ICARUS
@pytest.mark.parametrize("depth,width", [(2, 1), (5, 3), (8, 8)])
def test_icarus_actual_parameterized_model(depth, width):
    data = trace.workload(depth, width)
    assert trace.simulate(data) == len(data.main) + len(data.cold)


def test_full_trace_on_the_extracted_physical_master():
    data = trace.workload()
    master = multiport.make(macrogen.Spec("sram_2r1w", data.depth, data.width))
    demo = macrogen.fixture(master)
    phy = lvs.extract(vars(demo), demo.blocks)
    order = [name.removeprefix("memory.") for name in data.state]
    q = dict.fromkeys(order, 0)
    clock = 0
    for drive, expected, expected_q in [*data.main, *data.cold]:
        inputs = dict(zip(data.inputs, map(int, drive[:-1]), strict=True))
        if not clock and drive[-1] == "1":
            q = phy.values(inputs, q)["next"]
        clock = int(drive[-1])
        observed = phy.values(inputs, q)["outputs"]
        assert observed == dict(zip(data.outputs, map(int, expected), strict=True))
        assert q == dict(zip(order, map(int, expected_q), strict=True))


def test_checker_rejects_a_hidden_state_change_and_a_missing_cold_pair():
    data = trace.workload()
    samples = data.main.copy()
    drive, y, q = samples[1]
    samples[1] = drive, y, q[:-1] + "1"
    with pytest.raises(ValueError, match="Q mismatch"):
        trace.coverage(replace(data, main=samples))
    with pytest.raises(ValueError, match="pair coverage"):
        trace.coverage(replace(data, cold=data.cold[:8] + data.cold[9:]))


def _json(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def _csv(path, rows):
    with path.open("w", encoding="ascii", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _mock_take(out, name, samples, data):
    # Short in-memory protocol fixture written only under pytest's temporary directory.
    a, y, q = samples[0]

    def file(suffix):
        return out / f"{name}{suffix}.csv"

    _json(
        out / f"{name}_status.json",
        {
            "status": "PASS",
            "phase": "FINISHED",
            "total_vectors": len(samples),
            "errors": 0,
            "reload": True,
            "build_only": False,
            "commands_placed": 0,
            "q_bits": len(q),
            "quiet_ticks": 14,
        },
    )
    _csv(
        file("_initial"),
        [
            {
                "inputs": a,
                "observed": y,
                "observed_q": q,
                "clock": 0,
                "pending_ticks": 0,
                "status": "PASS",
                "tick": 3,
            }
        ],
    )
    leds, states, timing, events = [], [], [], []
    previous = "0"
    for i, (a, y, q) in enumerate(samples):
        tick = 50 * (i + 1)
        start = tick - 40
        leds.append(
            {"inputs": a, "observed": y, "expected": y, "tick": tick, "status": "PASS"}
        )
        states.append(
            {
                "inputs": a,
                "observed_q": q,
                "expected_q": q,
                "clock": a[-1],
                "vector": i,
                "tick": tick,
                "status": "PASS",
                "q_checked": "true",
            }
        )
        timing.append(
            {
                "vector": i,
                "start_tick": start,
                "sample_tick": tick,
                "elapsed_gt": 40,
                "quiet_gt": 14,
                "pending_ticks": 0,
                "status": "PASS",
            }
        )
        events.append({"vector": i, "tick": start, "kind": "DRIVE", "detail": a})
        if previous != a[-1]:
            events.append(
                {
                    "vector": i,
                    "tick": start,
                    "kind": "clock",
                    "detail": "powered=" + ("true" if a[-1] == "1" else "false"),
                }
            )
        en, w, _, _, _, high = trace.decode(a, data)
        if en and high and w < data.depth:
            for j in range(w * data.width, (w + 1) * data.width):
                old, new = samples[i - 1][2][j], q[j]
                transitions = [(2, "false", old)]
                if old != new:
                    transitions.append((4, "false", new))
                transitions.append((18, "true", new))
                for offset, locked, value in transitions:
                    powered = "true" if value == "1" else "false"
                    detail = f"{j}, 2, -9 Block{{minecraft:repeater}}[locked={locked},powered={powered}]"
                    events.append(
                        {
                            "vector": i,
                            "tick": start + offset,
                            "kind": f"Q{j}",
                            "detail": detail,
                        }
                    )
        previous = a[-1]
    for key, rows in [
        ("", leds),
        ("_states", states),
        ("_timing", timing),
        ("_events", events),
    ]:
        _csv(file(key), rows)


def _mock_project(out):
    d = trace.workload(2, 1)
    _json(
        out / "physical.json",
        {
            "inputs": dict.fromkeys(d.inputs),
            "outputs": dict.fromkeys(d.outputs),
            "state": dict.fromkeys(d.state),
            "clock": "clk",
        },
    )
    _json(out / "vectors.json", [[x, y] for x, y, _ in d.main])
    _json(
        out / "layout.json",
        {"registers": {name: {"q": [j, 2, -9]} for j, name in enumerate(d.state)}},
    )
    _json(out / "states.json", [q for _, _, q in d.main])
    drive, leds, q = d.cold[0]
    _json(out / "cold-program.json", {"samples": d.cold, "final_q": q})
    stage = out / "cold" / "sample"
    stage.mkdir(parents=True)
    held = {
        "status": "PASS",
        "source_take": "reloaded_sample",
        "reload_take": "cold_sample",
        "evidence": "cold/sample",
        "clock_edges": 0,
        "writes": 0,
        "vectors": len(d.cold),
        "final_q": q,
        "set_bits": q.count("1"),
        "identical_snapshots": True,
        "before_sha256": "d" * 64,
        "after_sha256": "d" * 64,
    }
    _json(stage / "summary.json", held)
    for filename in ("before", "after"):
        _json(
            stage / f"{filename}.json",
            {
                "status": "PASS",
                "snapshot_sha256": "d" * 64,
                "idle": {
                    "registers": dict(zip(d.state, map(int, q), strict=True)),
                    "inputs": dict(
                        zip([*d.inputs, "clk"], map(int, drive), strict=True)
                    ),
                    "outputs": dict(zip(d.outputs, map(int, leds), strict=True)),
                    "pending_ticks": 0,
                },
            },
        )
    game = {
        "status": "PASS",
        "runs": ["placed", "reloaded"],
        "pretest_image": True,
        "world_graph_match": True,
        "vectors_per_run": len(d.main),
        "lab": "sample",
        "cold_reload": held,
    }
    _json(
        out / "report.json",
        {
            "top": trace.TOP,
            "formal": {"status": "PROVED", "checked_bits": 4},
            "cts": {"pulse_width_rt": 8},
            "game": game,
        },
    )
    for name in game["runs"]:
        _mock_take(out, name, d.main, d)
    _mock_take(stage, "retained", d.cold, d)
    return d


def test_fixture_checks_both_game_traces_and_cold_state(tmp_path):
    d = _mock_project(tmp_path)
    assert trace.verify_project(tmp_path, d) == {"compiled": "PASS"}
    result = trace.verify_project(tmp_path, d, measured=True)
    for name in ("placed", "reloaded"):
        assert result[name]["samples"] == len(d.main)
        assert result[name]["rising_edges"] == (len(d.main) - 2) // 3
    assert result["retained"]["rising_edges"] == 0


@pytest.mark.parametrize(
    "file,key,bad,reason",
    [
        ("placed.csv", "observed", "11", "lamp mismatch"),
        ("reloaded_states.csv", "observed_q", "11", "state mismatch"),
        ("reloaded_timing.csv", "pending_ticks", "1", "unsettled timing"),
        ("reloaded_states.csv", "q_checked", "false", "unchecked row"),
        ("placed_events.csv", "kind", "clock", "drive events"),
        ("cold/sample/retained_initial.csv", "observed_q", "00", "wrong initial"),
        ("cold/sample/retained_states.csv", "observed_q", "00", "state mismatch"),
    ],
)
def test_corrupt_observations_cannot_pass(tmp_path, file, key, bad, reason):
    d = _mock_project(tmp_path)
    p = tmp_path / file
    rows = trace._csv(p)
    rows[0][key] = bad
    _csv(p, rows)
    with pytest.raises(ValueError, match=reason):
        trace.verify_project(tmp_path, d, measured=True)


@pytest.mark.parametrize(
    "damage,error",
    [
        ("width", "pulse width"),
        ("position", "Q position"),
        ("missing", "Q waveform"),
        ("extra", "spurious Q event"),
    ],
)
def test_wrong_physical_window_is_not_hidden_by_correct_samples(
    tmp_path, damage, error
):
    d = _mock_project(tmp_path)
    path = tmp_path / "reloaded_events.csv"
    rows = trace._csv(path)
    event = next(row for row in rows if row["kind"] == "Q0")
    if damage == "width":
        event["tick"] = str(int(event["tick"]) + 1)
    elif damage == "position":
        event["detail"] = event["detail"].replace("0, 2, -9", "77, 2, -9")
    elif damage == "missing":
        rows.remove(event)
    else:
        rows.append({**event, "vector": "0", "tick": "14"})
    _csv(path, rows)
    with pytest.raises(ValueError, match=error):
        trace.verify_project(tmp_path, d, measured=True)


def test_optional_measured_release():
    out = Path(__file__).resolve().parents[1] / "build" / "v2" / trace.TOP
    if (
        not (out / "report.json").exists()
        or trace._load(out / "report.json").get("game", {}).get("status") != "PASS"
    ):
        pytest.skip("no completed optional game release")
    checked = trace.verify_project(out, trace.workload(), measured=True)
    assert (
        checked["placed"]["rising_edges"] == checked["reloaded"]["rising_edges"] == 624
    )
    assert checked["retained"]["samples"] == 65
