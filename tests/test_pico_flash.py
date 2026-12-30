"""Direct-socket flash CLI, unrestricted image transport and blind oracle checks."""

from __future__ import annotations

import json
from pathlib import Path
import struct

import pytest

from minechip import flash, flash_trial, direct_socket
from rededa import closure, program_bus, program_readback, program_rom, reference_rtl_parse
from rededa.pnr import near_rom


EXAMPLE = Path(__file__).resolve().parents[1] / "examples/picorv32"
TOP = "pico_board"
ADDRESS = [f"cpu.mem_addr[{i}]" for i in range(2, 8)]
PANEL = [f"panel[{i}]" for i in range(24)]
SWITCHES = ["reset", "prog", "boot_ram", "stall", *(f"nibble[{i}]" for i in range(4)), "clk"]
WORDS = tuple(0xFFFFFFFF ^ (k * 0x04000001) for k in range(64))


def test_raw_images_do_not_limit_instruction_words_or_silently_change_bits(tmp_path):
    original, _, count = flash.load_image(EXAMPLE / "boot.S", target="raw")
    assert count == 64 and original.verilog() == (EXAMPLE / "program.sv").read_text()
    ram, text, count = flash.load_image(EXAMPLE / "ram.S", target="raw")
    assert count == 4 and ram.words[4:] == (0x13,) * 60 and ".pad 64" in text
    for ext, blob in (
        ("bin", struct.pack("<64I", *WORDS)),
        ("hex", b"".join(f"{w:08X}\n".encode() for w in WORDS)),
        ("S", b"".join(f".word 0x{w:08x}\n".encode() for w in WORDS)),
    ):
        path = tmp_path / f"program.{ext}"
        path.write_bytes(blob)
        image, canonical, count = flash.load_image(path, target="raw")
        assert count == 64 and tuple(image.words) == WORDS and ".word " in canonical
        assert image.binary() == struct.pack("<64I", *WORDS)
        with pytest.raises(ValueError, match="unsupported Vex flash"):
            flash.load_image(path)
    with pytest.raises(ValueError, match="unsigned"):
        direct_socket.validate([*WORDS[:63], True])


def test_only_an_exact_assembly_source_is_attached_to_the_signed_boot_image(tmp_path):
    program = EXAMPLE / "program.sv"
    rtl = program.read_bytes()
    words = flash.load_image(EXAMPLE / "boot.S", target="raw")[0].words
    assert near_rom._boot(tmp_path, rtl + b" ", words, [program], replay=False) is None
    assert not list(tmp_path.iterdir())
    receipt = near_rom._boot(tmp_path, rtl, words, [program], replay=False)
    assert receipt == flash.digest(EXAMPLE / "boot.S")
    assert near_rom._boot(tmp_path, rtl, words, None, replay=True) == receipt
    listing = tmp_path / "boot.lst"
    listing.write_bytes(listing.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="listing differs"):
        near_rom._boot(tmp_path, rtl, words, None, replay=True)


def test_distributed_flash_needs_a_complete_signed_port_map():
    ports = dict(status="PASS", outputs=24, inputs=8, clocks=1, run=1, contacts=34)
    assert direct_socket._ports(dict(distributed_io=True, pads=ports))
    for k in ports:
        wrong = dict(ports, **{k: 0})
        assert not direct_socket._ports(dict(distributed_io=True, pads=wrong))
    assert not direct_socket._ports(dict(distributed_io=True, pads=ports, lamp_panel={"size": [4, 6]}))


def test_blind_trial_replay_binds_samples_and_receipt(tmp_path, monkeypatch):
    report = dict(archive_sha256="archive", game=dict(edges=4, updates=2, lab="flash_test"))
    monkeypatch.setattr(flash_trial, "plan", lambda root, archive, edges: dict(edges=edges))
    row = [0, "run", 24, 28, "", 4, "", 31, 1, 0, 0, "0", "0", "0", "1", "1", "PASS"]
    monkeypatch.setattr(flash_trial, "validate", lambda *args: ([row], dict(edges=4, updates=2)))
    path = tmp_path / "run-trace.csv"
    path.write_text(flash_trial.TRACE + "\n" + ",".join(map(str, row)) + "\n", encoding="ascii")
    assert flash_trial.replay(tmp_path, tmp_path, report)["updates"] == 2
    report["game"]["updates"] += 1
    with pytest.raises(ValueError, match="receipt"):
        flash_trial.replay(tmp_path, tmp_path, report)
    report["game"]["updates"] -= 1
    path.write_text(path.read_text().replace("PASS", "FAIL"))
    with pytest.raises(ValueError, match="trace"):
        flash_trial.replay(tmp_path, tmp_path, report)


