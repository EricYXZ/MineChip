"""Assembled image, real ROM cut, direct PC connection and observed VexRiscv execution."""

from copy import copy
import hashlib
import json
import struct
import subprocess

import pytest

from examples.falling import well8
from examples.frontend.serv_trace.generate import simulate
from examples.vexrom import assembler, generate, source
from examples.vexrom import flash_trace, socket
from examples.vexrom.observe import Observer
from rededa import rv32_profile
from rededa.rtl import read_design


def test_two_pass_labels_comments_and_signed_operands():
    image = assembler.assemble("""
      /* commented: addi x1, x0, 1
         misleading */ first: jal x0, last   # forward label
      addi x1, x0, -2048 ; signed lower limit
      slli x31, x31, /* bit 31 */ 31

      last: sw x1, -4(x2) // signed byte displacement
      jal x0, first
    """)
    assert image.words == (0x00C0006F, 0x80000093, 0x01FF9F93, 0xFE112E23, 0xFF1FF06F)
    assert image.lines[0][0] == 3 and image.lines[-1][0] == 8
    assert assembler.assemble("a: b: jal x0, a").words == (0x0000006F,)
    with pytest.raises(ValueError, match="exactly 64"):
        image.verilog()


@pytest.mark.parametrize(
    "bad",
    [
        "jal x0, missing",
        "jal x0, 2",
        "jal x1,1048576",
        "sw x0, 2048(x31)",
        "addi x1, x0, -2049",
        "slli x1,x1,32",
        "sw x32,0(x0)",
        "addi x1,,2",
        "add x1,x0,x0",
        "a: addi x1,x0,1\na: jal x0,a",
        ".pad 65, sw x0,0(x0)",
        "/* not closed",
        "/* valid */\n.pc 0x100",
    ],
)
def test_assembler_rejects_malformed_input_with_line_number(bad):
    with pytest.raises(ValueError, match="line [0-9]+:"):
        assembler.assemble(bad)


def test_image_all_64_addresses_and_little_endian_bytes(tmp_path):
    img = assembler.assemble(assembler.SOURCE.read_text(encoding="utf8"))
    old = tuple(v for v, _ in well8.firmware(*well8.DEFAULT))
    assert source.words() == img.words == old + (0x10002623,) * 29
    assert img.words[0] == 0x0F300093 and img.words[16] == 0x0FC00093
    assert img.words[34] == 0xF79FF06F
    assembler.emit(img, tmp_path)
    assert (tmp_path / "program.bin").read_bytes() == struct.pack("<64I", *img.words)
    assert (tmp_path / "program.hex").read_bytes() == source.HEX.read_bytes()
    assert (tmp_path / "program.sv").read_bytes() == source.ROM.read_bytes()
    assert len((tmp_path / "program.lst").read_text().splitlines()) == 65
    text = img.verilog()
    assert "$readmem" not in text and "initial" not in text
    g = read_design([source.ROM], "program_rom", case_style="parallel")
    assert not g.state_bits and list(g.inputs) == [f"addr[{i}]" for i in range(6)]
    for i, word in enumerate(img.words):
        output, state = simulate(g, f"{i:06b}"[::-1], "")
        assert not state and int(output[::-1], 2) == word


def test_adapter_sources_are_derived_and_reject_changed_bytes(tmp_path, monkeypatch):
    full = source.sources()
    external = source.open_sources()
    assert full[0] == external[0] and full[1] == source.ROM
    assert full[-1].read_bytes() == source.board_bytes()
    assert external[-1].read_bytes() == source.board_bytes(True)
    assert b"program_rom imem" in source.board_bytes()
    assert b"program_rom imem" not in source.board_bytes(True)
    assert b"10002623" not in source.board_bytes()
    for name, call in [
        ("BOARD", source.sources),
        ("OPEN", source.open_sources),
        ("ROM", source.words),
        ("HEX", source.words),
    ]:
        with monkeypatch.context() as ctx:
            original = getattr(source, name)
            copy_path = tmp_path / original.name
            copy_path.write_bytes(original.read_bytes() + b"\n")
            ctx.setattr(source, name, copy_path)
            with pytest.raises(ValueError, match="deterministic"):
                call()


@pytest.fixture(scope="module")
def observer():
    return Observer()


