"""Word-level checks work from source, optional physical checks use a read-only kit."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

import pytest

from examples.macros import bist_check as bist

BOARD = Path(__file__).resolve().parents[1] / "build" / "v2" / bist.TOP
MEASURED = pytest.mark.skipif(
    not (BOARD / "closure.json").is_file(), reason="optional MineChip kit absent"
)
SIM = pytest.mark.skipif(
    not all(shutil.which(t) for t in ("iverilog", "vvp")), reason="Icarus unavailable"
)
SAT = pytest.mark.skipif(not shutil.which("yosys"), reason="Yosys unavailable")


def test_two_passes_and_visible_registered_lamps():
    state = bist.State()
    history = []
    for _ in range(33):
        state = state.edge()
        history.append(state)
    assert [s.led for s in history] == list(
        bytes.fromhex(
            "08 01 02 0B 04 0D 0E 07 18 11 12 1B 14 1D 1E 57 "
            "60 69 6A 63 6C 65 66 6F 70 79 7A 73 7C 75 76 7F 48"
        )
    )
    assert history[7].words == history[15].words == (10, 3, 0, 9, 6, 15, 12, 5)
    assert history[23].words == history[31].words == (5, 12, 15, 6, 9, 0, 3, 10)
    assert history[15].phase == 16 and history[31].phase == 0
    assert history[32].words[0] == 10


@pytest.mark.parametrize("inverted", [False, True])
def test_each_single_bit_memory_fault_detected_at_its_row(inverted):
    words = bist.INVERSE if inverted else bist.TAGS
    for j in range(32):
        row, bit = divmod(j, 4)
        image = list(words)
        image[row] ^= 1 << bit
        state = bist.State(tuple(image), 8 + 16 * inverted, 0x40)
        for i in range(8):
            state = state.edge()
            assert (state.led & 0xC0) == (0x80 if i >= row else 0x40)
            assert state.words == tuple(image)
        assert state.edge(reset=1) == bist.State(tuple(image))


def test_fault_does_not_write_and_can_cancel_a_previous_pass():
    state = bist.State()
    for i in range(24):
        state = state.edge(fault=int(i % 16 < 8))
    assert state.led == 0x6F
    failed = state.edge(fault=1)
    assert failed.led == 0xB0 and failed.words == state.words
    assert failed.edge().led == 0xB9
    assert failed.edge(reset=1, fault=1) == bist.State(state.words)


def test_manual_injection_sticky_flag_and_cold_hold():
    manual, cold, ring = bist.programs()
    assert (len(manual), len(cold), len(ring)) == (194, 34, 74)
    edges = [(d, int(y[::-1], 2), q) for d, y, q in manual if d[-1] == "1"]
    assert len(edges) == 64
    assert edges[0][0] == edges[-1][0] == "101"
    assert [(d, y) for d, y, _ in edges[9:12]] == [
        ("001", 0x18),
        ("001", 0x11),
        ("011", 0x92),
    ]
    assert all(y & 0xC0 == 0x80 for _, y, _ in edges[11:-1])
    assert edges[-2][1] == 0xB5 and edges[-1][1] == 0
    assert edges[-2][2][:32] == edges[-1][2][:32]
    assert {d for d, _, _ in cold} == {"000", "010", "100", "110"}
    assert all((y, q) == manual[-1][1:] for _, y, q in cold)
    assert cold[0] == cold[-1] == manual[-1] == bist.State(bist.INVERSE).sample("000")
    assert cold[0][2].count("1") == 16


def test_cli_never_labels_a_model_only_run_as_measured(capsys):
    bist.main([])
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"model"} and out["model"]["retained_hex"] == "5CF6903A"
    assert (
        out["model"]["first_error_edge"] == 12
        and out["model"]["automatic_led"][15] == "57"
    )
    with pytest.raises(SystemExit):
        bist.main(["--measured"])


def _mutant(tmp_path, old, new):
    text = bist.SOURCE.read_text(encoding="utf8")
    assert text.count(old) == 1
    rtl = tmp_path / "mutant.sv"
    rtl.write_text(text.replace(old, new), encoding="utf8")
    return rtl


@SIM
def test_icarus_matches_model_and_exposes_missing_injection(tmp_path):
    assert bist.simulate() == {"status": "PASS", "samples": 385, "trials": 3}
    wrong = _mutant(tmp_path, "3'b000, fault", "3'b000, 1'b0")
    with pytest.raises(ValueError, match="Icarus mismatch"):
        bist.simulate(wrong)


@SAT
def test_all_state_miter_finds_even_unreachable_reset_bug(tmp_path):
    pytest.importorskip("z3")
    assert bist.prove() == {
        "status": "PROVED",
        "checked_bits": 53,
        "state_bits": 45,
        "symbolic_variables": 47,
    }
    # Good reset traces never have both PASS and ERROR high. This mutation
    # still violates the required reset behavior for arbitrary incoming Q.
    wrong = _mutant(tmp_path, "step <= 0;", "step <= led[7] & led[6];")
    with pytest.raises(ValueError, match="COUNTEREXAMPLE"):
        bist.prove(wrong)


@MEASURED
def test_actual_bist_acquisitions():
    result = bist.verify_project(BOARD, measured=True)
    for take in ("placed", "reloaded"):
        row = result[take]
        assert (
            row["samples"],
            row["rising_edges"],
            row["bit_windows"],
            row["flips"],
            row["width_gt"],
        ) == (194, 64, 960, 400, 16)
    clock = result["clock"]
    assert clock["edges"] == 24 and clock["period_gt"] == clock["pause_gt"]
    assert clock["qualified_pulses"] == 48 and clock["resumed_edges"] == 12
    assert result["cold"]["retained_ones"] == 16 and result["cold"]["rising_edges"] == 0


@pytest.fixture
def evidence(tmp_path):
    # Copy only the files this reader consumes. A damaged record must never
    # modify a signed project or require invoking the game to reproduce it.
    for pattern in (
        "layout.json",
        "physical.json",
        "report.json",
        "closure.json",
        "input.sv",
        "formal/equivalence.json",
        "formal/rtl/gold.sv",
        "formal/proof.smt2",
        "vectors.json",
        "states.json",
        "test.txt",
        "cold-program.json",
        "osc*.json",
        "lab.json",
        "*.csv",
        "*_status.json",
        "cold/*/*.csv",
        "cold/*/*.json",
        "cold/*/test.txt",
    ):
        for p in BOARD.glob(pattern):
            target = tmp_path / p.relative_to(BOARD)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, target)
    return tmp_path


@MEASURED
@pytest.mark.parametrize(
    ("log", "index", "field", "reason"),
    [
        ("placed.csv", 35, "observed", "lamp mismatch"),
        ("reloaded_states.csv", 191, "observed_q", "state mismatch"),
        ("placed_states.csv", 35, "inputs", "wrong controls"),
        ("cold/*/retained_states.csv", 23, "observed_q", "state mismatch"),
        ("run-trace.csv", 15, "observed", "edge 15"),
        ("run-trace.csv", 23, "observed_q", "edge 23"),
    ],
)
def test_measured_tamper_is_not_masked_by_pass_text(
    evidence, log, index, field, reason
):
    (path,) = evidence.glob(log)
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    old = rows[index][field]
    rows[index][field] = old[:-1] + str(1 - int(old[-1]))
    with path.open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    with pytest.raises(ValueError, match=reason):
        bist.verify_project(evidence, measured=True)


@MEASURED
def test_dropped_unmodified_bit_window_is_detected(evidence):
    path = evidence / "placed_events.csv"
    lines = path.read_text(encoding="utf8").splitlines()
    index = next(i for i, line in enumerate(lines) if ",2,Q32," in line)
    del lines[index]
    path.write_text("\n".join(lines) + "\n", encoding="utf8")
    with pytest.raises(ValueError, match="bad lock window"):
        bist.verify_project(evidence, measured=True)


@MEASURED
def test_cold_snapshot_and_oscillator_program_tamper(evidence):
    (path,) = evidence.glob("cold/*/after.json")
    image = json.loads(path.read_bytes())
    image["idle"]["registers"]["mem[0][0]"] = 0
    path.write_text(json.dumps(image), encoding="utf8")
    with pytest.raises(ValueError, match="wrong after cold image"):
        bist.verify_project(evidence, measured=True)
    path = evidence / "osc.json"
    spec = json.loads(path.read_bytes())
    spec["expected"][0]["q"] = "0" * 45
    path.write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ValueError, match="automatic clock program"):
        bist.verify_project(evidence)
