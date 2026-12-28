"""Read independent multi-chunk Anvil fixtures. No Minecraft process is needed."""

from collections import defaultdict
import gzip
import hashlib
import io
import json
from pathlib import Path
import struct
from zipfile import ZIP_DEFLATED, ZipFile
import zlib

import nbtlib as nbt
import pytest

from rededa import program_readback, program_rom


CODE = Path(__file__).resolve().parents[1] / "examples/vexrom"
X, Y = 175, 66
ADDRESS = (19, 25, 33, 41, 49, 59)
DATA = tuple(range(63, 127, 2))
PINS = dict(format="minechip/program-rom-1", x=X, y=Y, address_z=ADDRESS, data_z=DATA)


def nbt_bytes(**values):
    buf = io.BytesIO()
    nbt.File(values).write(buf)
    return buf.getvalue()


def save_level(folder, enabled=("vanilla",)):
    names = nbt.List[nbt.String]([nbt.String(name) for name in enabled])
    data = nbt.Compound(DataPacks=nbt.Compound(Enabled=names))
    (folder / "level.dat").write_bytes(gzip.compress(nbt_bytes(Data=data)))


def state(text):
    block, _, attrs = text.partition("[")
    name = nbt.String("minecraft:" + block)
    properties = {
        key: nbt.String(value)
        for key, value in (field.split("=") for field in attrs.rstrip("]").split(",") if field)
    }
    if block == "repeater":
        properties.setdefault("locked", nbt.Byte(0))
        properties.setdefault("powered", nbt.Byte(0))
    if block.endswith("torch"):
        properties.setdefault("lit", nbt.Byte(1))
    if not properties:
        return nbt.Compound({"": name})
    return nbt.Compound(id=name, properties=nbt.Compound(properties))