def test_open_rom_receives_32_independent_bits_and_retains_actual_pc(observer):
    g = read_design(
        source.open_sources(),
        source.TOP,
        defines=source.DEFINES,
        adder="prefix",
        case_style="parallel",
    )
    assert len(g.state_bits) == 2057 and list(g.state_bits) == list(observer.graph.state_bits)
    assert list(g.inputs) == [*observer.graph.inputs, *(f"rom_data[{i}]" for i in range(32))]
    assert not g.unused_inputs
    for board in (observer.graph, g):
        assert all(
            board.net_names[f"pc_word[{i}]"] == board.state_bits[n]
            for i, n in enumerate(source.ADDRESS_Q)
        )
    ports = copy(g)
    ports.outputs = {name: g.net_names[name] for name in (f"instruction[{i}]" for i in range(32))}
    for raw in [0, 0xFFFFFFFF, 0xDEADBEEF, *[1 << i for i in range(32)]]:
        inst, _ = simulate(ports, "0" * 8 + f"{raw:032b}"[::-1], "0" * len(ports.state_bits))
        assert int(inst[::-1], 2) == raw


@pytest.mark.parametrize(
    "patch,edges,valid,executed",
    [
        (None, 94, 0, "0f300093"),
        ((0xFC, 0xF3), 98, 15, "0fc00093"),
    ],
)
def test_rom_retires_the_assembled_program(
    tmp_path, observer, monkeypatch, patch, edges, valid, executed
):
    def forbidden(*args, **kwargs):
        raise AssertionError("external process or prebuilt firmware on native ROM path")

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(well8, "firmware", forbidden)
    info = generate.generate(tmp_path, patches=patch, observer=observer)
    assert info["rising_edges"] == edges and info["upstream_recording"]["status"] == "PASS"
    reads = info["rom_reads"]
    assert len(reads) == 43 and len(info["writes"]) == 32
    assert [r["pc"] for r in info["retired"]] == [*range(0, 140, 4), 0]
    assert reads[0]["raw"] == "0f300093" and reads[0]["instruction"] == executed
    assert reads[16]["raw"] == "0fc00093"
    assert all(r["valid"] == valid for r in reads)
    assert [r["address"] for r in reads[35:38]] == [35, 36, 37]
    assert all(int(r["raw"], 16) == source.words()[r["address"]] for r in reads)
    assert info["writes"][30]["cleared"]
    assert info["hex_sha256"] == hashlib.sha256(source.HEX.read_bytes()).hexdigest()
    assert (tmp_path / "program.bin").stat().st_size == 256


@pytest.mark.parametrize(
    "pulse,mask,effective", [(0x03, 1, 0xF0), (0x07, 2, 0x03), (0x0B, 4, 0xF3), (0x0F, 8, 0xF3)]
)
def test_single_zero_patch_only_changes_one_nibble(observer, pulse, mask, effective):
    # A zero payload must still set a valid bit. A normal reset preserves it.
    rows, log = observer.run([pulse, 1] + [0] * 24, stop_writes=1)
    fetches = [
        dict(edge=int(i), pc=int(pc, 16), word=word)
        for i, pc, word in (
            line.split()[1:] for line in log.splitlines() if line.startswith("FETCH ")
        )
    ]
    first = observer.reads(rows, dict(fetches=fetches))[0]
    assert first["valid"] == mask and first["raw"] == "0f300093"
    assert int(first["instruction"], 16) == (effective << 20) | 0x93


def test_player_decodes_a_physical_mask_and_rejects_a_removed_torch(tmp_path):
    from examples.vexrom import replay
    from rededa import program_rom

    geometry = dict(x=117, y=72, address_z=[20, 28, 38, 46, 58, 68], data_z=list(range(72, 136, 2)))
    tile = program_rom.make(source.words(), **geometry)
    mapping = {k: f"q{i}" for i, k in enumerate(source.ADDRESS_Q)}
    meta = dict(
        format="minechip/program-rom-1",
        **geometry,
        address_q=list(mapping.values()),
        inputs=tile["inputs"],
        outputs=tile["outputs"],
        size=tile["size"],
        mask_bits=2048,
        address_probes=[[118, 72, z] for z in geometry["address_z"]],
        data_probes=[[-12, 78, z] for z in geometry["data_z"]],
    )
    file = tmp_path / "layout.json"

    def check():
        # Place the ROM descriptor after the large block array to cross parser chunks.
        file.write_text(json.dumps(dict(**tile, program_rom=meta)), encoding="utf8")
        return replay.decode_layout(file, meta, mapping)

    read = check()
    assert read["torches"] == 454 and read["words"] == replay.image()["words"]
    assert read["words"][34] == "f79ff06f"
    bit0 = [read["x"] - 2, read["y"] + 5, read["dataZ"][0]]
    wire = next(b for b in tile["blocks"] if b[:3] == bit0)
    assert wire[3] == "redstone_torch"
    tile["blocks"].remove(wire)
    with pytest.raises(ValueError, match="torches"):
        check()


