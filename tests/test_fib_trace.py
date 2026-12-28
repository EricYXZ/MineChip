"""Word-model, independent RTL and controlled evidence fault tests for fib_cpu."""

import csv
import json
import shutil
from pathlib import Path

import pytest

from examples.macros import fib_trace as f

icarus = pytest.mark.skipif(
    not (shutil.which("iverilog") and shutil.which("vvp")),
    reason="Icarus is required to run the independent RTL simulation",
)


@pytest.mark.parametrize(
    "width,expected",
    [
        (4, [2, 3, 5, 8, 13, 5, 2, 7, 9, 0, 9, 9, 2, 11]),
        (8, [2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 121, 98, 219]),
    ],
)
def test_default_instruction_sequence_and_exact_wraparound(width, expected):
    p = f.Program(width)
    run = f.execute(p, 128)
    assert f.summarize(run, p)["out"] == expected
    assert [e.index for e in run if e.op == 0x080] == list(range(10, 128, 9))
    assert run[-1].after.pc == 11
    assert run[-1].after.dmem == (expected[-2], expected[-1], expected[-1])
    assert len(run[-1].after.q(width)) == len(p.names) == 5 * width + 4
    assert run[2].after.dmem == (1, 1, 0)
    assert run[5].after.dmem == (1, 1, 2)
    assert run[6].after.acc == 1
    assert f.summarize(run, p)["writes"] == 44
    manual = f.execute(p, 64, manual=True)
    assert [e.index for e in manual if e.reset] == [0, 63]
    assert manual[-1].after == f.State(dmem=manual[-1].before.dmem)
    assert manual[-1].after.dmem == tuple(v % (1 << width) for v in (21, 21, 34))
    assert len(list(f.manual_vectors(manual, width))) == 194


def test_microcode_combined_operations_use_pre_edge_values():
    p = f.Program(4, (0x1F0, 0x200))
    state = f.State(pc=0, acc=13, led=0, dmem=(5, 9, 8))
    edge = f.step(p, state)
    assert (edge.we, edge.read) == (1, 5)
    # ST stores 13, OUT presents 13, and ADD wins over immediate load.
    assert edge.after == f.State(1, 2, 13, (13, 9, 8))
    assert f.step(p, state, True).after == f.State(dmem=state.dmem)
    assert not f.step(p, state, True).we


def test_pc_truncation_invalid_words_and_out_of_range_data_address():
    p = f.Program(8, (0x037, 0x103, 0x023))
    run = f.execute(p, 17)
    assert p.fetch(3) == 0 and p.fetch(4) == 0x037
    assert run[1].we and run[1].after.dmem == (0, 0, 0)
    assert run[2].read == run[2].after.acc == 0
    assert run[15].after.pc == 0 and run[16].after.acc == 7


@pytest.mark.parametrize(
    "kwargs",
    [
        {"width": 3},
        {"width": True},
        {"words": (0,)},
        {"words": (0,) * 17},
        {"words": (0, 1024)},
        {"words": (0, -1)},
        {"words": (0, True)},
    ],
)
def test_bad_firmware_rejected(kwargs):
    with pytest.raises(ValueError):
        f.Program(**kwargs)


@icarus
@pytest.mark.parametrize(
    "w,words",
    [
        (4, None),
        (8, None),
        (4, (0x03F, 0x100, 0x1F0, 0x080, 0x200)),
        (8, (0x037, 0x103, 0x023)),
        (8, (0x20F, 0x080, 0x200)),
    ],
)
def test_independent_icarus_on_real_hdl_and_custom_firmware(w, words):
    result = f.verify(width=w, words=words, trace=True)
    assert result["status"] == "PASS"
    assert not result["game_checked"] and result["W"] == w
    assert len(result["trace"]["manual"]) == 64 and len(result["trace"]["run"]) == 128
    assert result["checked_state_bits"] == 5 * w + 4
    if words:
        assert int(result["CODE"]) == sum(v << (10 * i) for i, v in enumerate(words))


