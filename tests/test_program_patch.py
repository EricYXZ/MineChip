"""Offline burn tests on a stopped ROM captured from physical LVS values."""

import hashlib
import io
import json
from zipfile import ZipFile

import nbtlib as nbt
import pytest

from rededa import anvil, lvs, program_patch, program_readback, program_rom
from test_program_readback import ADDRESS, CODE, DATA, PINS, Y, save_level, write_region, write_zip


# The selected row's first mask torch is at a chunk boundary. In particular
# the first repeater west of a removed torch belongs to another chunk.
X = 178
META = {**PINS, "x": X}
GEO = dict(x=X, y=Y, address_z=ADDRESS, data_z=DATA)
LO, HI = (X - 130, Y, ADDRESS[0]), (X, Y + 6, DATA[-1])
WORDS = tuple(int(s, 16) for s in (CODE / "program.hex").read_bytes().splitlines())
MCA = "dimensions/minecraft/overworld/region/r.0.0.mca"


def parked(selected=0, words=WORDS):
    tile = program_rom.make(
        words, x=X, y=Y, address_z=[z - 1 for z in ADDRESS], data_z=[z - 1 for z in DATA]
    )
    raw = {(x, y, z + 1): state for x, y, z, state, *_ in tile["blocks"]}
    io_pins = {
        "inputs": {f"a{i}": (X + 1, Y, z) for i, z in enumerate(ADDRESS)},
        "outputs": {f"d{i}": (X - 131, Y + 6, z) for i, z in enumerate(DATA)},
    }
    fixture = dict(raw)
    fixture.update(dict.fromkeys(io_pins["inputs"].values(), "lever[face=wall,facing=east]"))
    fixture.update(dict.fromkeys(io_pins["outputs"].values(), "redstone_lamp"))
    physical = lvs.extract(io_pins, fixture)
    # Probe all actual device outputs. The writer's checks and address
    # calculations are deliberately not used to generate the save.
    physical.graph["outputs"].update(physical.ids)
    levels = physical.values({f"a{i}": selected >> i & 1 for i in range(6)})["outputs"]
    assert sum(levels[f"d{i}"] << i for i in range(32)) == words[selected]
    for pos, state in raw.items():
        kind, props = lvs.parse(state)
        if kind in lvs.TORCH or kind == "repeater":
            field = "powered" if kind == "repeater" else "lit"
            raw[pos] = anvil._state(kind, {**props, field: str(bool(levels[pos])).lower()})
    return raw


def extra(cx, cz):
    loc = dict(x=nbt.Int(cx * 16), y=nbt.Int(Y + 10), z=nbt.Int(cz * 16))
    tick = nbt.Compound(**loc, i=nbt.String("minecraft:sand"), t=nbt.Int(14), p=nbt.Int(0))
    entity = nbt.Compound(**loc, id=nbt.String("minecraft:sign"), front_text=nbt.Compound())
    return dict(
        InhabitedTime=nbt.Long(5678),
        block_entities=nbt.List[nbt.Compound]([entity]),
        block_ticks=nbt.List[nbt.Compound]([tick]),
        fluid_ticks=nbt.List([]),
    )


def source(tmp_path, raw):
    root = tmp_path / "world"
    write_region(root, raw, extra=extra)
    save_level(root)
    (root / "unrelated.dat").write_bytes(b"\0keep this\1")
    src = tmp_path / "original.zip"
    write_zip(root, src)
    return src


def chunk(body, cx, cz):
    return anvil._chunk(io.BytesIO(body), body[:8192], cx, cz, None)


@pytest.fixture(scope="module")
def initial():
    return parked()