def test_physical_sampling_precedes_fetch_and_rejects_mixed_ticks(observer, tmp_path):
    from examples.vexrom import replay
    from examples.vexriscv import replay as viewer

    measurement = tmp_path / "measured"
    measurement.mkdir()
    info = generate.generate(tmp_path / "cpu", observer=observer)
    rows = json.loads((tmp_path / "cpu" / "edges.json").read_bytes())
    run = viewer._trace(info, rows)
    run["rom"] = replay.bus(info, rows)
    phase = [f"q{n}" for n in range(6)]
    names = list(reversed(phase))
    physical = dict(words=replay.image()["words"], addressQ=phase)
    clock = ["edge,sample_gt,observed_q,status"]
    records = ["edge,sample_gt,address,word"]
    for edge, addr in enumerate(run["rom"]["post"]):
        clock.append(f"{edge},{300 + 20 * edge},{addr:06b},PASS")
        records.append(f"{edge},{300 + 20 * edge},{addr},{physical['words'][addr]}")
    (measurement / "run-trace.csv").write_text("\n".join(clock))
    path = measurement / "rom-reads.csv"

    def check():
        path.write_text("\n".join(records))
        return replay.observed(measurement, names, physical, run)

    report = check()
    assert report["samples"] == 94 and report["fetches"] == 43
    assert run["rom"]["reads"][0]["edge"] == 3
    assert run["rom"]["observed"][2][:2] == [0, "0f300093"]
    assert run["rom"]["observed"][3][0] == 1
    original = records[4]
    for corrupt in (
        "3,361,1,10102023",
        "3,360,1,10102022",
        "3,360,0,0f300093",
        original + ",extra",
    ):
        records[4] = corrupt
        with pytest.raises(ValueError, match="physical ROM sample"):
            check()
    records[4] = original
    run["rom"]["reads"][0]["raw"] = "0fc00093"
    with pytest.raises(ValueError, match="preceding"):
        check()


def test_program_viewer_keeps_raw_words_separate_from_the_patched_cpu(monkeypatch):
    from examples.vexriscv import replay as viewer
    from examples.vexrom import replay

    def forbidden(*args, **kwargs):
        raise AssertionError("external tool reached from ROM replay")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    data = replay.dataset()
    boot, patched = data["runs"]
    assert data["top"] == "vex_rom8" and data["fullQ"] == 2057
    assert data["rom"]["words"] == source.HEX.read_text().splitlines()
    assert boot["rom"]["reads"][0]["raw"] == patched["rom"]["reads"][0]["raw"] == "0f300093"
    assert patched["rom"]["reads"][0]["instruction"] == "0fc00093"
    assert "observed" not in boot["rom"] and "rom" not in data["board"]
    page = viewer.render(data)
    assert 'id="romMask"' in page and 'data-command="edit"' in page and 'id="zoom"' in page
    assert "<script src=" not in page and "connect-src 'none'" in page


@pytest.fixture(scope="module")
def cartridge():
    return flash_trace.Observer()


def test_flash_sources_are_reproducible_and_the_instruction_word_is_open(cartridge):
    assert socket.open_sources() == [socket.CPU, socket.OPEN]
    assert socket.core_bytes() == socket.CPU.read_bytes()
    assert socket.board_bytes() == socket.OPEN.read_bytes()
    graph = cartridge.graph
    assert not graph.unused_inputs and len(graph.inputs) == 40
    assert list(graph.inputs)[8:] == [f"rom_data[{i}]" for i in range(32)]
    assert all(name in graph.state_bits for name in socket.ADDRESS_Q)
    assert all(graph.outputs[name] == graph.state_bits[name] for name in graph.outputs)
    assert len(graph.outputs) == 128 and len(graph.state_bits) == 467