@icarus
def test_changed_rtl_does_not_silently_change_the_independent_expected_values(tmp_path):
    source = tmp_path / "broken.sv"
    text = f.SOURCE.read_text()
    source.write_text(text.replace("acc + rd", "acc - rd"))
    with pytest.raises(ValueError, match="Icarus edge 4"):
        f.verify(source=source)
    source.write_text(text.replace("10'h031", "10'h033"))
    with pytest.raises(ValueError, match="full firmware mismatch"):
        f.verify(source=source)


def store(out, name, obj):
    (out / (name + ".json")).write_text(json.dumps(obj), encoding="utf8")


def csvfile(out, name, rows):
    with (out / (name + ".csv")).open("w", newline="", encoding="utf8") as stream:
        w = csv.DictWriter(stream, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def write_manual(out, run, vectors):
    y, q = vectors[0][1:]
    store(
        out,
        run + "_status",
        {
            "status": "PASS",
            "phase": "FINISHED",
            "errors": 0,
            "total_vectors": len(vectors),
            "q_bits": len(q),
        },
    )
    csvfile(
        out,
        run + "_initial",
        [
            {
                "tick": 10,
                "inputs": "00",
                "clock": "0",
                "observed": y,
                "observed_q": q,
                "pending_ticks": 0,
                "status": "PASS",
            }
        ],
    )
    states = []
    leds = []
    for i, (drive, y, q) in enumerate(vectors):
        states.append(
            {
                "vector": i,
                "tick": 20 + i,
                "inputs": drive,
                "clock": drive[-1],
                "expected_q": q,
                "observed_q": q,
                "status": "PASS",
                "q_checked": "true",
            }
        )
        leds.append(
            {
                "tick": 20 + i,
                "inputs": drive,
                "expected": y,
                "observed": y,
                "status": "PASS",
            }
        )
    csvfile(out, run + "_states", states)
    csvfile(out, run, leds)


@pytest.fixture
def synthetic(tmp_path):
    """Small synthetic timing files for parser tests, never reported as game evidence."""
    out = tmp_path
    p = f.Program(4)
    manual = f.execute(p, 8, manual=True)
    auto = f.execute(p, 12)
    vectors = list(f.manual_vectors(manual, 4))
    first = [1, 64, 1]
    coords = [["in", first], ["in", [3, 64, 1]]]
    coords.extend(["out", [i, 64, 2]] for i in range(4))
    states = {k: {"q": [i, 64, 3]} for i, k in enumerate(p.names)}
    coords.append(["clock", [3, 64, 1]])
    coords.extend(["state", v["q"]] for v in states.values())
    lines = [role + " " + " ".join(map(str, q)) for role, q in coords]
    lines.extend("test " + " ".join(v) for v in vectors)
    (out / "test.txt").write_text("\n".join(lines) + "\n")
    (out / "input.sv").write_bytes(f.SOURCE.read_bytes() + b"\n// fixture\n")
    (out / "memory-models.v").write_bytes(b"// fixture\n")
    store(
        out,
        "layout",
        {
            "top": "fib_cpu",
            "clock": "clk",
            "registers": states,
            "inputs": {"reset": first, "clk": [3, 64, 1]},
            "outputs": {f"led[{i}]": [i, 64, 2] for i in range(4)},
        },
    )
    store(out, "recipe", {"top": "fib_cpu", "defines": [], "parameters": {"W": 4}})
    spec = {
        "mode": "aperture",
        "clock": [3, 64, 1],
        "inputs": "00",
        "period_gt": 20,
        "pauseAfter": 6,
        "pauseTicks": 20,
        "sampleDelay": 18,
        "expected": [{"out": f.bits(e.after.led, 4), "q": e.after.q(4)} for e in auto],
    }
    store(out, "osc", spec)
    store(
        out,
        "osc-status",
        {
            "mode": "aperture",
            "osc": True,
            "status": "PASS",
            "phase": "FINISHED",
            "errors": 0,
            "root_rises": 12,
            "qualified_edges": 12,
            "total_vectors": 12,
            "q_bits": 24,
            "paused_hold_gt": 20,
            "min_period_gt": 20,
            "max_period_gt": 20,
        },
    )
    rows = []
    for i, s in enumerate(spec["expected"]):
        rise = 100 + 20 * i + (30 if i >= 6 else 0)
        rows.append(
            {
                "edge": i,
                "segment": "run" if i < 6 else "resume",
                "rise_gt": rise,
                "fall_gt": rise + 10,
                "sample_gt": rise + 18,
                "period_gt": "" if i in (0, 6) else 20,
                "high_gt": 10,
                "low_gt": "" if i in (0, 6) else 10,
                "inputs": "00",
                "clock": "0",
                "root": "0",
                "run": int(i not in (5, 11)),
                "expected_q": s["q"],
                "observed_q": s["q"],
                "expected": s["out"],
                "observed": s["out"],
                "status": "PASS",
            }
        )
    csvfile(out, "run-trace", rows)
    csvfile(
        out,
        "clock-hold",
        [
            {
                "tick": 220 + i,
                "elapsed_gt": i,
                "clock": 0,
                "run": 0,
                "root": 0,
                "observed_q": spec["expected"][5]["q"],
                "observed": spec["expected"][5]["out"],
                "status": "PASS",
            }
            for i in range(21)
        ],
    )
    write_manual(out, "reloaded", vectors)
    stage = out / "cold" / "example"
    stage.mkdir(parents=True)
    _, y, q = vectors[-1]
    readback = [("00", y, q), ("10", y, q), ("00", y, q)]
    write_manual(stage, "retained", readback)
    store(out, "cold-program", {"samples": readback, "final_q": q})
    store(
        out,
        "report",
        {
            "top": "fib_cpu",
            "vectors": 26,
            "clock_edges": 8,
            "registers": 24,
            "game": {
                "status": "PASS",
                "vectors_per_run": 26,
                "runs": ["reloaded"],
                "cold_reload": {
                    "status": "PASS",
                    "clock_edges": 0,
                    "writes": 0,
                    "final_q": q,
                    "set_bits": q.count("1"),
                    "identical_snapshots": True,
                    "evidence": "cold/example",
                    "vectors": 3,
                },
            },
        },
    )
    return out, p, auto, vectors, spec


def test_full_trace_contract_without_project_dependencies(synthetic):
    out, p, auto, vectors, spec = synthetic
    assert f._plan(out, f.SOURCE, p, auto, vectors) == spec
    result = f._game(out, p, spec, auto, vectors)
    assert result["manual_runs"] == ["reloaded"] and result["cold_samples"] == 3
    assert result["run_edges"] == 12 and result["pause_samples"] == 21


@pytest.mark.parametrize(
    "name,index,column,bit",
    [
        ("run-trace", 0, "observed_q", 0),
        ("run-trace", 1, "observed_q", 7),
        ("run-trace", 2, "observed_q", 11),
        ("run-trace", 3, "observed_q", 12),
        ("run-trace", 4, "observed_q", 19),
        ("run-trace", 10, "observed_q", 23),
        ("run-trace", 10, "observed", 3),
        ("run-trace", 11, "segment", None),
        ("clock-hold", 7, "observed_q", 12),
        ("clock-hold", 1, "tick", None),
        ("reloaded", 9, "observed", 0),
        ("reloaded_states", 1, "observed_q", 12),
        ("reloaded_states", 8, "observed_q", 19),
        ("reloaded_states", 9, "observed_q", 23),
        ("reloaded_states", 20, "q_checked", None),
        ("reloaded_states", 1, "clock", 0),
        ("reloaded_initial", 0, "observed_q", 5),
        ("cold/example/retained_states", 1, "observed_q", 0),
        ("cold/example/retained", 1, "observed", 0),
    ],
)
def test_each_register_lamp_and_cold_read_has_its_own_check(
    synthetic, name, index, column, bit
):
    out, p, auto, vectors, spec = synthetic
    file = out / (name + ".csv")
    rows = list(csv.DictReader(file.read_text().splitlines()))
    old = rows[index][column]
    value = (
        old + "1"
        if bit is None
        else old[:bit] + str(1 - int(old[bit])) + old[bit + 1 :]
    )
    rows[index][column] = value
    # A corrupted expected column must not disguise a matching observed fault.
    if column in ("observed_q", "observed") and "expected_q" in rows[index]:
        rows[index][column.replace("observed", "expected")] = value
    csvfile(out, name, rows)
    with pytest.raises(ValueError):
        f._game(out, p, spec, auto, vectors)


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_plan",
        "input_changed",
        "swapped_probes",
        "state_order",
        "missing_edge",
        "manual_tick",
        "extra_sample",
        "wrong_code",
    ],
)
def test_missing_or_unbound_evidence_is_never_accepted(synthetic, fault):
    out, p, auto, vectors, spec = synthetic
    if fault == "wrong_plan":
        spec["expected"][0]["q"] = "0" * 24
        store(out, "osc", spec)
    if fault == "input_changed":
        (out / "input.sv").write_text("module toy; endmodule")
    if fault == "swapped_probes":
        lines = (out / "test.txt").read_text().splitlines()
        lines[7], lines[8] = lines[8], lines[7]
        (out / "test.txt").write_text("\n".join(lines))
    if fault == "state_order":
        layout = f._read(out / "layout.json")
        layout["registers"] = dict(reversed(layout["registers"].items()))
        store(out, "layout", layout)
    if fault in ("missing_edge", "manual_tick", "extra_sample"):
        path = (
            out
            / {
                "missing_edge": "run-trace.csv",
                "manual_tick": "reloaded.csv",
                "extra_sample": "reloaded_initial.csv",
            }[fault]
        )
        rows = path.read_text().splitlines()
        if fault == "missing_edge":
            rows.pop()
        if fault == "manual_tick":
            rows[2] = rows[1]
        if fault == "extra_sample":
            rows.append(rows[-1])
        path.write_text("\n".join(rows) + "\n")
    if fault == "wrong_code":
        store(
            out,
            "recipe",
            {
                "top": "fib_cpu",
                "defines": [],
                "parameters": {"LEN": 2, "CODE": 1 << 20},
            },
        )
    with pytest.raises(ValueError):
        f.configure(out, None, None)
        f._plan(out, f.SOURCE, p, auto, vectors)
        f._game(out, p, spec, auto, vectors)