def test_reprogram_changes_only_mask_and_wakes_selected_additions_and_removals(tmp_path, initial):
    src = source(tmp_path, initial)
    prior = src.read_bytes()
    out = tmp_path / "new.zip"
    words = list(WORDS)
    assert words[0] & 5 == 1
    words[0] ^= 5
    words[16] ^= 255
    result = program_patch.patch(src, out, META, words, world_name="MineChip-flashed")
    assert src.read_bytes() == prior
    assert result["status"] == "PASS" and result["runtime"] == "NOT_RUN"
    assert result["selected_address"] == 0 and result["changed_words"] == [0, 16]
    assert result["added"] + result["removed"] == result["changed_bits"] == 10
    assert result["archive_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    assert result["source_sha256"] == hashlib.sha256(prior).hexdigest()
    assert result["enabled_datapacks"] == ["vanilla"]
    assert result["scheduled_tick_count"] == 2
    assert result["scheduled_ticks"] == [
        dict(i="minecraft:repeater", t=2, p=-2, x=X - 3, y=Y + 6, z=DATA[0]),
        dict(i="minecraft:redstone_torch", t=2, p=0, x=X - 2, y=Y + 5, z=DATA[2]),
    ]
    with ZipFile(src) as pre, ZipFile(out) as post:
        assert all(p.startswith("MineChip-flashed/") for p in post.namelist())
        for path in ("level.dat", "unrelated.dat"):
            assert pre.read("MineChip-vex_rom8-lab/" + path) == post.read(
                "MineChip-flashed/" + path
            )
        a, b = pre.read("MineChip-vex_rom8-lab/" + MCA), post.read("MineChip-flashed/" + MCA)
        for tick in result["scheduled_ticks"]:
            cx, cz = tick["x"] // 16, tick["z"] // 16
            before, after = chunk(a, cx, cz), chunk(b, cx, cz)
            for key in ("InhabitedTime", "block_entities", "fluid_ticks"):
                assert before[key] == after[key]
            assert list(after["block_ticks"]) == [*before["block_ticks"], tick]
        assert chunk(a, 4, 1).snbt() == chunk(b, 4, 1).snbt()
    before, after = (anvil.read_blocks(p, LO, HI) for p in (src, out))
    assert program_rom.decode(before, **GEO) == WORDS
    assert program_rom.decode(after, **GEO) == tuple(words)
    delta = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    assert delta == {(X - 2, Y + 5, DATA[k]) for k in (0, 2)} | {
        (X - 34, Y + 5, DATA[k]) for k in range(8)
    }
    assert all(after.get(p) in (None, "redstone_torch[lit=false]") for p in delta)
    project = tmp_path / "project"
    (project / "firmware").mkdir(parents=True)
    (project / "firmware/program.hex").write_bytes(b"".join(f"{w:08x}\n".encode() for w in words))
    (project / "program-rom.json").write_text(json.dumps(META))
    check = program_readback.readback(project, archive=out)
    assert check["words"] == words and check["binary_sha256"] == result["binary_sha256"]
    assert check["assembly"] == "NOT_PROVIDED" and check["hex_sha256"] == result["hex_sha256"]
    with pytest.raises(ValueError, match="pending updates"):
        program_patch.patch(out, tmp_path / "too-soon.zip", META, WORDS)


def test_zero_and_silent_writes_no_spurious_ticks(tmp_path):
    image = [0] * 64
    src = source(tmp_path, parked(7, image))
    dest = tmp_path / "silent.zip"
    image[0] = 0xFFFFFFFF
    image[63] = 1 << 31
    result = program_patch.patch(src, dest, META, image)
    assert result["selected_address"] == 7
    assert result["changed_bits"] == 33 and result["scheduled_ticks"] == []
    assert anvil._scan(dest, LO, HI, 1).ticks == []
    same = tmp_path / "same.zip"
    noop = program_patch.patch(dest, same, META, image)
    assert noop["changed_chunks"] == noop["changed_bits"] == 0
    with ZipFile(dest) as a, ZipFile(same) as b:
        assert a.namelist() == b.namelist()
        assert all(a.read(name) == b.read(name) for name in a.namelist())
    image[7] ^= 1
    active = program_patch.patch(same, tmp_path / "active.zip", META, image)
    assert active["scheduled_ticks"] == [
        dict(i="minecraft:redstone_torch", t=2, p=0, x=X - 16, y=Y + 5, z=DATA[0])
    ]


def test_reject_unsettled_source_and_dont_replace_existing_files(tmp_path, initial):
    raw = dict(initial)
    pos = X - 3, Y + 6, DATA[0]
    assert "powered=true" in raw[pos]
    raw[pos] = raw[pos].replace("powered=true", "powered=false")
    src = source(tmp_path, raw)
    original = src.read_bytes()
    out = tmp_path / "new.zip"
    with pytest.raises(ValueError, match="unstable data line"):
        program_patch.patch(src, out, META, WORDS)
    assert not out.exists()
    with pytest.raises(ValueError, match="must be new"):
        program_patch.patch(src, src, META, WORDS)
    for bad in ([], [0] * 63, [0] * 65, [-1] * 64, [True] * 64, [2**32] * 64):
        with pytest.raises(ValueError, match="64 unsigned"):
            program_patch.patch(src, out, META, bad)
    assert src.read_bytes() == original and not out.exists()


def test_refuse_player_files_disallowed_packs_and_ambiguous_paths(tmp_path, initial):
    src = source(tmp_path, initial)
    out = tmp_path / "new.zip"
    with pytest.raises(ValueError, match="alias"):
        program_patch.patch(src, out, META, WORDS, world_name="../overwritten")
    with ZipFile(src, "a") as archive:
        archive.writestr("MineChip-vex_rom8-lab/playerdata/demo.dat", b"")
    with pytest.raises(ValueError, match="player"):
        program_patch.patch(src, out, META, WORDS)
    save_level(tmp_path / "world", ("vanilla", "file/extra"))
    write_zip(tmp_path / "world", src)
    with pytest.raises(ValueError, match="data packs"):
        program_patch.patch(src, out, META, WORDS)
    assert not out.exists()


@pytest.mark.parametrize(
    ("position", "message"),
    [
        ((X, Y + 1, ADDRESS[1]), "address driver"),
        ((X - 3, Y + 2, ADDRESS[1]), "address track"),
        ((X - 2, Y + 4, ADDRESS[0] + 1), "word line"),
    ],
)
def test_unsettled_internal_taps_are_unsafe_even_when_outputs_match(initial, position, message):
    raw = dict(initial)
    state = raw[position]
    raw[position] = (
        state.replace("true", "false")
        if "true" in state
        else state.replace("powered=false", "powered=true")
    )
    assert program_rom.decode(raw, **GEO) == WORDS
    with pytest.raises(ValueError, match=message):
        program_patch._settled(raw, GEO, WORDS)


def test_region_ownership_for_wake_across_negative_boundary():
    edits, wake = program_patch._changes(dict(GEO, x=2), [1] * 64, [0] + [1] * 63, 0)
    grouped = program_patch._plan(edits, wake)
    assert grouped["r.0.0.mca"][0, DATA[0] // 16] == ({(0, Y + 5, DATA[0]): "air"}, [])
    assert grouped["r.-1.0.mca"][-1, DATA[0] // 16] == ({}, wake)
    assert wake[0]["x"] == -1 and wake[0]["i"] == "minecraft:repeater"


def test_widening_a_section_palette_preserves_unrelated_blocks():
    # Sixteen states encoded in four-bit slots. A torch requires five-bit
    # slots and repacking 4096 positions with four unused bits per long.
    palette = nbt.List[nbt.String](
        [nbt.String("minecraft:air")] + [nbt.String(f"minecraft:stone_{i}") for i in range(1, 16)]
    )
    packed = sum(v << (4 * v) for v in range(16)) - 2**64
    states = nbt.Compound(palette=palette, data=nbt.LongArray([packed] * 256))
    section = nbt.Compound(Y=nbt.Byte(-1), block_states=states)
    root = nbt.File({"sections": nbt.List[nbt.Compound]([section])})
    program_patch._change_mask(root, {(-16, -1, -1): "redstone_torch[lit=false]"})
    labels, indices = anvil._decode(states)
    assert len(labels) == 17 and len(states["data"]) == 342
    expected = list(range(16)) * 256
    expected[-16] = 16
    assert indices.ravel().tolist() == expected
    assert labels[0] == "air" and labels[-1] == "redstone_torch[lit=false]"