def test_flash_guard_covers_every_jump_target_and_invalid_machine_words(cartridge):
    """Run the extracted RTL guard on the whole 64 x 64 jump space and overflows."""
    from random import Random
    from examples.falling.native8 import _settle

    ref = cartridge.ref
    output = cartridge.taps["instruction"]
    needed = set(output)
    for dest, _, args in reversed(ref.gates):
        if dest in needed:
            needed.update(args)
    gates = [gate for gate in ref.gates if gate[0] in needed]
    data = [ref.inputs[f"rom_data[{i}]"] for i in range(32)]
    pc = [ref.state[name] for name in socket.ADDRESS_Q]
    values = {"0": 0, "1": 1, "x": 2, "z": 2}
    values.update(dict.fromkeys(ref.state.values(), 0))
    values.update(dict.fromkeys(ref.inputs.values(), 0))

    def guard(address, word):
        for pins, value in ((pc, address), (data, word)):
            values.update((pin, value >> i & 1) for i, pin in enumerate(pins))
        _settle(gates, values)
        result = sum(values[pin] << i for i, pin in enumerate(output))
        assert result == (word if rv32_profile.kind(word, address) else 0x13)
        return result

    for delta in range(-64, 65):
        word = assembler.assemble(f"jal x0,{delta * 4}").words[0]
        for address in range(64):
            assert guard(address, word) == (word if 0 <= address + delta < 64 else 0x13)

    words = assembler.assemble("""
        addi x3, x1, -2048
        addi x1, x2, 2047
        slli x3, x3, 31
        slli x2, x0, 0
        sw x0, 0x100(x0)
        sw x1, 0x104(x0)
        sw x2, 0x108(x0)
        sw x3, 0x10c(x0)
        sw x2, 0x110(x0)
    """).words
    for word in words:
        assert guard(0, word) == word
        for bit in range(32):
            guard(16, word ^ (1 << bit))

    bad = assembler.assemble("""
        addi x4,x0,1
        addi x3,x9,-1
        slli x4,x3,13
        sw x4,0x100(x0)
        sw x2,0x100(x1)
        sw x0,0x114(x0)
        sw x0,0x102(x0)
        jal x3,4
        jal x0,-4
    """).words
    for word in (*bad, 0, 0xFFFFFFFF, 0x02001013, 0x0020006F):
        assert rv32_profile.kind(word, 0) is None and guard(0, word) == 0x13
        with pytest.raises(ValueError, match="word 0"):
            socket.validate([word, *source.words()[1:]])
    rng = Random(4029)
    for _ in range(512):
        guard(rng.randrange(64), rng.getrandbits(32))
    for word in (-1, 1 << 32, True, None):
        assert rv32_profile.kind(word, 0) is None
    with pytest.raises(ValueError, match="64"):
        socket.validate(source.words()[:-1])


