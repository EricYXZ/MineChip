"""Micro8 firmware, transition semantics, real Verilog and archived board checks."""

from __future__ import annotations

import csv
import json
import shutil
from zipfile import ZipFile

import pytest

from examples.processor import assembler as asm
from examples.processor import boards, generate, machine, proof, verify
from rededa import macro_rtl

ICARUS = pytest.mark.skipif(
    not all(shutil.which(k) for k in ("iverilog", "vvp")), reason="requires Icarus"
)
YOSYS = pytest.mark.skipif(not shutil.which("yosys"), reason="requires Yosys")
PATTERN = [1, 2, 4, 8, 16, 32, 64, 128, 127, 63, 31, 15, 7, 3, 1, 0]
EDGES = [6, 12, 18, 24, 30, 36, 42, 48, 57, 62, 67, 72, 77, 82, 87, 92]


def program():
    return asm.assemble(asm.DEFAULT.read_text(encoding="utf8"))


def test_hierarchy_code_image_and_bit_order():
    d = macro_rtl.split(asm.SOURCE, "micro8", [], allow_registers=True)
    assert [(i.path, i.kind, i.depth, i.width) for i in d.instances] == [
        ("imem", "rom", 16, 17),
        ("rf_a", "sram_1r1w", 8, 8),
        ("rf_b", "sram_1r1w", 8, 8),
        ("dmem", "sram", 8, 8),
    ]
    assert [i.reads for i in d.islands] == [["imem"], ["rf_a", "rf_b"], ["dmem"], []]
    assert d.inputs == ["reset"] and d.clock == "clk"
    assert d.outputs == machine.OUTPUT_ORDER and d.state_bits == machine.STATE_ORDER
    assert len(d.state_bits) == 204
    assert (
        d.instances[0].words
        == asm.words(program())
        == verify.image(asm.SOURCE.read_bytes())
    )
    assert asm.assemble("\n".join(str(op) for op in program())) == program()
    assert asm.packed(program()) & 0x1FFFF == 0x10001