def test_pico_frozen_reference_matches_every_q_for_factory_and_replacement_rom(tmp_path):
    from examples.picorv32 import firmware, simulate
    from rededa import redproof

    g = simulate.graph()
    modules = reference_rtl_parse.parse_modules(firmware.sources())
    _, spec, payload = near_rom._reference(modules, TOP, {}, g.state_bits)
    (tmp_path / "firmware/socket").mkdir(parents=True)
    (tmp_path / "firmware/socket/gold.json").write_bytes(redproof._bytes(payload))
    flash.write(tmp_path / "osc.json", dict(registers=[dict(name=k) for k in g.state_bits]))
    flash.write(tmp_path / "closure.json", dict(top=TOP))
    flash.write(tmp_path / "program-rom.json", dict(address_q=spec["address"]))
    factory = flash_trial.expected(tmp_path, spec["words"], 62)
    reference = simulate.run([0] * 62, g)
    for (_, _, q, lamps), row in zip(factory, reference, strict=True):
        assert (q, lamps) == (row.state, row.lamps)
    words = flash.load_image(EXAMPLE / "ram.S", target="raw")[0].words
    alternative = list(flash_trial.expected(tmp_path, words, 40))
    assert [int(alternative[i - 1][3][8:], 2) for i in (13, 25, 37)] == [0x321, 0x322, 0x323]
    assert sum((a ^ b).bit_count() for a, b in zip(spec["words"], words, strict=True)) == 378


@pytest.mark.parametrize(
    "name,payload",
    [
        ("bad.S", b".word 0x100000000"),
        ("bad.asm", b".word -1"),
        ("empty.hex", b""),
        ("long.bin", b"\xff" * 260),
        ("partial.bin", b"\xff" * 255),
        ("bad.mem", b"1234567g\n"),
    ],
)
def test_malformed_images_are_rejected(tmp_path, name, payload):
    path = tmp_path / name
    path.write_bytes(payload)
    with pytest.raises(ValueError):
        flash.load_image(path, target="raw")


def test_hardware_identity_binds_both_miters_and_the_full_mask(tmp_path):
    folder = tmp_path / "firmware/socket"
    folder.mkdir(parents=True)
    (tmp_path / "layout.json").write_bytes(b"{}")
    (tmp_path / "route.json").write_bytes(b"{}")
    (tmp_path / "firmware/program.hex").write_bytes(b"00000000\n" * 64)
    (tmp_path / "firmware/program.bin").write_bytes(bytes(256))
    (folder / "gold.json").write_bytes(b"{}")
    (folder / "redproof.trace").write_bytes(b"trace")
    digest = flash.digest(tmp_path / "firmware/program.hex")
    pins = dict(address_q=ADDRESS, direct=True, socket=True)
    flash.write(tmp_path / "program-rom.json", pins)
    proof = dict(
        status="PROVED",
        top=TOP,
        data_bits=40,
        state_bits=1779,
        checked_bits=1809,
        miter_sha256="3" * 64,
        evidence_sha256=flash.digest(folder / "redproof.trace"),
    )
    socket = dict(
        format="minechip/direct-socket-1",
        status="PROVED",
        top=TOP,
        checked_bits=1809,
        free_instruction_bits=32,
        address_bits=6,
        miter=proof["miter_sha256"],
        program_sha256=digest,
        binary_sha256=flash.digest(tmp_path / "firmware/program.bin"),
        assembly_sha256=None,
        projected_address=ADDRESS,
        rtl_sha256="a" * 64,
        cpu_sha256=flash.digest(folder / "gold.json"),
    )
    timing = dict(contacts=2048, hold_rt=4, skew_rt=0)
    rom = dict(
        status="PASS",
        socket=socket,
        program_sha256=digest,
        read_bits=2048,
        used_data_bits=list(range(32)),
        all_masks_timing=timing,
    )
    approval = dict(
        top=TOP,
        drc="PASS",
        lvs="PASS",
        dust=0,
        formal=dict(
            status="PROVED", checked_bits=1803, scope="single_clock_induction", rtl_sha256="a" * 64
        ),
        lamp_panel=dict(size=[4, 6]),
        pads=dict(status="PASS", outputs=24, inputs=8, clocks=1, run=1, contacts=34),
        program_rom=rom,
    )

    def sign():
        flash.write(folder / "binding.json", socket)
        flash.write(folder / "redproof.json", proof)
        approval["bindings"] = closure._bindings(tmp_path)
        flash.write(tmp_path / "signoff.json", approval)
        flash.write(
            tmp_path / "closure.json",
            dict(
                top=TOP,
                status="LAYOUT_PROVED",
                signoff_sha256=flash.digest(tmp_path / "signoff.json"),
            ),
        )
        return flash.hardware(tmp_path, world=False)

    assert sign()["socket_miter"] == socket["miter"]
    for record, key, bad in (
        (proof, "data_bits", 39),
        (socket, "checked_bits", 1803),
        (socket, "projected_address", list(reversed(ADDRESS))),
        (rom, "used_data_bits", list(range(31))),
        (timing, "contacts", 2047),
        (timing, "hold_rt", 0),
        (timing, "skew_rt", 1),
    ):
        old = record[key]
        record[key] = bad
        with pytest.raises(ValueError, match="direct socket"):
            sign()
        record[key] = old


