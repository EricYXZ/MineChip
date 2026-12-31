"""Commissioning order, signed input binding and independent startup diagnostics."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from tools.hybrid4 import byte_lab_arm as arm, byte_lab_board as boards
from tools.hybrid4 import byte_lab_observe as direct, cold, lab_io as io


@pytest.fixture(scope="module")
def voltage():
    board = boards.Board("B")
    phases = direct.workload()
    current, _, air = cold._stage(board.fixture, [p.pins for p in phases])
    return board, phases, current, air


def test_reference_last_moves_only_the_physical_scales(voltage):
    board, phases, base, air = voltage
    old = tuple(base.late)
    new, script, protocol = arm.arm(board, base, air)
    refs = {p for p, _, _ in protocol["references"]}
    assert len(protocol["references"]) == len(refs) == 88
    assert len(old) == 64 and tuple(base.late) == old
    assert new == replace(base, late=sorted(refs | set(old)))
    assert new.blocks is base.blocks and new.vectors is base.vectors
    assert len(new.late) == protocol["second_batch"] == 152
    assert protocol["first_batch"] + 152 == len(new.blocks)
    assert protocol["original_install_sha256"] != protocol["revised_install_sha256"]
    assert [r for r in script.splitlines() if r.startswith("observe ")] == [
        "observe " + phase.drive for phase in phases
    ]
    assert not any(r.startswith(("test ", "program ")) for r in script.splitlines())
    with pytest.raises(ValueError, match="already armed"):
        arm.arm(board, new, air)
    damaged = replace(base, blocks=dict(base.blocks))
    damaged.blocks[next(iter(refs))] = "air"
    with pytest.raises(ValueError, match="changed a drive"):
        arm.arm(board, damaged, air)


def test_bad_scale_or_ambiguous_reader_is_invalid(voltage):
    board, *_ = voltage
    p, value, q = arm._references(board)[0]
    changed = SimpleNamespace(**vars(board))
    changed.width = board.width
    changed.union = dict(board.union)
    changed.union[p] = "constant", (), value ^ 1, 0
    with pytest.raises(ValueError, match="differs from electrical"):
        arm._references(changed)
    changed.union = dict(board.union)
    changed.union["foreign"] = board.union[q]
    with pytest.raises(ValueError, match="ambiguous reference"):
        arm._references(changed)


def test_startup_preserves_real_mismatch_without_feeding_answers(voltage, tmp_path):
    board, phases, *_ = voltage
    initial = phases[0]
    probes = board.comparators + board.locks
    expected = board.values(initial)
    raw = [format(expected[p], "x") for p in probes]
    refs = arm._references(board)
    reader = refs[0][-1]
    q = next(iter(board.q.values()))
    assert q != reader and expected[q] == 0
    raw[probes.index(reader)] = format(expected[reader] ^ 1, "x")
    raw[probes.index(q)] = "7"
    (tmp_path / "initial.csv").write_text(
        f"tick,inputs,observed,pending_ticks,quiet_gt\n262,{initial.drive},{'0011' * 8},0,96\n",
        encoding="ascii",
    )
    sample = f"359,{initial.drive},,{'0011' * 8},{''.join(raw)}\n"
    path = tmp_path / "samples.csv"
    path.write_text("tick,inputs,expected,observed,cell_power_hex\n" + sample, encoding="ascii")
    report = arm.startup(tmp_path, board, initial, dict(references=refs))
    assert report["nonzero_q"] == 1
    assert report["initial_lamps"] == report["first_lamps"] != report["desired_lamps"]
    assert {p for p, _, _ in report["comparator_mismatches"]} == {q, reader}
    assert report["full_sample_sha256"] == io.sha("".join(raw))
    path.write_text(path.read_text(encoding="ascii").replace(",,", ",0,"), encoding="ascii")
    with pytest.raises(ValueError, match="blind full-array"):
        arm.startup(tmp_path, board, initial, dict(references=refs))


def test_assembly_rejects_injected_action_replacement_and_extra_barrier():
    source = "setblock 0 1 2 minecraft:glass\n# @settle\nsetblock 1 1 2 minecraft:lever\n"
    assert arm._commands(source)[1, 1, 2] == ("lever", True)
    for changed in (
        source * 2,
        source.replace("setblock", "summon", 1),
        source.replace("1 1 2", "0 1 2"),
    ):
        with pytest.raises(ValueError):
            arm._commands(changed)


def test_read_only_triage_distinguishes_real_q_bus_and_lamp_failures(tmp_path):
    board = SimpleNamespace(
        comparators=["q", "diode", "dac"],
        locks=[],
        q={(0, 0): "q"},
        width=4,
        outputs=["l0", "l1", "l2", "l3"],
        electrodes={(0, "bus"): "junction"},
        union={"junction": ("max", ("diode",), 0, 0), "diode": ("compare", ("q",), -1, 1)},
        raw=SimpleNamespace(probes={("packed", "d", 0): "dac"}),
        values=lambda phase: dict(q=0, diode=0, dac=0, junction=0),
    )
    phase = SimpleNamespace(drive="0", words=(0,), lamps="0000")
    (tmp_path / "samples.csv").write_text(
        "tick,inputs,expected,observed,cell_power_hex\n"
        "1,0,,1000,110\n2,0,,1000,010\n3,0,,1000,000\n"
        "4,0,,0000,003\n5,0,,0000,000\n",
        encoding="ascii",
    )
    d = arm._phases(tmp_path, board, [phase] * 5)
    assert d["correct_from_phase"] == 4
    assert d["counts"]["lamp"] == 3
    assert d["distribution"] == dict(
        wrong_stored_state=1,
        correct_q_wrong_adc_input=1,
        correct_q_and_bus_wrong_lamps=1,
        internal_only=1,
        matched=1,
    )
    with pytest.raises(ValueError):
        arm._phases(tmp_path, board, [phase] * 4)