def test_frozen_trace_has_two_complete_scans_and_retains_ram():
    report, code = verify.verify()
    assert code == program()
    assert [e["led"] for e in report["outputs"]] == PATTERN * 2
    assert [e["edge"] + 1 for e in report["outputs"]] == EDGES + [x + 93 for x in EDGES]
    assert [
        report[k]
        for k in (
            "rising_edges",
            "vectors",
            "register_writes",
            "stores",
            "loads",
            "taken",
        )
    ] == [186, 558, 106, 16, 32, 28]
    steps = list(machine.run(code, 186))
    assert {e.dest for _, _, _, e in steps if e.dest is not None} == set(range(8))
    assert [e.store for _, _, _, e in steps if e.store is not None] == list(
        range(8)
    ) * 2
    assert [e.load for _, _, _, e in steps if e.load is not None] == (
        list(range(8)) + list(reversed(range(8)))
    ) * 2
    assert {s.pc for _, _, s, _ in steps} == set(range(16))
    end = steps[-1][3].state
    assert (end.pc, end.led) == (0, 0)
    assert list(end.ram) == PATTERN[:8] and end.q() == report["final_q"]
    assert end.regs == (0, 1, 0, 128, 255, 0, 1, 0)
    with (asm.HERE / "micro8.readback.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert [r["drive"] for r in rows] == ["00", "10", "00"]
    assert all(r["expected_q"] == end.q() for r in rows)
    trace = json.loads((asm.HERE / "micro8.expected.json").read_bytes())
    for i, _, _, event in steps:
        assert trace[i] == {"q": event.state.q(), "out": machine.bits(event.state.led)}


@pytest.mark.parametrize(
    "text",
    [
        "",
        "foo r1",
        "OUT r8",
        "ADD r0, r1",
        "LD r2, r0",
        "ST [r-1], r0",
        "LDI r0, -129",
        "LDI r0, 256",
        "BNZ r1, missing",
        "BNZ r1, 16",
        "a: NOP\na: NOP",
        "NOP\n" * 17,
        "LDI r1, __import__('os')",
    ],
)
def test_assembler_rejects_illegal_or_ambiguous_inputs(text):
    with pytest.raises(ValueError):
        asm.assemble(text)


def test_forward_label_and_zero_fill():
    code = asm.assemble("LDI r7, -1\nBNZ r7, done\nLDI r7, 0\ndone: OUT r7")
    assert asm.words(code)[4:] == (0,) * 12
    assert [s.pc for _, _, s, _ in machine.run(code, 4)] == [0, 1, 3, 4]
    assert list(machine.run(code, 3))[-1][3].state.led == 255


def test_synchronous_restart_blocks_every_write_class():
    code = program()
    ram = tuple(range(8))
    regs = (3, 7, 2, 9, 14, 15, 2, 255)
    for pc in range(16):
        event = machine.step(machine.State(regs, ram, pc, 0x55), code, reset=True)
        assert event == machine.Event(machine.State(regs, ram))


@ICARUS
def test_independent_models_and_reset_windows(tmp_path):
    from rededa import dualport, hierarchy, macrogen

    verify.verify(resimulate=True)
    models = (
        f"{hierarchy.GENERIC_ROM}\n{dualport.GENERIC}\n{macrogen.GENERIC_RAM}".encode()
    )
    log = generate.simulate(asm.SOURCE.read_bytes(), models=models)
    with ZipFile(asm.HERE / "micro8.evidence.zip") as z:
        assert z.read("simulation.log").decode() == log
    # At zero-based edge 9 the CPU would store the second one-hot word.
    report = generate.generate(tmp_path, count=104, restart=9, hold=2)
    assert report["reset_at"] == 9 and report["reset_hold"] == 2
    verify.verify(tmp_path)
    with (tmp_path / "micro8.edges.csv").open(newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows[9]["instruction"] == "ST [r2], r0"
    assert [r["led"] for r in rows[9:11]] == ["0", "0"]
    assert all(r["rf_we"] == r["mem_we"] == "0" for r in rows[9:11])
    assert rows[8]["expected_q"][:192] == rows[10]["expected_q"][:192]
    assert [int(r["led"]) for r in rows[11:] if r["out_we"] == "1"] == PATTERN


@ICARUS
@pytest.mark.parametrize("top", boards.BOARDS)
def test_different_firmware_changes_actual_rom_and_computation(tmp_path, top):
    file = asm.HERE / "squares.asm"
    report = generate.generate(tmp_path, count=62, firmware=file, top=top)
    assert [e["led"] for e in report["outputs"]] == [n * n for n in range(1, 9)]
    assert report["stores"] == report["loads"] == 8
    meta, code = verify.verify(tmp_path, resimulate=True, top=top)
    assert meta == report
    assert asm.words(code) == verify.image((tmp_path / f"{top}.sv").read_bytes())
    assert asm.words(code) != asm.words(program())
    assert (tmp_path / f"{top}.sv").read_bytes() != boards.board(
        top
    ).source.read_bytes()


def test_corrupt_state_is_not_accepted_as_an_led_only_match():
    with ZipFile(asm.HERE / "micro8.evidence.zip") as z:
        rows = z.read("simulation.log").decode().splitlines()
    fields = rows[3].split()
    fields[-1] = f"{int(fields[-1], 16) ^ 1:051x}"
    rows[3] = " ".join(fields)
    with pytest.raises(ValueError, match="Q after"):
        generate.replay(program(), "\n".join(rows))


def test_assembly_proof_replays_without_icarus():
    pytest.importorskip("z3")
    report = verify.verify_proof()
    assert report["state_bits"] == 204 and report["checked_bits"] == 212


@YOSYS
@pytest.mark.parametrize("top", boards.BOARDS)
def test_fresh_transition_proof(tmp_path, top):
    pytest.importorskip("z3")
    report = proof.prove(tmp_path, top=top)
    assert (
        report["status"] == "PROVED"
        and report["checked_bits"] == len(boards.board(top).state) + 8
    )


@pytest.mark.parametrize("top", boards.BOARDS)
def test_external_measured_interface_requires_complete_observed_bits(tmp_path, top):
    # A synthetic protocol fixture, never emitted as board evidence.
    order = boards.board(top).state[::-1]
    output = machine.OUTPUT_ORDER[::-1]
    physical = {
        "inputs": {"reset": 1},
        "clock": "clk",
        "state": dict.fromkeys(order),
        "outputs": dict.fromkeys(output),
    }
    (tmp_path / "physical.json").write_text(json.dumps(physical))
    rows = []
    expected = []
    for i, _, _, e in machine.run(program(), 12):
        q = e.state.q(top)[::-1]
        led = machine.bits(e.state.led)[::-1]
        expected.append({"q": q, "out": led})
        rows.append(
            {
                "edge": i,
                "status": "PASS",
                "inputs": "00",
                "clock": "0",
                "rise_gt": 20 * i + 2,
                "fall_gt": 20 * i + 9,
                "sample_gt": 20 * i + 18,
                "observed_q": q,
                "expected_q": q,
                "observed": led,
                "expected": led,
            }
        )
    (tmp_path / "osc.json").write_text(
        json.dumps({"inputs": "00", "expected": expected})
    )
    trace = tmp_path / "run-trace.csv"
    trace.write_bytes(generate.table(rows))
    assert verify.project(tmp_path, program(), measured=True, top=top) == len(rows)
    trace.write_bytes(generate.table(rows[:-1]))
    with pytest.raises(ValueError, match="incomplete game"):
        verify.project(tmp_path, program(), measured=True, top=top)
    rows[-1]["observed_q"] = "0" * len(order)
    trace.write_bytes(generate.table(rows))
    with pytest.raises(ValueError, match="register mismatch"):
        verify.project(tmp_path, program(), measured=True, top=top)


def test_single_copy_rf_boundaries_and_all_architectural_observations():
    old, original = verify.verify()
    meta, new = verify.verify(top="micro8s")
    assert original == new and old["rom_hex"] == meta["rom_hex"]
    assert old["outputs"] == meta["outputs"]
    d = macro_rtl.split(
        boards.board("micro8s").source, "micro8s", [], allow_registers=True
    )
    assert [m.kind for m in d.instances] == ["rom", "sram_2r1w", "sram"]
    assert [m.path for m in d.instances] == ["imem", "rf", "dmem"]
    assert d.instances[0].words == asm.words(new)
    assert (
        d.inputs == ["reset"] and d.outputs == machine.OUTPUT_ORDER and d.clock == "clk"
    )
    assert d.state_bits == meta["state_order"] == boards.board("micro8s").state
    assert len(d.state_bits) == 140 and len(d.instances[1].state) == 64
    assert d.state_bits[0] == "rf.mem[0][0]" and d.state_bits[64] == "dmem.mem[0][0]"
    for suffix in (".csv", ".edges.csv", ".readback.csv"):

        def rows(top, ext=suffix):
            return list(
                csv.DictReader((asm.HERE / (top + ext)).read_text().splitlines())
            )

        for before, after in zip(rows("micro8"), rows("micro8s"), strict=True):
            q = before.pop("expected_q")
            assert q[:64] == q[64:128]
            assert after.pop("expected_q") == q[:64] + q[128:]
            assert before == after


@ICARUS
def test_single_copy_against_real_multiport_simulation(tmp_path):
    from rededa import hierarchy, macrogen, multiport

    source = boards.board("micro8s").source.read_bytes()
    models = (
        f"{hierarchy.GENERIC_ROM}\n{multiport.GENERIC}\n{macrogen.GENERIC_RAM}".encode()
    )
    log = generate.simulate(source, models=models, top="micro8s")
    with ZipFile(asm.HERE / "micro8s.evidence.zip") as z:
        assert z.read("simulation.log").decode() == log
    report = generate.generate(tmp_path, count=104, restart=9, hold=2, top="micro8s")
    assert len(report["final_q"]) == 140
    assert verify.verify(tmp_path, resimulate=True, top="micro8s")[0] == report


def test_single_copy_fresh_proof_and_shared_state_projection():
    pytest.importorskip("z3")
    report = verify.verify_proof(top="micro8s")
    assert report["state_bits"] == 140 and report["checked_bits"] == 148
    assert verify.relation() == 212
