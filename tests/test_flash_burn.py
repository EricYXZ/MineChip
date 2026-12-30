"""End-to-end software tests on an isolated, multi-chunk saved fixture."""

from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from minechip import flash, flash_trial
from rededa import socket_proof, rv32_profile, fabric, program_bus
from test_program_patch import META, parked, source


TOP = "vex_flash8"
SNAKE = "vex_snake"
ARCHIVE = TOP + ".zip"
CODE = Path(__file__).resolve().parents[1] / "examples" / "vexrom"


def test_roundtrip_assembly_binary_and_hex(tmp_path):
    for name in ("well.S", "paired.S"):
        original, text, count = flash.load_image(CODE / name)
        assert len(original.words) == count == 64 and text
        for ext, blob in (("bin", original.binary()), ("hex", original.hex().encode())):
            f = tmp_path / f"program.{ext}"
            f.write_bytes(blob)
            image, canonical, count = flash.load_image(f)
            assert count == 64 and "jal x0," in canonical
            assert image.words == original.words
    small = tmp_path / "small.s"
    small.write_text("again: addi x1, x0, -1\njal x0, again")
    image, text, count = flash.load_image(small)
    assert count == 2 and image.words[2:] == (0x13,) * 62 and ".pad 64" in text


@pytest.mark.parametrize(
    "name,code",
    [
        ("bad.bin", b"ab"),
        ("empty.hex", b""),
        ("bad.hex", b"0000001Z\n"),
        ("bad.s", b"addi x4, x0, 0"),
        ("bad.s", b"jal x0, -4"),
        ("bad.bin", b"\x13\0\0\0" * 65),
        ("bad.mem", b"00000013\n" * 65),
        ("bad.asm", b"sw x0, 0(x0)"),
        ("wrong.sv", b"00000013"),
    ],
)
def test_fail_closed(tmp_path, name, code):
    f = tmp_path / name
    f.write_bytes(code)
    with pytest.raises(ValueError):
        flash.load_image(f)


def test_firmware_independent_fingerprint_and_physical_cut():
    names = [f"rom_data[{i}]" for i in range(32)]
    regs = [f"pc{i}" for i in range(6)]

    def mapped(word, socket):
        c = fabric.Circuit(dict(zip(names, range(10, 42))), dict(zip(regs, range(50, 56))), "clk")
        c = program_bus.bind(
            c, dict(data=names, projected_address=regs, words=[word] * 64, socket=socket)
        )
        assert not c.inputs and len(c.sources) == 38
        return c.as_dict()

    assert mapped(0, True) == mapped(1, True)
    assert mapped(0, False) != mapped(1, False)
    rails = [(i, 23, 4) for i in range(32)]
    phy = SimpleNamespace(
        ids=dict(zip(rails, range(1, 33))),
        graph={"nodes": {i: ["NOT", [70]] for i in range(1, 33)}, "inputs": {}},
    )
    port = socket_proof._cut(phy, dict(rails=rails), dict(data=names))
    assert port["inputs"] == dict(zip(names, range(1, 33)))
    assert all(u == ["IN", []] for u in port["nodes"].values())
    assert not phy.graph["inputs"] and phy.graph["nodes"][1][0] == "NOT"
    with pytest.raises(ValueError):
        socket_proof._cut(phy, dict(rails=[rails[0]] * 32), dict(data=names))