def write_region(world, blocks, *, extra=None):
    """Make real zlib-compressed region sectors, one vertical section per chunk."""
    chunks = defaultdict(dict)
    for (x, y, z), block in blocks.items():
        assert y // 16 == Y // 16 and 0 <= x < 512 and 0 <= z < 512
        chunks[x // 16, z // 16][256 * (y % 16) + 16 * (z % 16) + (x % 16)] = block
    region = bytearray(8192)
    for cx in range((X - 131) // 16, (X + 1) // 16 + 1):
        for cz in range((ADDRESS[0] - 1) // 16, (DATA[-1] + 1) // 16 + 1):
            indices = chunks[cx, cz]
            ids = {v: i for i, v in enumerate(["air", *dict.fromkeys(indices.values())])}
            width = max(4, (len(ids) - 1).bit_length())
            count = 64 // width
            data = [0] * ((4096 + count - 1) // count)
            for index, name in indices.items():
                data[index // count] |= ids[name] << ((index % count) * width)
            signed = [v if v < 1 << 63 else v - (1 << 64) for v in data]
            contents = nbt.Compound(
                palette=nbt.List[nbt.Compound]([state(name) for name in ids]),
                data=nbt.LongArray(signed),
            )
            section = nbt.Compound(Y=nbt.Byte(Y // 16), block_states=contents)
            chunk = nbt_bytes(
                DataVersion=nbt.Int(5136),
                xPos=nbt.Int(cx),
                zPos=nbt.Int(cz),
                sections=nbt.List[nbt.Compound]([section]),
                status=nbt.String("minecraft:full"),
                **(extra(cx, cz) if extra else {}),
            )
            packed = zlib.compress(chunk)
            record = struct.pack(">IB", len(packed) + 1, 2) + packed
            sectors = (len(record) + 4095) // 4096
            slot = 4 * (cx + 32 * cz)
            region[slot : slot + 4] = struct.pack(">I", (len(region) // 4096 << 8) | sectors)
            region.extend(record.ljust(4096 * sectors, b"\x00"))
    folder = world / "dimensions/minecraft/overworld/region"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "r.0.0.mca").write_bytes(region)


def write_zip(world, filename):
    with ZipFile(filename, "w", ZIP_DEFLATED) as archive:
        for path in sorted(world.rglob("*")):
            if path.is_file():
                archive.write(path, "MineChip-vex_rom8-lab/" + path.relative_to(world).as_posix())


@pytest.fixture
def board(tmp_path):
    project, world = tmp_path / "board", tmp_path / "save"
    phase = project / "phase"
    phase.mkdir(parents=True)
    (phase / "well.S").write_bytes((CODE / "well.S").read_bytes())
    hex_data = (CODE / "program.hex").read_bytes()
    (phase / "program.hex").write_bytes(hex_data)
    words = [int(line, 16) for line in hex_data.splitlines()]
    # Poison all design-time values. Readback must only use the coordinates.
    (project / "program-rom.json").write_text(
        json.dumps({**PINS, "words": [0] * 64}), encoding="ascii"
    )
    (project / "layout.json").write_text("not a layout", encoding="ascii")
    tile = program_rom.make(
        words, x=X - 1, y=Y, address_z=[z - 1 for z in ADDRESS], data_z=[z - 1 for z in DATA]
    )
    blocks = {(x + 1, y, z + 1): state for x, y, z, state, *_ in tile["blocks"]}
    write_region(world, blocks)
    save_level(world)
    return project, world, blocks, words


def test_directory_readback_is_read_only_and_checks_the_assembly(board):
    project, world, _, words = board
    before = {
        p: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in project.parent.rglob("*")
        if p.is_file()
    }
    report = program_readback.readback(project, archive=world)
    assert report["status"] == report["assembly"] == "PASS"
    assert report["enabled_datapacks"] == ["vanilla"]
    assert report["words"] == words and report["word_count"] == 64
    assert report["mask_torches"] == sum(word.bit_count() for word in words)
    assert report["binary_sha256"] == hashlib.sha256(struct.pack("<64I", *words)).hexdigest()
    assert report["low"] == [X - 130, Y, ADDRESS[0]] and report["high"] == [X, Y + 6, DATA[-1]]
    assert not report["command_blocks_in_scanned_box"] and report["margin"] == 1
    assert before == {
        p: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in project.parent.rglob("*")
        if p.is_file()
    }


@pytest.mark.parametrize("filename", ["vex_rom8.zip", "MineChip-vex_rom8.zip"])
def test_archive_readback_and_fresh_output_only(board, filename, tmp_path):
    project, world, _, words = board
    path = project / filename
    write_zip(world, path)
    target = tmp_path / "decoded"
    report = program_readback.readback(project, out=target)
    assert report["archive_kind"] == "zip"
    assert report["archive_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert report["assembly"] == "PASS"
    assert sorted(p.name for p in target.iterdir()) == ["program.hex", "report.json"]
    actual = (target / "program.hex").read_bytes()
    assert actual == b"".join(f"{w:08x}\n".encode("ascii") for w in words)
    assert hashlib.sha256(actual).hexdigest() == report["hex_sha256"]
    assert json.loads((target / "report.json").read_bytes()) == report
    with pytest.raises(ValueError, match="new readback"):
        program_readback.readback(project, out=target)
    with pytest.raises(ValueError, match="outside the world"):
        program_readback.readback(project, archive=world, out=world / "decoded")
    assert not (world / "decoded").exists()


def test_mask_edits_cannot_be_hidden_by_switching_project_hex(board, tmp_path):
    project, world, blocks, words = board
    row, bit = 16, 20
    pos = X - 2 * (row + 1), Y + 5, DATA[bit]
    if pos in blocks:
        del blocks[pos]
    else:
        blocks[pos] = "redstone_torch"
    write_region(world, blocks)
    out = tmp_path / "bad"
    with pytest.raises(ValueError, match=r"word 16 .*phase/program.hex"):
        program_readback.readback(project, archive=world, out=out)
    words[row] ^= 1 << bit
    (project / "phase/program.hex").write_bytes(
        "".join(f"{w:08x}\n" for w in words).encode("ascii")
    )
    with pytest.raises(ValueError, match=r"word 16 .*phase/well.S"):
        program_readback.readback(project, archive=world, out=out)
    assert not out.exists()


def test_only_the_scanned_region_is_covered_by_the_command_block_claim(board):
    project, world, blocks, _ = board
    blocks[X + 2, Y, ADDRESS[0] + 2] = "command_block"
    write_region(world, blocks)
    result = program_readback.readback(project, archive=world)
    assert result["command_blocks_in_scanned_box"] == 0
    assert "halo" in result["scope"]
    blocks[X + 1, Y, ADDRESS[0] + 2] = "chain_command_block"
    write_region(world, blocks)
    with pytest.raises(ValueError, match="command block"):
        program_readback.readback(project, archive=world)


@pytest.mark.parametrize("as_zip", [False, True])
def test_world_pack_files_and_enabled_packs_are_checked_separately(board, as_zip):
    project, world, _, _ = board

    def check():
        archive = world
        if as_zip:
            archive = project / "vex_rom8.zip"
            write_zip(world, archive)
        program_readback.readback(project, archive=archive)

    save_level(world, ("vanilla", "file/extra"))
    with pytest.raises(ValueError, match="enabled data packs"):
        check()
    save_level(world)
    (world / "datapacks").mkdir()
    (world / "datapacks/extra.zip").write_bytes(b"")
    with pytest.raises(ValueError, match="datapacks"):
        check()


def test_absent_assembly_and_level_data_are_not_claimed_as_checked(board):
    project, world, _, _ = board
    (project / "phase/well.S").unlink()
    (world / "level.dat").unlink()
    report = program_readback.readback(project, archive=world)
    assert report["assembly"] == "NOT_PROVIDED" and report["assembly_sha256"] is None
    assert not report["level_dat_checked"] and report["enabled_datapacks"] is None


def test_flash_software_is_independent_of_the_cpu_phase_and_conflicts_fail(board):
    project, world, _, words = board
    firmware, phase = project / "firmware", project / "phase"
    phase.rename(firmware)
    phase.mkdir()
    write_zip(world, project / "vex_flash8.zip")
    result = program_readback.readback(project)
    assert result["program_source"] == "firmware/program.hex"
    assert result["assembly"] == "PASS" and result["words"] == words
    assert "phase_hex_sha256" not in result
    for name in ("program.hex", "well.S"):
        (phase / name).write_bytes((firmware / name).read_bytes())
    assert program_readback.readback(project) == result
    (phase / "well.S").write_bytes(b"nop\n")
    with pytest.raises(ValueError, match="conflicting"):
        program_readback.readback(project)
    (phase / "well.S").write_bytes((firmware / "well.S").read_bytes())
    (phase / "program.hex").write_bytes(b"00000000\n" * 64)
    with pytest.raises(ValueError, match="conflicting"):
        program_readback.readback(project)


def test_missing_or_ambiguous_sources_and_duplicate_coordinate_keys_fail(board):
    project, world, _, _ = board
    with pytest.raises(ValueError, match="specify archive"):
        program_readback.readback(project)
    for name in ("vex_rom8.zip", "MineChip-vex_rom8.zip"):
        write_zip(world, project / name)
    with pytest.raises(ValueError, match="specify archive"):
        program_readback.readback(project)
    (project / "program-rom.json").write_text('{"x":1,"x":2}', encoding="ascii")
    with pytest.raises(ValueError, match="duplicate"):
        program_readback.readback(project, archive=world)