def test_one_machine_two_programs_and_the_unmodified_core(cartridge, tmp_path, monkeypatch):
    """The full Vex two-state source acts as a separate processor oracle."""

    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected external compiler or frame table")

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(well8, "firmware", forbidden)
    full = flash_trace.Observer(full_core=True)
    graph = cartridge.graph
    boot = assembler.assemble(assembler.SOURCE.read_text(encoding="utf8"))
    alt = assembler.assemble(flash_trace.PAIRED.read_text(encoding="utf8"))
    assert alt.words[2] == 0x0380006F and alt.words[48] == 0xF41FF06F
    xor = [a ^ b for a, b in zip(boot.words, alt.words, strict=True)]
    assert sum(bool(x) for x in xor) == 50 and sum(x.bit_count() for x in xor) == 229
    assert sum(x.bit_count() for x in alt.words) == 343
    for label, image, pair, edges in [
        ("boot", boot, None, 94),
        ("panel", boot, (0xFC, 0xF3), 98),
        ("paired", alt, None, 98),
    ]:
        out = tmp_path / label
        result = flash_trace.generate(out, image=image, observer=cartridge, patches=pair)
        assert cartridge.graph is graph and result["rising_edges"] == edges
        stimulus = flash_trace.prior.switches(pair, 0, edges)[:edges]
        _, log, reads = full.run(image.words, stimulus)
        assert (
            log == (out / "simulation.log").read_text(encoding="ascii")
            and reads == result["rom_reads"]
        )
        assert len(result["writes"]) == 32 and result["writes"][30]["cleared"]
        assert result["q_transitions"] > 0
        assert (out / "rom-reads.csv").read_text().count("\n") == len(reads) + 1
        if image is boot:
            assert len(reads) == 43 and len(result["retired"]) == 36
            assert result["upstream_recording"]["status"] == "PASS"
            assert reads[0]["raw"] == "0f300093"
            assert reads[0]["instruction"] == ("0fc00093" if pair else "0f300093")
        else:
            assert len(reads) == 47 and len(result["retired"]) == 37
            assert result["upstream_recording"] is None
            assert [r["pc"] for r in result["retired"]] == [0, 4, 8, *range(64, 196, 4), 0]
            assert [r["rd"] for r in result["rf"]] == [0, 1, 2, 3, 1]
            assert [w["address"] for w in result["writes"]] == [
                0x100,
                0x108,
                *([0x10C, 0x104] * 14),
                0x110,
                0x100,
            ]
            assert [(w["edge"] + 1, w["led"]) for w in result["writes"][-3:]] == [
                (86, 0xFF5A << 112),
                (88, 0x5A << 120),
                (98, 0x0F0A),
            ]

    arithmetic = assembler.assemble("""
        loop: addi x1,x0,-1
        slli x2,x1,0
        addi x2,x2,-2048
        slli x3,x2,31
        sw x3,256(x0)
        addi x1,x2,2047
        sw x1,264(x0)
        jal x0,loop
        .pad 64,addi x0,x0,0
    """)
    edges, log, reads = cartridge.run(arithmetic.words, [0] * 98)
    assert full.run(arithmetic.words, [0] * 98)[1:] == (log, reads)
    events = flash_trace.check(log, edges, arithmetic, reads)
    assert [w["data"] for w in events["writes"]] == [0x80000000, 0xFFFFFFFE]


def test_program_address_wrap_and_protected_non_addi_slots(cartridge):
    image = assembler.assemble("jal x0,252\n.pad 63,addi x0,x0,0\njal x0,-252")
    rows, log, reads = cartridge.run(image.words, [0x73, 0x77, 1] + [0] * 84)
    assert reads[0]["valid"] == 3 and reads[0]["raw"] == reads[0]["instruction"]
    events = flash_trace.check(log, rows, image, reads)
    assert [r["pc"] for r in events["retired"][:4]] == [0, 252, 0, 252]
    image = assembler.assemble(".pad 64, addi x0,x0,0")
    rows, log, reads = cartridge.run(image.words, [0] * 90)
    result = flash_trace.check(log, rows, image, reads)
    assert [r["pc"] for r in result["retired"][62:66]] == [248, 252, 0, 4]
    assert not result["writes"]


