"""Exercise the assembled MMIO loop, its instruction guard and VexRiscv itself."""

import csv
import hashlib
from io import StringIO
from itertools import accumulate, cycle, islice
import json
from random import Random

import pytest

from examples.snake import cpu, trace_cpu
from examples.vexriscv import prepare as upstream
from examples.vexrom import assembler as well_assembler
from rededa import rv32_assembler, rv32_profile
from rededa.rtl import read_design

snake_profile = rv32_profile.load("rv32-load-store")


def assemble(text):
    return rv32_assembler.assemble(text).words


def test_checked_core_assembly_and_jump(monkeypatch, tmp_path):
    assert cpu.sources() == [cpu.CPU, cpu.PROFILE]
    assert cpu.ADDRESS_Q == tuple(f"cpu.iBus_cmd_rData_pc[{bit}]" for bit in range(2, 8))
    image = cpu.image()
    assert image.words == (
        (0x10002623,)
        + (0x10002083, 0x10402103, 0x002081B3, 0x10302423) * 15
        + (0xF11FF06F, 0x13, 0x13)
    )
    assert snake_profile.validate(image.words) == image.words
    assert len(image.binary()) == 256
    assert image.binary()[:8] == bytes.fromhex("2326001083200010")
    assert assemble("a: LW x31, -4(x4)\nADD x1,x31,x0\njal x0,a") == (
        0xFFC22F83,
        0x000F80B3,
        0xFF9FF06F,
    )
    for code in ("add x1,x0,x0", "lw x1,0x100(x0)"):
        with pytest.raises(ValueError, match="line 1"):
            well_assembler.assemble(code)
        assert rv32_profile.kind(assemble(code)[0], 0) is None
    changed = tmp_path / "core.v"
    changed.write_bytes(cpu.CPU.read_bytes().replace(b"decode_MEMORY_STORE", b"bad_store", 1))
    monkeypatch.setattr(cpu, "CPU", changed)
    with pytest.raises(ValueError, match="differs"):
        cpu.sources()


@pytest.mark.parametrize(
    "bad",
    [
        "add x1,x2",
        "add x1,x0,x32",
        "add 2,x0,x0",
        "add x4,,x2",
        "lw x2,0x100",
        "lw x1,2048(x0)",
        "lw x1,-2049(x0)",
        "lw x32,4(x1)",
    ],
)
def test_invalid_assembly(bad):
    with pytest.raises(ValueError, match="line 1"):
        assemble(bad)


@pytest.mark.parametrize(
    "code",
    [
        "lw x0, 0x100(x0)",
        "lw x4, 0x100(x0)",
        "lw x1, 0x108(x0)",
        "lw x2, 0x104(x3)",
        "sw x1, 0x100(x0)",
        "sw x1, 0x108(x1)",
        "sw x4, 0x108(x0)",
        "addi x1, x4, 0",
        "slli x1, x1, 0",
        "add x1, x1, x4",
        "jal x0, -4",
        "jal x0, 256",
        "jal x1, 0",
    ],
)
def test_illegal_image_never_reaches_the_socket(code):
    (word,) = assemble(code)
    assert snake_profile.kind(word, 0) is None
    with pytest.raises(ValueError, match="word 0"):
        snake_profile.validate([word] + [19] * 63)


def test_invalid_word_or_pc():
    for value in (False, True, -1, 1 << 32, "0x13", None):
        assert snake_profile.kind(value, 0) is None
        assert snake_profile.kind(19, value) is None
    with pytest.raises(ValueError, match="64 instruction words"):
        snake_profile.validate([19] * 63)
    with pytest.raises(ValueError, match="word 63"):
        snake_profile.validate([19] * 63 + [assemble("jal x0,4")[0]])


def _cases():
    # All legal immediates/register tuples, plus forbidden opcodes and a
    # sign/target cross product. The DUT below is synthesized from the SV.
    for imm in range(4096):
        for rd in range(4):
            for rs1 in range(4):
                yield imm << 20 | rs1 << 15 | rd << 7 | 0x13, imm % 64
    for rd in range(32):
        for rs1 in range(32):
            for rs2 in range(32):
                yield rs2 << 20 | rs1 << 15 | rd << 7 | 0x33, rs2
    for offset in range(4096):
        for reg in (0, 1, 2, 3, 4, 31):
            yield offset << 20 | reg << 7 | 0x2003, offset % 64
            yield (offset >> 5) << 25 | reg << 20 | (offset & 31) << 7 | 0x2023, offset % 64
    for disp in range(-65, 66):
        (word,) = assemble(f"jal x0, {4 * disp}")
        for addr in range(64):
            yield word, addr
    for i, word in enumerate(cpu.image().words):
        for bit in range(32):
            yield word ^ (1 << bit), i
    rng = Random(443)
    for _ in range(2048):
        yield rng.getrandbits(32), rng.getrandbits(6)