def test_burn_uses_only_released_mask_without_rtl(tmp_path, monkeypatch):
    board = tmp_path / "frozen"
    board.mkdir()
    original = source(tmp_path, parked())
    original.rename(board / ARCHIVE)
    flash.write(board / "program-rom.json", META)
    identity = dict(
        top=TOP,
        cpu_sha256="a" * 64,
        source_sha256=flash.digest(board / ARCHIVE),
        pin_map_sha256=flash.digest(board / "program-rom.json"),
    )
    monkeypatch.setattr(flash, "hardware", lambda _, **kw: identity)
    (board / "firmware").mkdir()
    (board / "firmware/program.hex").write_bytes((CODE / "program.hex").read_bytes())
    from rededa import program_rom

    geometry = dict(
        x=META["x"],
        y=META["y"],
        address_z=[v - 1 for v in META["address_z"]],
        data_z=[v - 1 for v in META["data_z"]],
    )
    tile = program_rom.make(flash.load_image(CODE / "well.S")[0].words, **geometry)
    for row in tile["blocks"]:
        row[2] += 1
    pins = dict(**META, socket=True, address_probes=[], data_probes=[])
    flash.write(board / "layout.json", dict(top=TOP, program_rom=pins, blocks=tile["blocks"]))
    identity["layout_sha256"] = flash.digest(board / "layout.json")
    import rededa.weave

    monkeypatch.setattr(rededa.weave, "build", lambda *a, **kw: pytest.fail("unexpected synthesis"))
    out = tmp_path / "burn"
    light = tmp_path / "projections"
    portable = flash.burn(board, CODE / "paired.S", light)
    assert portable["status"] == "EXPORTED" and not (light / ARCHIVE).exists()
    assert (light / "exports" / "vex_flash8.litematic").is_file()
    assert flash.verify_burn(board, light) == portable
    projection = light / "exports" / "vex_flash8.litematic"
    before = projection.read_bytes()
    conflict = light / "changes.json"
    conflict.write_text("saved by user")
    with pytest.raises(ValueError, match="existing burn file"):
        flash.add_world(board, light)
    assert conflict.read_text() == "saved by user"
    conflict.unlink()
    binary = light / "firmware" / "program.bin"
    code = binary.read_bytes()
    binary.write_bytes(bytes(256))
    with pytest.raises(ValueError, match="firmware differs"):
        flash.add_world(board, light)
    binary.write_bytes(code)
    assert flash.main([str(board), "--out", str(light), "--world"]) == 0
    upgraded = flash.verify_burn(board, light)
    assert projection.read_bytes() == before
    assert upgraded["status"] == "BURNED" and flash.add_world(board, light) == upgraded
    report = flash.burn(board, CODE / "paired.S", out, world=True)
    assert report == upgraded
    assert report["status"] == "BURNED" and report["game"]["status"] == "NOT_RUN"
    assert len(report["changed_words"]) == 50 and report["changed_bits"] == 229
    assert report["mask_torches"] == 343 and report["scheduled_tick_count"] == 2
    assert flash.verify_burn(board, out) == report
    assert identity["source_sha256"] == sha256((board / ARCHIVE).read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="new burn directory"):
        flash.burn(board, CODE / "well.S", out)
    with pytest.raises(ValueError, match="outside"):
        flash.burn(board, CODE / "paired.S", board / "firmware2")
    (out / "firmware/program.bin").write_bytes(b"\0" * 256)
    with pytest.raises(ValueError, match="firmware differs"):
        flash.verify_burn(board, out)


def test_reject_image_specific_board_before_touching_a_world(monkeypatch):
    from minechip import play

    monkeypatch.setattr(play, "check_release", lambda *_: {"top": "vex_rom8"})
    with pytest.raises(ValueError, match="socketed hardware"):
        flash.hardware(Path("missing"))


def test_blind_record_ties_pc_to_sample_and_burn(tmp_path, monkeypatch):
    assert rv32_profile.kind(0x13, 0) == "addi"
    config = dict(edges=4, period=80, delay=72, archive="test", width=6)
    valid = list(range(4))
    flash.write(
        tmp_path / "play-status.json",
        dict(status="PASS", samples=4, run_transitions=2, archive_sha256="test"),
    )
    flash.write(tmp_path / "readback.json", {"words": [19] * 64})
    (tmp_path / "initial-rom.csv").write_text("sample_gt,address,word\n10,0,00000013\n")
    (tmp_path / "raw-trace.csv").write_text(
        "edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed\n"
        + "".join(
            f"{i},{20 + 80 * i},{60 + 80 * i},{92 + 80 * i},000000000,{i:06b},0\n" for i in valid
        )
    )
    bus = tmp_path / "rom-reads.csv"
    bus.write_text(
        "edge,sample_gt,address,word\n"
        + "".join(f"{i},{92 + 80 * i},{i},00000013\n" for i in valid)
    )
    monkeypatch.setattr(
        flash_trial, "expected", lambda *a: [(i, 19, f"{i:06b}", "0") for i in valid]
    )
    _, result = flash_trial.validate(tmp_path, tmp_path, tmp_path, config)
    assert result["edges"] == 4 and result["addresses"] == valid
    bus.write_text(bus.read_text().replace(",92,0,", ",92,1,"))
    with pytest.raises(ValueError, match="PC"):
        flash_trial.validate(tmp_path, tmp_path, tmp_path, config)
    assert json.loads((tmp_path / "play-status.json").read_text())["run_transitions"] == 2


