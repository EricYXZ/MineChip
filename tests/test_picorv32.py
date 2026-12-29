"""The real PicoRV32 front end, both boot paths and independent ISA programs."""

import base64
import json
import shutil

import pytest

from examples.picorv32 import build, demo, equivalence, firmware, prepare, qualify, simulate


@pytest.fixture(scope="module")
def core():
    return simulate.graph()


def test_pinned_sources_and_portable_workbench(core):
    assert prepare.check().read_bytes() == prepare.derive()
    assert firmware.boot().words[:2] == (0x0A500F93, 0x21F02023)
    snapshot = (firmware.HERE / "pico_board.minechip").read_text(encoding="utf8")
    assert snapshot == build.project()
    doc = json.loads(snapshot)
    assert doc["top"] == "pico_board" and doc["options"]["--schedule"] == "banked"
    assert [item["text"] for item in doc["sources"]] == [
        f.read_text(encoding="utf8") for f in firmware.sources()
    ]
    assert base64.b64decode(doc["bundle"]["trace"]).decode().splitlines() == [
        "inputs",
        *map(firmware.bits, build.manual()),
    ]
    assert core.clock == "clk"
    assert {k for k in core.state_bits if k.startswith("cpu.cpuregs[")} == {
        f"cpu.cpuregs[{i}][{j}]" for i in range(1, 32) for j in range(32)
    }
    assert len([k for k in core.state_bits if k.startswith("ram[")]) == 256


@pytest.mark.parametrize("nibble", [0, 15])
def test_scratchpad_registers_and_live_switches(core, nibble):
    rows = simulate.run([nibble << 4] * 100, core)
    qualify.check_boot(rows, nibble)
    assert [(r.event, r.data) for r in rows if r.address == 256] == [
        ("store", 255 + nibble),
        ("load", 255 + nibble),
        ("store", 345 + 2 * nibble),
        ("load", 345 + 2 * nibble),
    ]
    assert rows[12].lamps[8:] == "0000000010100101"


def test_ram_program_and_partial_word_retention(core):
    pins = build.manual()
    rows = simulate.run(pins, core)
    assert qualify.led_writes(rows) == [(48, 0x321), (60, 0x322)]
    assert [(r.cycle, r.address, r.data) for r in rows if r.event == "wait"] == [
        (37, 0, 0x32100893),
        (38, 0, 0x32100893),
    ]
    # Abort a partial overwrite. The previously committed word must survive.
    again = simulate.run(pins + [5] + [7] * 7 + [5] + [4] * 12, core)
    assert again[-1].led == 0x321 and not again[-1].trap


def test_reset_cancels_stalled_store(core):
    rows = simulate.run([0] * 12 + [8] * 3 + [1] + [0] * 14, core)
    assert [(r.event, r.address, r.data, r.led) for r in rows[12:15]] == [("wait", 512, 165, 0)] * 3
    assert qualify.led_writes(rows) == [(28, 165)]


def test_parked_ram_demo_continues_and_warm_resets_to_rom(core):
    rows = simulate.run(build.manual() + [0] * 12 + [1] + [0] * 12, core)
    start = rows[59]
    cases = list(demo.continue_cases(start, rows[60:]))
    assert cases[0] == ("0" * 9, start.lamps, start.state)
    assert len(cases) == 1 + 3 * 25
    assert all(len(q) == 1779 and len(y) == 24 for _, y, q in cases)
    assert [int(cases[i * 3][1][8:], 2) for i in (0, 12, 13, 25)] == [0x322, 0x323, 0, 0xA5]
    assert all(cases[3 * i][0][-1] == "0" and cases[3 * i - 1][0][-1] == "1" for i in range(1, 26))
    assert not any(r.trap for r in rows)