def test_burn_viewer_checks_both_source_bytes_and_the_physical_edit_ledger(tmp_path):
    """Synthetic receipts exercise viewer validation only, without a playable archive."""
    from examples.vexrom import replay

    project, out = tmp_path / "master", tmp_path / "burn"
    project.mkdir()
    fw = out / "firmware"
    fw.mkdir(parents=True)

    def record(path, data):
        path.write_bytes(json.dumps(data).encode("utf8"))

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    src = flash_trace.PAIRED.read_bytes()
    alt = assembler.assemble(src.decode("utf8"))
    (fw / "well.S").write_bytes(src)
    (fw / "program.hex").write_bytes(alt.hex().encode("ascii"))
    (fw / "program.bin").write_bytes(alt.binary())
    (fw / "well.lst").write_bytes(alt.listing().encode("utf8"))
    for folder in (project, out):
        (folder / "vex_flash8.zip").write_bytes(("test digest only / " + folder.name).encode())
        (folder / "program-rom.json").write_bytes(b"{}")
    record(project / "route.json", {"fixture": True})
    pin_sha = digest(project / "program-rom.json")
    archive, original = [digest(p / "vex_flash8.zip") for p in (out, project)]
    hex_sha, binary_sha = digest(fw / "program.hex"), digest(fw / "program.bin")
    route = digest(project / "route.json")
    record(
        project / "signoff.json",
        dict(bindings={"route.json": route}, program_rom=dict(socket=dict(miter="fixture"))),
    )
    m = dict(x=150, y=44, dataZ=list(range(100, 164, 2)), torches=454)
    ctx = dict(
        closure=dict(status="CLOSED", archive_sha256=original),
        board=dict(projected=dict(cpuSHA256="test-cpu"), rom=m),
    )
    saved = dict(
        format="minechip/program-readback-1",
        status="PASS",
        archive_kind="zip",
        archive_sha256=archive,
        pin_map_sha256=pin_sha,
        word_count=64,
        width=32,
        program_source="firmware/program.hex",
        firmware_hex_sha256=hex_sha,
        command_blocks_in_scanned_box=0,
        world_datapack_files=0,
        words=list(alt.words),
        assembly="PASS",
        assembly_sha256=digest(fw / "well.S"),
        hex_sha256=hex_sha,
        binary_sha256=binary_sha,
        mask_torches=343,
    )
    record(out / "readback.json", saved)
    changes = []
    for i, (old, new) in enumerate(zip(source.words(), alt.words, strict=True)):
        for j in range(32):
            if (old ^ new) >> j & 1:
                changes.append(
                    dict(
                        row=i,
                        bit=j,
                        position=[148 - 2 * i, 49, 100 + 2 * j],
                        before=old >> j & 1,
                        after=new >> j & 1,
                    )
                )
    changed = sorted({v["row"] for v in changes})
    ticks = [v for v in changes if v["row"] == 0]
    ledger = dict(
        format="minechip/program-patch-1",
        status="PASS",
        source_sha256=original,
        archive_sha256=archive,
        before_hex_sha256=digest(source.HEX),
        hex_sha256=hex_sha,
        binary_sha256=binary_sha,
        before_mask_torches=454,
        mask_torches=343,
        changed_words=changed,
        changed_bits=229,
        changes=changes,
        added=59,
        removed=170,
        selected_address=0,
        scheduled_tick_count=len(ticks),
        scheduled_ticks=ticks,
    )
    record(out / "changes.json", ledger)
    manifest = dict(
        format="minechip/flash-1",
        top=socket.TOP,
        status="BURNED",
        source_sha256=original,
        archive_sha256=archive,
        cpu_sha256="test-cpu",
        route_sha256=route,
        program_sha256=hex_sha,
        pin_map_sha256=pin_sha,
        socket_miter="fixture",
        mask_torches=343,
        changed_words=changed,
        changed_bits=229,
        scheduled_tick_count=len(ticks),
        game={"status": "NOT_RUN"},
    )
    record(out / "flash.json", manifest)
    image, info, receipt = replay.replacement(project, out, ctx)
    assert image == alt and not receipt["verified"] and info["ones"] == 343
    assert receipt["changedBits"] == 229 and receipt["removed"] == 170
    for update in (
        {"status": "VERIFIED"},
        {"changed_bits": 230},
        {"cpu_sha256": "another-cpu"},
        {"source_sha256": "another-master"},
        {"archive_sha256": "another-burn"},
    ):
        record(out / "flash.json", {**manifest, **update})
        with pytest.raises(ValueError):
            replay.replacement(project, out, ctx)
    record(out / "flash.json", manifest)
    changes[2]["position"][0] += 1
    record(out / "changes.json", ledger)
    with pytest.raises(ValueError, match="difference"):
        replay.replacement(project, out, ctx)
    changes[2]["position"][0] -= 1
    record(out / "changes.json", ledger)
    (fw / "well.S").write_bytes(src + b"\n")
    with pytest.raises(ValueError, match="source"):
        replay.replacement(project, out, ctx)