@pytest.mark.parametrize("program", ["snake.S", "short.S"])
def test_roundtrip_explicit_opcode_contract(tmp_path, program):
    from examples.snake import cpu

    image, _, count = flash.load_image(cpu.HERE / program, target="rv32-load-store")
    assert count == 64 and len(image.binary()) == 256
    for ext, raw in (("bin", image.binary()), ("mem", image.hex().encode("ascii"))):
        path = tmp_path / ("snake." + ext)
        path.write_bytes(raw)
        exact, source_text, _ = flash.load_image(path, target="rv32-load-store")
        assert "lw x" in source_text and "add x3," in source_text
        assert exact.words == image.words
        with pytest.raises(ValueError, match="unsupported Vex flash"):
            flash.load_image(path)
    with pytest.raises(ValueError, match="unknown firmware"):
        flash.load_image(cpu.PROGRAM, target="unknown")
    with pytest.raises(ValueError, match="unsupported Vex snake"):
        flash.load_image(CODE / "well.S", target="rv32-load-store")


def test_snake_reflash_and_existing_projection_add_world(tmp_path, monkeypatch):
    from zipfile import ZIP_DEFLATED, ZipFile

    from examples.snake import cpu
    from rededa import delivery, program_rom, runtime
    from tools import verify_pasted_board

    board = tmp_path / "master"
    (board / "firmware").mkdir(parents=True)
    base = cpu.image()
    other = cpu.HERE / "short.S"
    original = source(tmp_path, parked(words=base.words))
    # This fixture's existing region data is already quiescent. Keep all
    # bytes intact while giving the archive the target top's root folder.
    master = board / "vex_snake.zip"
    with ZipFile(original) as src, ZipFile(master, "x", ZIP_DEFLATED) as dst:
        for name in src.namelist():
            dst.writestr("MineChip-vex_snake/" + name.split("/", 1)[1], src.read(name))
    flash.write(board / "program-rom.json", dict(META, firmware_profile="rv32-load-store"))
    (board / "firmware/program.hex").write_bytes(base.hex().encode("ascii"))
    tile = program_rom.make(
        base.words,
        x=META["x"],
        y=META["y"],
        address_z=[z - 1 for z in META["address_z"]],
        data_z=[z - 1 for z in META["data_z"]],
    )
    for row in tile["blocks"]:
        row[2] += 1
    pins = dict(**META, socket=True, address_probes=[], data_probes=[])
    flash.write(board / "layout.json", dict(top=cpu.TOP, program_rom=pins, blocks=tile["blocks"]))
    flash.write(board / "closure.json", dict(top=cpu.TOP, clock=dict(edges=96)))

    def identity(_, *, world=True):
        return dict(
            top=cpu.TOP,
            cpu_sha256="a" * 64,
            source_sha256=flash.digest(master) if world else None,
            pin_map_sha256=flash.digest(board / "program-rom.json"),
            layout_sha256=flash.digest(board / "layout.json"),
        )

    monkeypatch.setattr(flash, "hardware", identity)
    out = tmp_path / "copy"
    assert flash.main([str(board), str(other), "--out", str(out)]) == 0
    report = flash.verify_burn(board, out)
    assert report["status"] == "EXPORTED"
    assert report["changed_bits"] == 337 and len(report["changed_words"]) == 60
    assert report["opcodes"] == dict(lw=2, add=1, sw=2, jal=1, addi=58)
    assert not (out / "vex_snake.zip").exists()
    assert (out / "exports/vex_snake.litematic").is_file()
    assert delivery.main([str(board), "--burn", str(out), "--verify"]) == 0
    before = flash.digest(out / "exports/vex_snake.nbt")
    upgraded = flash.add_world(board, out)
    assert upgraded["top"] == cpu.TOP and upgraded["status"] == "BURNED"
    assert upgraded["scheduled_tick_count"] == 0
    assert flash.verify_burn(board, out) == upgraded
    assert flash.digest(out / "exports/vex_snake.nbt") == before
    assert (out / "vex_snake.zip").exists() and not (out / ARCHIVE).exists()
    assert flash.read(out / "readback.json")["words"] == list(
        flash.load_image(other, target="rv32-load-store")[0].words
    )
    with pytest.raises(ValueError, match="archive member"):
        flash.extract(out / "vex_snake.zip", tmp_path / "wrong-profile", top=TOP)
    saves = tmp_path / "saves"
    saves.mkdir()
    monkeypatch.setattr(runtime, "saves", lambda: saves)
    copy = flash.install(board, out)
    assert copy.name == "MineChip-vex_snake-" + report["program_sha256"][:10]
    assert (copy / "level.dat").is_file()
    with pytest.raises(ValueError, match="already installed"):
        flash.install(board, out)

    # Offline dispatch test only. Actual strict-paste and game observations
    # are separate; mock the monitor, never fabricate a PASS receipt on disk.
    paste = tmp_path / "paste"
    paste.mkdir()
    (paste / "chip.nbt").write_bytes((out / "exports/vex_snake.nbt").read_bytes())
    (paste / "pasted.zip").write_bytes((out / "vex_snake.zip").read_bytes())
    flash.write(
        paste / "paste.json",
        dict(
            format="minechip/strict-paste-1",
            status="PASS",
            template_sha256=before,
            archive_sha256=upgraded["archive_sha256"],
        ),
    )

    class ProbeBoundary(Exception):
        pass

    def receive(project, archive, edges):
        assert project == board and archive == upgraded["archive_sha256"] and edges == 96
        raise ProbeBoundary

    monkeypatch.setattr(flash_trial, "plan", receive)
    with pytest.raises(ProbeBoundary):
        verify_pasted_board.check(board, paste, tmp_path / "probe", burn=out)