def test_x0_and_memory_mapped_bytes(core):
    # An attempted x0 write, byte stores on adjacent lanes of the LED word,
    # a readback, and a read outside the board's memory map.
    words = (
        0x12300013,  # addi x0, x0, 0x123
        0x0AB00F93,  # addi x31, x0, 0xab
        0x21F00023,  # sb x31, 0x200(x0)
        0x21F000A3,  # sb x31, 0x201(x0)
        0x20002903,  # lw x18, 0x200(x0)
        0x20802983,  # lw x19, 0x208(x0)
        0x00100073,  # ebreak
    )
    rows = simulate.run(firmware.programming(words) + [4] * 70, core)
    assert [(r.rd, r.result) for r in rows if r.rd] == [(31, 0xAB), (18, 0xABAB), (19, 0)]
    assert [(r.strobe, r.led) for r in rows if r.event == "store"] == [(1, 0xAB), (2, 0xABAB)]
    assert rows[-1].trap


def test_independent_proof_only_removes_parallel_case_hints():
    raw = prepare.ORIGINAL.read_bytes()
    normalized = equivalence.priority_source(raw)
    changed = [
        (a.strip(), b.strip())
        for a, b in zip(raw.splitlines(), normalized.splitlines(), strict=True)
        if a != b
    ]
    assert len(changed) == 16
    assert set(changed) == {
        (b"(* parallel_case, full_case *)", b""),
        (b"(* parallel_case *)", b""),
    }
    with pytest.raises(ValueError, match="hints"):
        equivalence.priority_source(normalized)


def test_independent_proof_rejects_unmatched_or_unclocked_storage():
    ports = {
        k: {"direction": direction, "bits": list(range(2, 2 + width))}
        for direction, signals in (("input", equivalence.INPUTS), ("output", equivalence.OUTPUTS))
        for k, width in signals.items()
    }
    ff = dict(type="$dlatch", connections={"CLK": [2], "D": [3], "Q": [99]})
    module = dict(ports=ports, cells={"ff": ff}, netnames={})
    with pytest.raises(ValueError, match="unexpected state"):
        equivalence.extract({"modules": {"test": module}}, "test")
    ff.update(type="$dff", parameters={"CLK_POLARITY": "0"})
    with pytest.raises(ValueError, match="rising edge"):
        equivalence.extract({"modules": {"test": module}}, "test")
    ff["parameters"]["CLK_POLARITY"] = "1"
    with pytest.raises(ValueError, match="unmatched state"):
        equivalence.extract({"modules": {"test": module}}, "test")


def test_ram_inputs_are_bounded(tmp_path):
    for seq in ([], [-1], [1 << 32], [True], [0] * 9):
        with pytest.raises(ValueError):
            firmware.programming(seq)
    words = firmware.load(firmware.HERE / "ram.S")
    for name, data in (
        ("x.bin", b"".join(x.to_bytes(4, "little") for x in words)),
        ("x.mem", b" ".join(f"{x:08x}".encode() for x in words)),
    ):
        path = tmp_path / name
        path.write_bytes(data)
        assert firmware.load(path) == words
        path.write_bytes(data + b"\xff")
        with pytest.raises(ValueError):
            firmware.load(path)


def test_pin_loaded_isa_programs(core):
    cases, edges = qualify.check_programs(core)
    assert len(cases) == 12 and edges == 1632
    assert sum(c["trap_at"] is None for c in cases) == 2


@pytest.mark.skipif(
    not (shutil.which("iverilog") and shutil.which("vvp")),
    reason="optional independent four-state simulator",
)
def test_unmodified_upstream_on_program_reset_and_stalls(core):
    rows = simulate.run([0] * 65 + build.manual() + [1] + [0] * 20, core)
    simulate.compare_icarus(core, rows)
    # Make sure the comparison would actually detect a fabricated lamp bit.
    from dataclasses import replace

    bad = replace(rows[0], lamps="1" * len(rows[0].lamps))
    with pytest.raises(ValueError, match="differ at edge 1"):
        simulate.compare_icarus(core, [bad])
