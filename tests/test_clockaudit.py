"""Exercise the offline clock verifier without invoking Minecraft."""

import csv
import hashlib
import json
from pathlib import Path

import pytest

from rededa.clockaudit import verify

ROOT = Path(__file__).resolve().parents[1]
TRACE = "run-trace.csv"
SKEW = "clock-skew.csv"
HOLD = "clock-hold.csv"


def dump(file, obj):
    file.write_text(json.dumps(obj), encoding="utf8")


def load(file):
    return json.loads(file.read_text(encoding="utf8"))


def csv_file(out, name, header, data):
    with (out / name).open("w", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header.split(","))
        writer.writerows(data)


def change(out, name, row, /, **fields):
    file = out / name
    with file.open(newline="", encoding="utf8") as stream:
        entries = list(csv.DictReader(stream))
    entries[row].update(fields)
    csv_file(out, name, ",".join(entries[0]), (r.values() for r in entries))


@pytest.fixture()
def trial(tmp_path):
    # Independent toy machine. Every clock toggles q0 and captures old q0 at q1.
    # The output exposes q1 only, so cross-wiring a hidden q0 must be detected.
    names = ["first", "second"]
    registers = [
        {"name": name, "master": [2, 68, i], "slave": [6, 68, i]}
        for i, name in enumerate(names)
    ]
    actual = [{"q": "10", "out": "0"}, {"q": "01", "out": "1"}] * 2
    osc = {
        "root": [0, 65, 0],
        "run": [0, 65, 2],
        "clock": [0, 65, 4],
        "half_rt": 8,
        "period_gt": 32,
    }
    spec = {
        **osc,
        "registers": registers,
        "maxSkew": 0,
        "minPeriod": 32,
        "maxPeriod": 32,
        "sampleDelay": 24,
        "pauseAfter": 2,
        "pauseTicks": 32,
        "inputs": "0",
        "expected": actual,
    }
    layout = {
        "top": "test",
        "clock": "clk",
        "inputs": {"clk": osc["clock"]},
        "outputs": {"lamp": [7, 68, 0]},
        "registers": {p["name"]: p for p in registers},
        "oscillator": osc,
    }
    graph = {
        "inputs": {},
        "outputs": {"lamp": 2},
        "state": {"first": 1, "second": 2},
        "next": {"first": 3, "second": 4},
        "clock": "clk",
        "nodes": {1: ["STATE", []], 2: ["STATE", []], 3: ["NOT", [1]], 4: ["BUF", [1]]},
    }
    graph_hash = hashlib.sha256(
        json.dumps(list(graph.values()), sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    report = {
        "top": "test",
        "registers": 2,
        "clocked_bits": 2,
        "clock": "clk",
        "period_gt": 28,
        "cts": {
            "source": {"root": osc["root"], "half_rt": 8, "period_gt": 32},
            "skew_rt": 0,
            "insertion_rt": 3,
            "sinks": 4,
        },
        "clock_paths": {
            p["name"]: {**p, "master_rt": 5, "slave_rt": 5} for p in registers
        },
        "autonomous": {"status": "NOT_RUN", "period_gt": 32},
        "game": {"status": "RUNNING"},
        "formal": {
            "status": "PROVED",
            "top": "test",
            "state_bits": 2,
            "output_bits": 1,
            "data_bits": 0,
            "clock": "clk",
            "physical_graph_sha256": graph_hash,
        },
    }
    status = {
        "status": "PASS",
        "phase": "FINISHED",
        "detail": "complete",
        "tick": 268,
        "vector": 3,
        "total_vectors": 4,
        "osc": True,
        "osc_stage": "DRAIN",
        "root_rises": 4,
        "qualified_edges": 4,
        "lock_waves": 8,
        "min_period_gt": 32,
        "max_period_gt": 32,
        "max_lock_spread_gt": 0,
        "max_pair_skew_gt": 0,
        "paused_hold_gt": 32,
        "errors": 0,
        "reload": True,
        "build_only": False,
        "commands_placed": 0,
        "quiet_ticks": 12,
        "min_ticks": 12,
        "settle_ticks": 128,
        "q_bits": 2,
    }
    for name, data in [
        ("osc", spec),
        ("osc-status", status),
        ("report", report),
        ("layout", layout),
        ("physical", graph),
        ("lab", {"minTicks": 12, "settleTicks": 128}),
    ]:
        dump(tmp_path / (name + ".json"), data)
    trace, locks = [], []
    for i, rise in enumerate([100, 132, 204, 236]):
        segment = "run" if i < 2 else "resume"
        q, y = actual[i]["q"], actual[i]["out"]
        trace.append(
            [
                i,
                segment,
                rise,
                rise + 16,
                32 if i % 2 else "",
                16,
                16 if i % 2 else "",
                rise + 24,
                1 - i % 2,
                0,
                0,
                0,
                q,
                q,
                y,
                y,
                "PASS",
            ]
        )
        for fall, phase in enumerate(["rise", "fall"]):
            origin = rise + 16 * fall
            for bit, name in enumerate(names):
                locks.append(
                    [
                        i,
                        segment,
                        phase,
                        origin,
                        bit,
                        name,
                        origin + 6,
                        origin + 6,
                        6,
                        6,
                        0,
                        1 - fall,
                        fall,
                        "PASS",
                    ]
                )
    holds = [[164 + j, j, 0, 0, 0, "01", 1, "PASS"] for j in range(33)]
    csv_file(
        tmp_path,
        TRACE,
        "edge,segment,rise_gt,fall_gt,period_gt,high_gt,low_gt,sample_gt,run,clock,root,inputs,expected_q,observed_q,expected,observed,status",
        trace,
    )
    csv_file(
        tmp_path,
        SKEW,
        "edge,segment,phase,root_gt,bit,name,master_gt,slave_gt,master_delay_gt,slave_delay_gt,skew_gt,master_locked,slave_locked,status",
        locks,
    )
    csv_file(
        tmp_path,
        HOLD,
        "tick,elapsed_gt,run,clock,root,observed_q,observed,status",
        holds,
    )
    return tmp_path


def test_running_and_published_reports_are_both_replayable(trial):
    measured = verify(trial)
    assert measured["status"] == "PASS"
    assert measured["period_gt"] == 32 and measured["period_samples"] == 2
    assert measured["high_gt"] == measured["low_gt"] == 16
    assert measured["insertion_gt"] == 6 and measured["skew_gt"] == 0
    assert measured["lock_pairs"] == 16 and measured["lock_waves"] == 8
    assert measured["pause_gt"] == 32 and measured["hold_samples"] == 33
    assert measured["resume_latency_gt"] == 8 and measured["physical_replay"]
    report = load(trial / "report.json")
    report.update(game={"status": "PASS", "autonomous": measured}, autonomous=measured)
    dump(trial / "report.json", report)
    assert verify(trial) == measured
    # A committed measurement digest also catches a coordinated edit that
    # does not change the functional values or summary counters.
    status = load(trial / "osc-status.json")
    status["tick"] += 1
    dump(trial / "osc-status.json", status)
    with pytest.raises(ValueError, match="evidence_sha256"):
        verify(trial)


def test_minimal_evidence_distinguishes_unavailable_netlist_replay(trial):
    for name in ("physical.json", "lab.json", "layout.json"):
        (trial / name).unlink()
    measured = verify(trial)
    assert measured["status"] == "PASS" and not measured["physical_replay"]


@pytest.mark.parametrize(
    "name,index,patch",
    [
        (TRACE, 0, {"status": "FAIL"}),
        (TRACE, 0, {"period_gt": "32"}),
        (TRACE, 1, {"period_gt": "31"}),
        (TRACE, 1, {"fall_gt": "149", "high_gt": "17"}),
        (TRACE, 2, {"low_gt": "56"}),
        (TRACE, 2, {"sample_gt": "227"}),
        (TRACE, 2, {"segment": "run"}),
        (TRACE, 2, {"inputs": "1"}),
        (TRACE, 3, {"clock": "1"}),
        (TRACE, 1, {"root": "1"}),
        (TRACE, 0, {"run": "0"}),
        (TRACE, 3, {"run": "1"}),
        (TRACE, 1, {"expected_q": "00", "observed_q": "00"}),
        (TRACE, 2, {"observed": "1"}),
        (TRACE, 3, {"edge": "2"}),
        (SKEW, 0, {"phase": "fall"}),
        (SKEW, 0, {"master_locked": "0"}),
        (SKEW, 2, {"slave_locked": "0"}),
        (SKEW, 2, {"root_gt": "115"}),
        (SKEW, 1, {"name": "first", "bit": "0"}),
        (
            SKEW,
            1,
            {
                "master_gt": "107",
                "slave_gt": "107",
                "master_delay_gt": "7",
                "slave_delay_gt": "7",
            },
        ),
        (SKEW, 3, {"slave_gt": "120", "slave_delay_gt": "4", "skew_gt": "-2"}),
        (SKEW, 5, {"skew_gt": "-1"}),
        (SKEW, 8, {"segment": "run"}),
        (HOLD, 0, {"tick": "155"}),
        (HOLD, 16, {"tick": "181"}),
        (HOLD, 18, {"elapsed_gt": "19"}),
        (HOLD, 10, {"clock": "1"}),
        (HOLD, 11, {"run": "1"}),
        (HOLD, 12, {"root": "1"}),
        (HOLD, 13, {"observed_q": "00"}),
        (HOLD, 14, {"observed": "0"}),
        (HOLD, 32, {"status": "FAIL"}),
    ],
)
def test_single_field_and_correlated_trace_faults(trial, name, index, patch):
    change(trial, name, index, **patch)
    with pytest.raises(ValueError, match="automatic clock"):
        verify(trial)


@pytest.mark.parametrize("file", [TRACE, SKEW, HOLD])
@pytest.mark.parametrize("damage", ["short", "extra", "gap", "header", "duplicate"])
def test_trace_requires_exact_headers_and_ordered_rows(trial, file, damage):
    p = trial / file
    rows = p.read_bytes().splitlines(keepends=True)
    if damage == "short":
        rows.pop()
    if damage == "extra":
        rows.append(rows[-1])
    if damage == "gap":
        rows[2], rows[3] = rows[3], rows[2]
    if damage == "header":
        rows[0] = b"status," + rows[0]
    if damage == "duplicate":
        rows[2] = rows[1]
    p.write_bytes(b"".join(rows))
    with pytest.raises(ValueError):
        verify(trial)


@pytest.mark.parametrize(
    "target,key,value",
    [
        ("osc-status", "errors", True),
        ("osc-status", "lock_waves", 7),
        ("osc-status", "min_period_gt", 30),
        ("osc-status", "max_lock_spread_gt", 2),
        ("osc-status", "max_pair_skew_gt", 1),
        ("osc-status", "paused_hold_gt", 31),
        ("osc-status", "commands_placed", 1),
        ("osc-status", "tick", 248),
        ("osc-status", "reload", False),
        ("osc", "maxSkew", -1),
        ("osc", "root", [2, 68, 0]),
        ("osc", "period_gt", 36),
        ("osc", "pauseAfter", 1),
        ("osc", "pauseTicks", 31),
        ("osc", "startupLimit", 7),
        ("osc", "lockLimit", 5),
        ("lab", "minTicks", 20),
        ("report", "registers", 4),
        ("report", "clock", "forged"),
        ("layout", "top", "other"),
    ],
)
def test_inconsistent_status_or_plan(trial, target, key, value):
    file = trial / (target + ".json")
    data = load(file)
    data[key] = value
    dump(file, data)
    with pytest.raises(ValueError):
        verify(trial)


def test_forged_expectations_are_compared_to_proved_physical_dag(trial):
    plan = load(trial / "osc.json")
    plan["expected"][0]["q"] = "00"
    dump(trial / "osc.json", plan)
    change(trial, TRACE, 0, expected_q="00", observed_q="00")
    with pytest.raises(ValueError, match="physical replay"):
        verify(trial)
    graph = load(trial / "physical.json")
    graph["nodes"]["3"] = ["BUF", [1]]
    dump(trial / "physical.json", graph)
    with pytest.raises(ValueError, match="physical proof"):
        verify(trial)


def test_negative_pair_skew_reports_magnitude(trial):
    # Only the second slave arrives two ticks early. The old maximum of
    # signed deltas (0 and -2) incorrectly claimed no skew.
    for i in range(1, 16, 2):
        with (trial / SKEW).open(newline="") as f:
            edge = list(csv.DictReader(f))[i]
        change(
            trial,
            SKEW,
            i,
            slave_gt=str(int(edge["root_gt"]) + 4),
            slave_delay_gt="4",
            skew_gt="-2",
        )
    r = load(trial / "report.json")
    r["clock_paths"]["second"]["slave_rt"] = 4
    r["cts"]["skew_rt"] = 1
    dump(trial / "report.json", r)
    status = load(trial / "osc-status.json")
    status.update(max_pair_skew_gt=2, max_lock_spread_gt=2)
    dump(trial / "osc-status.json", status)
    spec = load(trial / "osc.json")
    spec["maxSkew"] = 2
    dump(trial / "osc.json", spec)
    result = verify(trial)
    assert (
        result["max_pair_skew_gt"]
        == result["max_lock_spread_gt"]
        == result["skew_gt"]
        == 2
    )


@pytest.mark.parametrize(
    "key", [TRACE, SKEW, HOLD, "osc.json", "osc-status.json", "report.json"]
)
def test_missing_mandatory_evidence_is_never_accepted(trial, key):
    (trial / key).unlink()
    with pytest.raises(ValueError, match="automatic clock evidence"):
        verify(trial)


@pytest.mark.parametrize("name", ["bcd_counter", "shift_lights", "comet_board"])
def test_actual_java_evidence_when_available(name):
    folder = ROOT / "build/v2" / name
    if not (folder / "osc-status.json").is_file():
        pytest.skip("optional Java measurement fixture absent")
    actual = verify(folder)
    spec = load(folder / "osc.json")
    assert actual["edges"] == len(spec["expected"])
    assert actual["high_gt"] == actual["low_gt"] == 2 * spec["half_rt"]
    assert actual["physical_replay"] and actual["skew_gt"] == 0


def forge_observation(trial, edge, field, bits):
    """Forge the specification and every corresponding raw measurement together."""
    spec = load(trial / "osc.json")
    spec["expected"][edge][field] = bits
    dump(trial / "osc.json", spec)
    suffix = "_q" if field == "q" else ""
    change(trial, TRACE, edge, **{"observed" + suffix: bits, "expected" + suffix: bits})
    if edge + 1 == spec["pauseAfter"]:
        with (trial / HOLD).open(encoding="utf8", newline="") as stream:
            records = list(csv.DictReader(stream))
        for r in records:
            r["observed" + suffix] = bits
        csv_file(trial, HOLD, ",".join(records[0]), (row.values() for row in records))


@pytest.mark.parametrize("edge", range(4))
@pytest.mark.parametrize("field,bit", [("q", 0), ("q", 1), ("out", 0)])
def test_correlated_fault_detected_at_each_register_output_and_edge(
    trial, edge, field, bit
):
    values = list(load(trial / "osc.json")["expected"][edge][field])
    values[bit] = str(1 - int(values[bit]))
    forge_observation(trial, edge, field, "".join(values))
    with pytest.raises(ValueError, match=f"physical replay edge {edge}:"):
        verify(trial)


@pytest.mark.parametrize("left", [0, 1, 2])
def test_swapping_two_whole_transitions_cannot_be_masked_by_pause(trial, left):
    steps = load(trial / "osc.json")["expected"]
    for i, j in ((left, left + 1), (left + 1, left)):
        for field in ("q", "out"):
            forge_observation(trial, i, field, steps[j][field])
    with pytest.raises(ValueError, match=f"physical replay edge {left}:"):
        verify(trial)


def test_long_bit_columns_preserve_order_at_word_boundaries(trial):
    from rededa.clockaudit import _reference

    spec = load(trial / "osc.json")
    report = load(trial / "report.json")
    names = [r["name"] for r in spec["registers"]]
    spec["expected"] = [dict(spec["expected"][i % 4]) for i in range(1239)]
    assert _reference(trial, spec, report, names, 1)
    for pos in (0, 1, 31, 32, 63, 64, 127, 128, 618, 619, 620, 1024, 1238):
        for field, bit in (("q", 0), ("q", 1), ("out", 0)):
            orig = spec["expected"][pos][field]
            changed = list(orig)
            changed[bit] = str(1 - int(changed[bit]))
            spec["expected"][pos][field] = "".join(changed)
            with pytest.raises(ValueError, match=f"physical replay edge {pos}:"):
                _reference(trial, spec, report, names, 1)
            spec["expected"][pos][field] = orig


def test_later_locally_valid_transitions_cannot_hide_a_forged_initial_state(trial):
    # Start the same two-state loop one cycle too early. Every transition after
    # the first is valid, even across the pause, but the initial edge is wrong.
    steps = load(trial / "osc.json")["expected"]
    for i in range(4):
        for field in ("q", "out"):
            forge_observation(trial, i, field, steps[(i + 1) % 4][field])
    with pytest.raises(ValueError, match="physical replay edge 0:"):
        verify(trial)


def test_parallel_replay_handles_ties_inversions_idle_and_synchronous_reset(trial):
    from rededa.clockaudit import _reference

    spec = load(trial / "osc.json")
    report = load(trial / "report.json")
    layout = load(trial / "layout.json")
    names = [r["name"] for r in spec["registers"]]
    graph = load(trial / "physical.json")
    graph["inputs"] = {"data": 5, "rst": 6}
    layout["inputs"] = {"data": [11, 70, 3], "rst": [12, 70, 3], **layout["inputs"]}
    spec.update(inputs="100", reset=layout["inputs"]["rst"], resetQ="00")
    # D0 = NOT (Q0 OR reset), D1 = NOT ((NOT Q0) OR reset), lamp =
    # Q1 OR (NOT data) OR (NOT 1) OR 0.
    graph["nodes"].update(
        {
            "5": ["IN", []],
            "6": ["IN", []],
            "7": ["TRUE", []],
            "8": ["FALSE", []],
            "9": ["OR", [-5, -7, 8, 2]],
            "10": ["OR", [1, 6]],
            "11": ["OR", [-1, 6]],
        }
    )
    graph["outputs"]["lamp"] = 9
    graph["next"] = {"first": -10, "second": -11}
    graph["nodes"] = {int(k): v for k, v in graph["nodes"].items()}
    bundle = [
        graph[k] for k in ("inputs", "outputs", "state", "next", "clock", "nodes")
    ]
    report["formal"]["physical_graph_sha256"] = hashlib.sha256(
        json.dumps(bundle, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    # Nonzero initial state is explicitly reset to zero.
    layout["idle_state"] = {"first": 1, "second": 1}
    dump(trial / "layout.json", layout)
    dump(trial / "physical.json", graph)
    assert _reference(trial, spec, report, names, 1)
    spec["resetQ"] = "11"
    with pytest.raises(ValueError, match="reset transition"):
        _reference(trial, spec, report, names, 1)
    spec["resetQ"] = "00"
    spec["inputs"] = "000"
    with pytest.raises(ValueError, match="physical replay edge 0: incorrect lamp"):
        _reference(trial, spec, report, names, 1)