def test_trial_reader_validates_each_source_row_against_native_q_and_rom(
    cartridge, tmp_path, monkeypatch
):
    """Mock only the observer transport. No game, evidence folder or external process."""
    import csv
    from examples.vexriscv import replay as viewer
    from examples.vexrom import replay
    from minechip import flash_trial

    alt = assembler.assemble(flash_trace.PAIRED.read_text(encoding="utf8"))
    summary = flash_trace.generate(tmp_path / "rtl", image=alt, observer=cartridge, count=16)
    rows = json.loads((tmp_path / "rtl" / "edges.json").read_bytes())
    run = viewer._trace(summary, rows)
    run["rom"] = replay.bus(summary, rows, alt.words)
    run["burn"] = {"archive": "test-only"}
    words = [f"{v:08x}" for v in alt.words]
    installed = dict(words=words, addressQ=list(socket.ADDRESS_Q))
    ctx = dict(
        names=summary["q_order"],
        pinNames=summary["output_order"],
        spec={"period_gt": 100, "sampleDelay": 90},
    )

    def table(name, header, items):
        with (tmp_path / name).open("w", newline="", encoding="ascii") as stream:
            writer = csv.writer(stream)
            writer.writerow(header.split(","))
            writer.writerows(items)

    def put(name, doc):
        (tmp_path / name).write_bytes(json.dumps(doc).encode("utf8"))

    put(
        "play-status.json",
        dict(status="PASS", samples=16, run_transitions=2, archive_sha256="test-only"),
    )
    put("readback.json", dict(words=alt.words))
    table("initial-rom.csv", "sample_gt,address,word", [[50, 0, words[0]]])
    cells = []
    addresses = []
    oracle = []
    for i, (addr, row) in enumerate(zip(run["rom"]["post"], rows, strict=True)):
        gt = 100 + i * 100
        q, led = row["q_after"], row["expected_bits"]
        cells.append([i, gt, gt + 50, gt + 90, "0" * 9, q, led])
        addresses.append([i, gt + 90, addr, words[addr]])
        oracle.append((addr, alt.words[addr], q, led))
    table("raw-trace.csv", "edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed", cells)
    table("rom-reads.csv", "edge,sample_gt,address,word", addresses)
    monkeypatch.setattr(flash_trial, "expected", lambda *args: oracle)
    cfg = dict(period=100, delay=90, edges=16, archive="test-only", width=len(ctx["names"]))
    records, info = flash_trial.validate(tmp_path, tmp_path, tmp_path, cfg)
    put("flash.json", dict(game=info))

    def check():
        table("run-trace.csv", flash_trial.TRACE, records)
        return viewer._burn_game(tmp_path, ctx, summary, rows, run, installed)

    result = check()
    assert result["samples"] == 16 and result["fetches"] == len(run["rom"]["reads"])
    assert len(run["observed"]) == 16 and run["observed"][11][0] == 0xF0A
    records[3][7] += 1
    with pytest.raises(ValueError, match="CPU or clock"):
        check()
    records[3][7] -= 1
    table("initial-rom.csv", "sample_gt,address,word", [[50, 0, "0f300093"]])
    with pytest.raises(ValueError, match="wrong original"):
        check()


def test_vex_ab_compares_every_clock_including_waits(cartridge, tmp_path):
    from copy import deepcopy
    from examples.vexrom import ab

    base = ab._native(tmp_path / "cpu", cartridge, edges=18)
    shadow = deepcopy(base)
    # Two real state encodings may toggle differently at the same edge.
    shadow["samples"][0][1] += 1
    result, rows = ab.compare("factory", base, shadow)
    assert len(rows) == result["edges"] == 18
    assert result["a"]["q_flips"] + 1 == result["b"]["q_flips"]
    assert result["both_measured"] == 0 and rows[0]["a_sample"] == "rtl"
    assert rows[3]["a_fetch_pc"] == "0x00000000" and rows[3]["b_instruction"] == "0x0F300093"
    assert rows[11]["a_mmio"] == "0x100" and rows[11]["b_data"] == "0x000000F3"
    for kind, key, value in (
        ("fetches", "word", "deadbeef"),
        ("rf", "rd", 3),
        ("retired", "pc", 4),
        ("writes", "byte_en", 7),
    ):
        bad = deepcopy(shadow)
        bad[kind][0][key] = value
        with pytest.raises(ValueError, match=kind):
            ab.compare("factory", base, bad)
    shadow["samples"][1][0] = "1" * 32
    with pytest.raises(ValueError, match="rise 2, lamps"):
        ab.compare("factory", base, shadow)
    with pytest.raises(ValueError, match="outside evidence"):
        ab.run(tmp_path / "old" / "forbidden", old=tmp_path / "old")
    with pytest.raises(ValueError, match="finished projects"):
        ab.measure(game=True)