def test_frozen_oracle_replays_replacement_image_and_original_address_labels(tmp_path):
    source = tmp_path / "test.sv"
    source.write_text(
        """module source(input wire clk,output reg [7:2] mem_addr);
        always @(posedge clk) mem_addr<=mem_addr+1;
        endmodule
        module table64(input wire [5:0] index, output wire [31:0] bits);
        assign bits={26'b0,index};
        endmodule
        module pico_board(input wire clk,output wire [23:0] panel);
          wire [7:2] addr;
          wire [31:0] data;
          source cpu(clk,addr);
          table64 firmware(addr,data);
          assign panel=data[23:0] ^ {16'b0,data[31:24]};
        endmodule
        """,
        encoding="ascii",
    )
    modules = reference_rtl_parse.parse_modules([source])
    _, spec, payload = near_rom._reference(modules, TOP, {}, ADDRESS)
    assert spec["words"] == list(range(64))
    (tmp_path / "firmware/socket").mkdir(parents=True)
    flash.write(tmp_path / "firmware/socket/gold.json", payload)
    flash.write(tmp_path / "osc.json", dict(registers=[dict(name=n) for n in ADDRESS]))
    flash.write(tmp_path / "closure.json", dict(top=TOP))
    flash.write(tmp_path / "program-rom.json", dict(address_q=ADDRESS))
    observed = list(flash_trial.expected(tmp_path, WORDS, 67))
    for i, (addr, word, state, panel) in enumerate(observed, 1):
        assert addr == i % 64 == int(state[::-1], 2)
        assert word == WORDS[addr]
        assert int(panel[::-1], 2) == (word & 0xFFFFFF) ^ (word >> 24)


@pytest.mark.parametrize("copper", [0, 1, 6])
def test_monitor_gets_probe_coordinates_and_types_but_no_firmware_or_expected_values(
    tmp_path, copper
):
    keys = [
        dict(name=n, kind="clock" if n == "clk" else "input", contact=[i, 0, 1])
        for i, n in enumerate(SWITCHES)
    ]
    lamps = [dict(name=n, kind="output", contact=[i, 0, 2]) for i, n in enumerate(PANEL)]
    run = dict(name="RUN", kind="run", contact=[0, 0, 0])
    flash.write(tmp_path / "pin-map.json", dict(pins=[*keys, *lamps, run]))
    flash.write(
        tmp_path / "closure.json",
        dict(
            top=TOP,
            status="CLOSED",
            lamp_panel=dict(size=[4, 6]),
            timing=dict(sample_gt=120),
            clock=dict(status="PASS", period_gt=80, sample_delay_gt=72),
        ),
    )
    regs = [dict(name=f"Q{i}") for i in range(1779)]
    osc = dict(
        registers=regs,
        clock=keys[-1]["contact"],
        run=run["contact"],
        root=[0, 1, 0],
        period_gt=80,
        expected=["excluded"],
    )
    flash.write(tmp_path / "osc.json", osc)
    paths = {
        r["name"]: dict(storage="locked_repeater", q=[i, 1, 2])
        if i < 1248
        else dict(master=[i, 0, 0])
        for i, r in enumerate(regs)
    }
    for i in range(1248, 1248 + copper):
        paths[f"Q{i}"] = dict(storage="copper_bulb", q=[i, 1, 2], read=[i, 1, 3])
    flash.write(tmp_path / "report.json", dict(clock_paths=paths))
    pins = dict(
        address_probes=[[i, 2, 2] for i in range(6)], data_probes=[[i, 3, 3] for i in range(32)]
    )
    flash.write(tmp_path / "program-rom.json", pins)
    (tmp_path / "test.txt").write_text(
        "".join(f"state {i} 1 2\n" for i in range(len(regs))), encoding="ascii"
    )
    cfg = flash_trial.plan(tmp_path, "a" * 64, 16)
    assert cfg["stateKinds"] == "r" * 1248 + "b" * 531
    assert len(cfg["lamps"]) == 24 and len(cfg["switches"]) == 9
    assert not {"expected", "program", "words", "registers"}.intersection(cfg)
    if copper:
        point = paths["Q1248"]["q"]
        paths["Q1248"]["q"] = [1248, 5, 2]
        flash.write(tmp_path / "report.json", dict(clock_paths=paths))
        with pytest.raises(ValueError, match="primary copper probe"):
            flash_trial.plan(tmp_path, "a" * 64, 16)
        paths["Q1248"]["q"] = point
    paths["Q0"]["q"] = [4, 4, 4]
    flash.write(tmp_path / "report.json", dict(clock_paths=paths))
    with pytest.raises(ValueError, match="locked memory probe"):
        flash_trial.plan(tmp_path, "a" * 64, 16)