def _column(rows, bit):
    # Each integer bit is one independent vector. Pack bytes so that checking
    # every immediate does not require 150,000 separate compiler evaluations.
    return int.from_bytes(bytes(v >> bit & 1 for v in rows), "little")


def test_synthesized_sv_guard_matches_software_on_contact_vectors():
    graph = read_design([cpu.PROFILE], "snake_profile", frontend="native")
    assert not graph.state_bits and len(graph.inputs) == 38 and len(graph.outputs) == 32
    tests = iter(_cases())
    checked = 0
    while chunk := list(islice(tests, 4096)):
        checked += len(chunk)
        x = [word | address << 32 for word, address in chunk]
        expected = [word if snake_profile.kind(word, pc) else 19 for word, pc in chunk]
        ones = int.from_bytes(b"\1" * len(chunk), "little")
        values = {1: ones}
        values.update((pin, _column(x, i)) for i, pin in enumerate(graph.inputs.values()))

        def bit(k):
            return values[abs(k)] ^ (ones if k < 0 else 0)

        for pin, (op, args) in graph.nodes.items():
            if op == "OR":
                values[pin] = 0
                for k in args:
                    values[pin] |= bit(k)
            elif op == "XOR":
                values[pin] = bit(args[0]) ^ bit(args[1])
            else:
                assert op in ("TRUE", "IN")
        for i, pin in enumerate(graph.outputs.values()):
            assert bit(pin) == _column(expected, i), f"error at instruction bit {i}"
    assert checked > 150000


@pytest.fixture(scope="module")
def cores():
    return trace_cpu.Processor(), trace_cpu.Processor(full=True)


@pytest.mark.parametrize(("waits", "count"), [(False, 100), (True, 17)])
def test_real_pipeline_reads_memory_adds_and_loops(cores, waits, count):
    image = cpu.image()
    target, original = (trace_cpu.execute(g, image, count, stalls=waits) for g in cores)
    high = trace_cpu.compare(target, original)
    report = trace_cpu.verify(target, count, image)
    assert len(high) == report["jumps"] == (count - 1) // 15
    assert all(r["pc"] == 256 and r["word_address"] == 0 for r in high)
    assert report["loads"] == 2 * count and report["stores"] == count + 1
    assert bool(report["bus_waits"]) == bool(report["load_waits"]) == waits
    if not waits:
        assert report["first_step_edge"] == 21 and report["step_intervals"] == [14, 17]
        assert report["edges"] == 1425 and report["retired"] == 406
    # A corrupt bit on even one acknowledged read, writeback or memory
    # transaction must invalidate the independent cross-check.
    for key, row in [
        ("db_in", next(r for r in original if r["ack"] and not r["we"])),
        ("writeBack_PC", next(r for r in original if r["writeBack_arbitration_isFiring"])),
        ("db_out", next(r for r in original if r["ack"] and r["we"])),
    ]:
        row[key] ^= 1
        with pytest.raises(ValueError, match="full CPU disagrees"):
            trace_cpu.compare(target, original)
        row[key] ^= 1


def test_different_firmware_uses_the_same_core_and_immediates(cores):
    image = rv32_assembler.assemble("""
        loop: lw x3,0x100(x0)
        addi x2,x0,-1
        add x1,x3,x2
        sw x1,0x108(x0)
        jal x0,loop
        .pad 64, addi x0,x0,0
        """)
    target, full = (trace_cpu.execute(g, image, 6, stalls=True) for g in cores)
    trace_cpu.compare(target, full)
    written = [r["db_out"] for r in target if r["ack"] and r["we"]]
    assert written == [(trace_cpu.inputs(index)[0] - 1) & 0xFFFF_FFFF for index in range(6)]


def test_guard_checked_exhaustively_and_replayed(tmp_path):
    report = trace_cpu.prove_guard(tmp_path / "guard")
    assert report["status"] == report["replay"] == "PROVED"
    assert report["inputs"] == 38 and report["bits"] == 32


def test_short_firmware_one_jump_per_step(cores):
    image = rv32_assembler.assemble((cpu.HERE / "short.S").read_text(encoding="utf-8"))
    target, full = (trace_cpu.execute(g, image, 17, stalls=True) for g in cores)
    assert trace_cpu.compare(target, full) == []
    report = trace_cpu.verify(target, 17, image)
    assert report["jumps"] == 16 and report["loads"] == 34 and report["stores"] == 18
    assert report["first_step_edge"] > 0 and report["load_waits"] > 0
    # A delayed ACK can follow a posted store or the next branch. Verify
    # every prefix terminating on ACK, including the first two-cycle delay.
    for count, edge in enumerate(report["step_edges"], 1):
        trace_cpu.verify(target[:edge], count, image)