def test_frozen_snake_reference_uses_board_top(tmp_path):
    from rededa import reference_rtl_native
    from examples.snake import cpu

    # This tiny open socket counter exercises dispatch into the frozen
    # snake module independently of the full CPU and its large layout.
    src = tmp_path / "test.sv"
    src.write_text("""
    module vex_snake(input wire clk, input wire [31:0] rom_data, output wire [255:0] led);
      reg [5:0] pc;
      always @(posedge clk) pc <= pc + 6'd1;
      assign led = {218'b0, pc, rom_data};
    endmodule
    """)
    module = reference_rtl_native.compile_module([src], cpu.TOP)
    (tmp_path / "socket-formal").mkdir()
    flash.write(tmp_path / "socket-formal/gold.json", {"modules": {cpu.TOP: module}})
    names = [f"pc[{i}]" for i in range(6)]
    flash.write(tmp_path / "closure.json", {"top": cpu.TOP})
    flash.write(tmp_path / "osc.json", {"registers": [{"name": n} for n in names]})
    flash.write(tmp_path / "program-rom.json", dict(address_q=names, firmware_profile="rv32-load-store"))
    words = cpu.image().words
    for i, (addr, raw, q, led) in enumerate(flash_trial.expected(tmp_path, words, 65), 1):
        assert addr == i % 64 and raw == words[addr]
        assert int(q[::-1], 2) == addr and int(led[::-1], 2) == (addr << 32 | raw)
    with pytest.raises(ValueError, match="unsupported Vex snake"):
        next(flash_trial.expected(tmp_path, flash.load_image(CODE / "well.S")[0].words, 1))