@icarus
def test_plan_only_cannot_be_confused_with_a_measured_run(synthetic, capsys):
    out, *_ = synthetic
    (out / "run-trace.csv").unlink()
    args = ["--project", str(out), "--cycles", "8", "--run-edges", "12"]
    assert f.main([*args, "--plan-only"]) == 0
    assert not json.loads(capsys.readouterr().out)["game_checked"]
    assert f.main(args) == 1 and "run-trace.csv" in capsys.readouterr().err


@icarus
def test_optional_published_fib_cpu():
    out = Path(__file__).resolve().parents[1] / "build/v2/fib_cpu"
    if not (out / "fib_cpu.zip").is_file():
        pytest.skip("optional released Java CPU not bundled")
    summary = f.verify(out)
    assert summary["game_checked"] and summary["run"]["final"]["led"] == 0xDB
    assert summary["manual"]["final"]["dmem"] == (21, 21, 34)
    assert summary["game"]["samples_per_run"] == 194


@pytest.mark.parametrize(
    "bit,signal",
    [
        (0, "dmem.mem[0][0]"),
        (23, "dmem.mem[2][7]"),
        (27, "pc[3]"),
        (31, "acc[3]"),
        (43, "led[7]"),
    ],
)
def test_fault_location_uses_the_real_named_bit(bit, signal):
    with pytest.raises(ValueError) as error:
        f._expect(
            {"observed_q": "0" * bit + "1" + "0" * (43 - bit)},
            "RUN edge 17",
            observed_q="0" * 44,
        )
    assert signal in str(error.value)


def test_explicit_project_firmware_preserves_all_fifty_bits(tmp_path):
    words = f.parse_program("035,100,040,080,200")
    program = f.Program(4, words)
    assert program.code == 563087459745845
    store(
        tmp_path,
        "recipe",
        {
            "top": "fib_cpu",
            "defines": [],
            "parameters": {"W": 4, "LEN": 5, "CODE": program.code},
        },
    )
    got, overrides = f.configure(tmp_path, 4, None)
    assert got == program
    assert overrides["CODE"] == "50'h" + format(program.code, "x")
    assert f.summarize(f.execute(program, 10), program)["out"] == [10, 10]
    with pytest.raises(ValueError, match="firmware"):
        f.configure(tmp_path, 4, words[::-1])
    with pytest.raises(ValueError, match="W differs"):
        f.configure(tmp_path, 8, None)