@pytest.mark.parametrize("waits", [False, True])
def test_cached_full_x1_writeback_and_low_byte_positions(cores, waits):
    image = trace_cpu.firmware("cached")
    assert image.words == (
        (0x10002623, 0x10002083)
        + (0x10402103, 0x001100B3, 0x10102423) * 20
        + (0xF11FF06F, 0x13)
    )
    target, full = (trace_cpu.execute(g, image, 100, stalls=waits) for g in cores)
    high = trace_cpu.compare(target, full)
    # The upstream prefetcher sees two words of the next page during a flush.
    # The final immediate store ends the trace between these two fetches.
    prefetch = [(256, 0), (260, 1)] * 5
    assert [(r["pc"], r["word_address"]) for r in high] == (prefetch if waits else prefetch[:-1])
    result = trace_cpu.verify(target, 100, image)
    assert result["first_step_edge"] == (24 if waits else 21)
    assert result["edges"] == (1410 if waits else 1221)
    assert result["step_intervals"] == ([14] if waits else [12, 15])
    assert result["jumps"] == (5 if waits else 4)
    assert result["retired"] == (307 if waits else 305)
    assert result["loads"] == result["stores"] == 101
    assert result["bus_waits"] == (197 if waits else 0)
    # Calculate each prefix without relying on the oracle's inputs(), the
    # measured head line after the initial read, or any result from the CPU.
    deltas = list(islice(cycle([1, 8, -1, -8, 0, 127, -128, 17]), 100))
    expected = list(accumulate((d % 256 for d in deltas), initial=251))[1:]
    positions = [n % 256 for n in list(accumulate(deltas, initial=251))[1:]]
    assert result["accumulator"] == dict(
        head_reads=1, delta_reads=100, seed=251, x1_u32=expected, mmio_u8=positions
    )
    assert (expected[-1], positions[-1]) == (10171, 187)
    assert [r["db_out"] for r in target if r["ack"] and r["db_addr"] == 0x108] == expected
    trial = "backpressure" if waits else "direct"
    published = json.loads((cpu.HERE / "evidence" / "cpu-cached.json").read_bytes())[trial]
    assert published["full_speculative_prefetch"] == high
    assert {key: published[key] for key in result} == result
    # Rebuild the published row stream, including cycles without a transaction.
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    fields = [*trace_cpu.BUS, *trace_cpu.CORE]
    writer.writerow(["edge", "full_pc_byte", *fields])
    for i, (row, original) in enumerate(zip(target, full, strict=True), 1):
        writer.writerow([i, original["pc"], *(row[key] for key in fields)])
    assert published["trace_sha256"] == hashlib.sha256(stream.getvalue().encode()).hexdigest()
    # Check the retirement cut at both sides of the first and last branches.
    for n in (1, 19, 20, 21, 80, 81, 99):
        trace_cpu.verify(target[: result["step_edges"][n - 1]], n, image)
    if not waits:
        store = target[result["step_edges"][2] - 1]
        wb = next(
            r for r in target if r["_zz_1"] and r["lastStageRegFileWrite_payload_data"] == 515
        )
        # A damaged high bit is invisible to the game, but must still fail.
        for row, key, bit, error in [
            (store, "db_out", 31, "CPU arithmetic"),
            (store, "db_out", 0, "8-bit MMIO"),
            (wb, "lastStageRegFileWrite_payload_data", 8, "writeback dependency"),
        ]:
            row[key] ^= 1 << bit
            with pytest.raises(ValueError, match=error):
                trace_cpu.verify(target, 100, image)
            row[key] ^= 1 << bit


@pytest.mark.parametrize("name", ["short", "snake", "cached"])
def test_published_cpu_trials_bind_current_machine_words(name):
    data = json.loads((cpu.HERE / "evidence" / f"cpu-{name}.json").read_bytes())
    image = rv32_assembler.assemble((cpu.HERE / (name + ".S")).read_text(encoding="utf-8"))
    assert data["top"] == cpu.TOP and data["status"] == "PASS"
    assert data["upstream"] == upstream.REVISION
    assert data["full_core_sha256"] == hashlib.sha256(upstream.prepare()).hexdigest()
    assert data["program_sha256"] == hashlib.sha256(image.hex().encode()).hexdigest()
    assert data["core_sha256"] == hashlib.sha256(cpu.CPU.read_bytes()).hexdigest()
    assert data["guard_sha256"] == hashlib.sha256(cpu.PROFILE.read_bytes()).hexdigest()
    assert (
        data["guard_proof"]["spec_sha256"]
        == hashlib.sha256(trace_cpu.GUARD_SPEC.encode()).hexdigest()
    )
    assert data["guard_proof"]["status"] == data["guard_proof"]["replay"] == "PROVED"
    for run in ("direct", "backpressure"):
        result = data[run]
        assert result["steps"] == len(result["step_edges"]) == 100
        jumps = {"short": 99, "snake": 6, "cached": 4 if run == "direct" else 5}
        assert result["init_writes"] == 1 and result["jumps"] == jumps[name]
        assert result["step_edges"][-1] == result["edges"]