def test_reusable_cpu_receipt_must_bind_exact_top_and_instruction_port(tmp_path, monkeypatch):
    from rededa import closure

    pins = dict(
        address=[f"cpu.iBus_cmd_rData_pc[{i}]" for i in range(2, 8)],
        data=[f"rom_data[{i}]" for i in range(32)],
    )
    pins["projected_address"] = [f"q{i}" for i in range(6)]
    (tmp_path / "phase").mkdir()
    flash.write(tmp_path / "phase/state-map.json", dict(zip(pins["address"], pins["projected_address"], strict=True)))
    flash.write(tmp_path / "program-rom.json", {"address_q": pins["projected_address"], "data_signals": pins["data"]})
    bindings = {name: "1" * 64 for name in ("layout.json", "route.json", "program-rom.json")}
    monkeypatch.setattr(closure, "_bindings", lambda path: bindings)
    phase = dict(
        top=SNAKE,
        status="PROVED",
        inputs=40,
        outputs=256,
        projected_sha256="2" * 64,
        projected_q=484,
        socket=pins,
    )
    socket = dict(
        status="PROVED",
        free_instruction_bits=32,
        checked_bits=740,
        cpu_sha256="2" * 64,
        miter="3" * 64,
    )
    signoff = dict(
        top=SNAKE,
        bindings=bindings,
        phase=phase,
        formal=dict(status="PROVED"),
        program_rom=dict(socket=socket, all_masks_timing=dict(contacts=2048)),
    )

    def check():
        flash.write(tmp_path / "signoff.json", signoff)
        flash.write(
            tmp_path / "closure.json",
            dict(
                top=SNAKE,
                status="LAYOUT_PROVED",
                signoff_sha256=flash.digest(tmp_path / "signoff.json"),
            ),
        )
        return flash.hardware(tmp_path, world=False)

    assert check()["top"] == SNAKE
    phase["top"] = TOP
    with pytest.raises(ValueError, match="independent instruction"):
        check()
    phase["top"] = SNAKE
    pins["address"].reverse()
    with pytest.raises(ValueError, match="independent instruction"):
        check()
    pins["address"].reverse()
    socket["checked_bits"] -= 1
    with pytest.raises(ValueError, match="independent instruction"):
        check()


@pytest.mark.parametrize(("top", "width"), [(TOP, 128), (SNAKE, 256)])
def test_blind_monitor_keeps_full_hex_width(tmp_path, monkeypatch, top, width):
    """Leading zeros and the very last lamp survive clock-trace publication."""
    assert flash.direct_socket.output_count({"top": top, "pads": {"outputs": width}}) == width
    config = dict(edges=4, period=80, delay=72, archive="test", width=6, lamps=list(range(width)))
    flash.write(
        tmp_path / "play-status.json",
        dict(status="PASS", samples=4, run_transitions=2, archive_sha256="test"),
    )
    flash.write(tmp_path / "readback.json", {"words": [19] * 64})
    (tmp_path / "initial-rom.csv").write_text("sample_gt,address,word\n10,0,00000013\n")
    frames = [0, 1, 1, 1 << (width - 1)]
    oracle = [(i, 19, f"{i:06b}", f"{value:0{width}b}"[::-1]) for i, value in enumerate(frames)]
    monkeypatch.setattr(flash_trial, "expected", lambda *args: oracle)
    (tmp_path / "raw-trace.csv").write_text(
        "edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed\n"
        + "".join(
            f"{i},{20 + 80 * i},{60 + 80 * i},{92 + 80 * i},000000000,{q},{lamps}\n"
            for i, _, q, lamps in oracle
        )
    )
    (tmp_path / "rom-reads.csv").write_text(
        "edge,sample_gt,address,word\n"
        + "".join(f"{i},{92 + 80 * i},{i},00000013\n" for i in range(4))
    )
    records, game = flash_trial.validate(tmp_path, tmp_path, tmp_path, config)
    assert game["changes"] == [
        {"edge": i + 1, "led_hex": f"{frames[i]:0{width // 4}x}"} for i in (1, 3)
    ]
    assert all(len(row[-2]) == width for row in records)
    with pytest.raises(ValueError, match="bank width"):
        flash_trial.validate(
            tmp_path, tmp_path, tmp_path, dict(config, lamps=list(range(width // 2)))
        )