def test_mask_description_tracks_origin_changes_and_rejects_reordered_bits():
    spec = dict(
        format="minechip/program-rom-1",
        x=160,
        y=78,
        address_z=list(range(-2, 29, 6)),
        data_z=list(range(32, 95, 2)),
        socket=True,
        direct=True,
    )
    tile = program_rom.make(WORDS, **{k: spec[k] for k in ("x", "y", "address_z", "data_z")})
    spec.update(
        inputs=tile["inputs"], outputs=tile["outputs"], address_probes=[], data_probes=[], rails=[]
    )
    program_bus.translate(spec, 3, -7)
    _, low, high = program_readback._pins(json.dumps(spec).encode())
    assert low == (33, 78, -9) and high == (163, 84, 87)
    mask = spec["mask"]
    assert mask["word_0_x"] + mask["word_step_x"] * 63 == 35
    assert mask["mask_y"] == 83 and mask["bit_z"] == list(range(25, 88, 2))
    mask["bit_z"].reverse()
    with pytest.raises(ValueError, match="mask map"):
        program_readback._pins(json.dumps(spec).encode())


def test_binary_reflash_and_readback_preserve_all_nonmask_blocks(tmp_path, monkeypatch):
    from test_program_patch import META, parked, source

    board = tmp_path / "board"
    (board / "firmware").mkdir(parents=True)
    boot = flash.load_image(EXAMPLE / "boot.S", target="raw")[0]
    world = board / "pico_board.zip"
    source(tmp_path, parked(words=boot.words)).rename(world)
    (board / "firmware/program.hex").write_bytes(boot.hex().encode("ascii"))
    (board / "firmware/boot.S").write_bytes((EXAMPLE / "boot.S").read_bytes())
    geom = dict(
        x=META["x"],
        y=META["y"],
        address_z=[z - 1 for z in META["address_z"]],
        data_z=[z - 1 for z in META["data_z"]],
    )
    tile = program_rom.make(boot.words, **geom)
    for block in tile["blocks"]:
        block[2] += 1
    pins = dict(**META, socket=True, direct=True, address_probes=[], data_probes=[])
    pins["mask"] = program_bus.mask_map(pins)
    flash.write(board / "program-rom.json", pins)
    flash.write(board / "layout.json", dict(top=TOP, program_rom=pins, blocks=tile["blocks"]))
    identity = dict(
        top=TOP,
        cpu_sha256="a" * 64,
        source_sha256=flash.digest(world),
        layout_sha256=flash.digest(board / "layout.json"),
        pin_map_sha256=flash.digest(board / "program-rom.json"),
    )
    monkeypatch.setattr(flash, "hardware", lambda *args, **kwargs: identity)
    raw = tmp_path / "program.bin"
    raw.write_bytes(struct.pack("<64I", *WORDS))
    output = tmp_path / "burn"
    assert flash.main([str(board), str(raw), "--out", str(output), "--world"]) == 0
    result = flash.verify_burn(board, output)
    assert result["status"] == "BURNED" and result["game"]["status"] == "NOT_RUN"
    assert result["changed_bits"] == sum((a ^ b).bit_count() for a, b in zip(WORDS, boot.words))
    assert (output / "firmware/boot.S").is_file()
    assert flash.digest(world) == identity["source_sha256"]
    saved = program_readback.readback(output)
    assert saved["assembly"] == "PASS" and saved["words"] == list(WORDS)
    socket = dict(
        program_sha256=result["program_sha256"],
        binary_sha256=flash.digest(output / "firmware/program.bin"),
        assembly_sha256=flash.digest(output / "firmware/boot.S"),
    )
    rom = dict(
        depth=64, width=32, mask_torches=result["mask_torches"], assembly="PASS", socket=socket
    )
    contract = dict(program_rom=rom, bindings={"program-rom.json": identity["pin_map_sha256"]})
    verification = dict(
        program_rom=rom,
        program_readback=saved,
        archive=dict(sha256=result["archive_sha256"]),
        clock=dict(
            edges=40,
            program_rom=dict(status="PASS", samples=40, program_sha256=result["program_sha256"]),
        ),
    )
    closure.direct_readback(contract, verification)
    for field in ("hex_sha256", "binary_sha256", "assembly_sha256", "pin_map_sha256"):
        old, saved[field] = saved[field], "0" * 64
        with pytest.raises(ValueError, match="saved mask differ"):
            closure.direct_readback(contract, verification)
        saved[field] = old
