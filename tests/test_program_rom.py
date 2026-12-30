"""Socket-level and voxel-level checks of the editable RV32 instruction ROM."""

from pathlib import Path

import pytest

from rededa import lvs, program_rom


PROGRAM = Path(__file__).resolve().parents[1] / "examples/vexrom/program.hex"
X, Y = 117, 72
ADDR = (-30, -24, -16, -4, 6, 14)
DATA = tuple(18 + 2 * i + 2 * (i // 8) for i in range(32))
PINS = dict(x=X, y=Y, address_z=ADDR, data_z=DATA)


def image():
    words = tuple(int(token, 16) for token in PROGRAM.read_text(encoding="ascii").split())
    assert len(words) == 64
    return words


def fixture(raw):
    """Clip test contacts to the outside only, without using placement tags."""
    layout = {
        "inputs": {f"addr[{k}]": (X + 1, Y, z) for k, z in enumerate(ADDR)},
        "outputs": {f"data[{k}]": (X - 131, Y + 6, z) for k, z in enumerate(DATA)},
    }
    powered = dict(raw)
    powered.update(dict.fromkeys(layout["inputs"].values(), "lever[face=wall,facing=east]"))
    powered.update(dict.fromkeys(layout["outputs"].values(), "redstone_lamp"))
    return layout, powered


def physical_words(raw):
    layout, blocks = fixture(raw)
    physical = lvs.extract(layout, blocks)
    assert physical.stats["max_dust"] == 0
    assert physical.stats["materials"]["black_terracotta"] == 32
    assert not physical.graph["state"] and not physical.graph["next"]
    assert physical.stats["delay_rt"] > 0
    result = []
    for row in range(64):
        inputs = {f"addr[{i}]": (row >> i) & 1 for i in range(6)}
        values = physical.values(inputs)["outputs"]
        result.append(sum(values[f"data[{k}]"] << k for k in range(32)))
    return tuple(result)


def test_assembled_hex_is_a_fixed_in_place_mask_and_reads_on_every_pin():
    words = image()
    tile = program_rom.make(words, **PINS)
    assert tile["inputs"] == [[X, Y, z] for z in ADDR]
    assert tile["outputs"] == [[X - 130, Y + 6, z] for z in DATA]
    assert tile["low"] == [X - 130, Y, ADDR[0]] and tile["high"] == [X, Y + 6, DATA[-1]]
    assert all(len(row) == 6 for row in tile["blocks"])
    raw = lvs.layout_blocks(tile)
    assert len(raw) == len(tile["blocks"])
    assert all(
        X - 130 <= a <= X and Y <= b <= Y + 6 and ADDR[0] <= z <= DATA[-1] for a, b, z in raw
    )
    assert not {k.split("[")[0] for k in raw.values()} & {
        "lever",
        "redstone_lamp",
        "redstone_wire",
        "command_block",
        "observer",
    }
    assert all(raw[X - 130, Y + 6, z] == "yellow_concrete" for z in DATA)
    assert all(raw[X - 129, Y + 6, z] == "repeater[delay=1,facing=east]" for z in DATA)
    assert {p for p, state in raw.items() if p[1] == Y + 3 and state == "redstone_torch"} == {
        (X - 2 * (i + 1), Y + 3, base + 2 * ((i >> bit) & 1))
        for i in range(64)
        for bit, base in enumerate(ADDR)
    }
    assert {p for p, state in raw.items() if p[1] == Y + 5 and state == "redstone_torch"} == {
        (X - 2 * (i + 1), Y + 5, z)
        for i, w in enumerate(words)
        for k, z in enumerate(DATA)
        if w >> k & 1
    }
    assert program_rom.decode(raw, **PINS) == words
    assert program_rom.decode(fixture(raw)[1], **PINS) == words
    assert physical_words(raw) == words


@pytest.mark.parametrize("word", [0, 0xFFFFFFFF])
def test_first_last_and_empty_bitlines_are_editable_without_rewiring(word):
    words = [word] * 64
    raw = lvs.layout_blocks(program_rom.make(words, **PINS))
    assert program_rom.decode(raw, **PINS) == tuple(words)
    assert physical_words(raw) == tuple(words)
    # Edit only real standing torches, leaving all marker colors and tracks
    # unchanged. Include the very first and the very last programmable cell.
    for row, bit in ((0, 0), (0, 31), (3, 17), (44, 22), (63, 0), (63, 31)):
        p = X - 2 * (row + 1), Y + 5, DATA[bit]
        words[row] ^= 1 << bit
        if word:
            assert raw.pop(p) == "redstone_torch"
        else:
            assert p not in raw
            raw[p] = "redstone_torch"
    assert program_rom.decode(raw, **PINS) == tuple(words)
    assert physical_words(raw) == tuple(words)


def test_turned_decoder_tap_changes_physical_words_and_fails_structural_readback():
    words = tuple((n + 1) * 0x01010101 for n in range(64))
    raw = lvs.layout_blocks(program_rom.make(words, **PINS))
    # Change row zero to match address 8 instead. Both address rails and
    # both mounting blocks exist, so this is an electrically live misdecode.
    raw[X - 2, Y + 3, ADDR[3] + 2] = raw.pop((X - 2, Y + 3, ADDR[3]))
    with pytest.raises(ValueError, match="decoder"):
        program_rom.decode(raw, **PINS)
    observed = physical_words(raw)
    assert observed[0] == 0 and observed[8] == (words[8] | words[0])
    assert observed != words


def test_shifted_anvil_states_and_neighbors_use_physical_mask_only():
    from rededa import anvil

    words = image()
    raw = lvs.layout_blocks(program_rom.make(words, **PINS))
    for z in ADDR:
        raw[X + 1, Y, z] = "repeater[delay=1,facing=east]"
        raw[X + 1, Y - 1, z] = "cyan_stained_glass"
    for z in DATA:
        raw[X - 131, Y + 6, z] = "repeater[delay=1,facing=east]"
        raw[X - 131, Y + 5, z] = "cyan_stained_glass"
        raw[X - 132, Y + 6, z] = "yellow_concrete"
        raw[X - 132, Y + 7, z] = "redstone_torch"
    raw[X + 1, Y + 2, ADDR[0]] = "repeater[facing=west]"  # points away
    raw[X + 93, Y, ADDR[0]] = "redstone_wire[power=15]"
    dx, dy, dz = -37, 26, -187
    shifted = dict(
        x=X + dx, y=Y + dy, address_z=[z + dz for z in ADDR], data_z=[z + dz for z in DATA]
    )
    world = {}
    for (a, b, c), state in raw.items():
        kind, props = anvil._parse(state)
        if kind in ("redstone_torch", "redstone_wall_torch"):
            props = {**props, "lit": "false" if a % 4 else "true"}
        elif kind == "repeater":
            props = {**props, "powered": "true" if c % 4 else "false"}
        world[a + dx, b + dy, c + dz] = "minecraft:" + anvil._state(kind, props)
    assert program_rom.decode(world, **shifted) == words
    # A plain north-facing repeater is the default Java block state.
    world[X - 2 + dx, Y + 4 + dy, ADDR[0] + 1 + dz] = "minecraft:repeater"
    assert program_rom.decode(world, **shifted) == words
    world[X - 3 + dx, Y + 6 + dy, DATA[0] + dz] = "minecraft:repeater[facing=east,locked=true]"
    with pytest.raises(ValueError, match="locked"):
        program_rom.decode(world, **shifted)


@pytest.fixture(scope="module")
def tile_blocks():
    return lvs.layout_blocks(program_rom.make(image(), **PINS))


@pytest.mark.parametrize("device", ["observer", "clock", "wall"])
def test_rom_only_accepts_complete_untapped_feedthroughs(tile_blocks, device):
    raw = dict(tile_blocks)
    a, z = X - 11, DATA[3] + 1
    for j in range(-1, 8):
        pos = a, Y + j, z
        assert pos not in raw
        if device == "observer":
            raw[pos] = "minecraft:observer[facing=up,powered=false]"
        elif device == "clock":
            raw[pos] = "red_concrete" if j % 2 else "redstone_torch[lit=false]"
        else:
            # The glass under a diode connects to the wall, the diode
            # itself does not. Change axes just below each wire.
            arms = ("north", "south") if j == 4 else ("east", "west")
            if j in (3, 5):
                arms = ("east", "west", "north", "south")
            for side, dx, dz in (("east", 1, 0), ("west", -1, 0),
                                 ("north", 0, -1), ("south", 0, 1)):
                if side in arms:
                    raw.setdefault((a+dx, Y+j, z+dz), "gray_stained_glass")
            raw[pos] = "deepslate_brick_wall[" + ",".join(s + "=tall" for s in arms) + "]"
    assert program_rom.decode(raw, **PINS) == image()
    damaged = dict(raw)
    damaged.pop((a, Y + 7, z))
    with pytest.raises(ValueError):
        program_rom.decode(damaged, **PINS)
    raw[a, Y + 3, z] = "observer[facing=west]"
    with pytest.raises(ValueError):
        program_rom.decode(raw, **PINS)


@pytest.mark.parametrize(
    "position,state",
    [
        ((X, Y, ADDR[1] + 1), "redstone_wall_torch[facing=north]"),
        ((X, Y + 1, ADDR[0]), None),
        ((X - 1, Y + 2, ADDR[0]), "repeater[facing=west]"),
        ((X - 4, Y + 4, ADDR[0] + 3), "repeater[facing=south]"),
        ((X - 2, Y + 4, DATA[0]), "blue_stained_glass"),
        ((X - 2, Y + 3, ADDR[3] + 2), "redstone_torch"),
        ((X - 2, Y + 3, ADDR[5]), None),
        ((X - 129, Y + 6, DATA[20]), "repeater[delay=2,facing=east]"),
        ((X - 129, Y + 6, DATA[20]), "repeater[delay=1,facing=west]"),
        ((X - 129, Y + 6, DATA[20]), "repeater[delay=1,facing=east,facing=east]"),
        ((X - 1, Y + 5, DATA[2]), "cyan_concrete"),
        ((X - 1, Y + 5, DATA[5]), None),
        ((X, Y + 6, DATA[12]), "cyan_concrete"),
        ((X, Y + 5, DATA[12]), "redstone_torch"),
        ((X, Y + 3, ADDR[1]), "lever[face=floor,facing=east]"),
        ((X - 3, Y + 3, DATA[4]), "redstone_wire"),
        ((X - 130, Y + 6, DATA[8]), None),
        ((X + 1, Y + 6, DATA[0]), "repeater[facing=east]"),
        ((X - 131, Y + 6, DATA[0]), "repeater[facing=west]"),
        ((X - 129, Y + 6, DATA[-1] + 1), "repeater[facing=south]"),
    ],
)
def test_untrusted_geometry_cannot_impersonate_a_valid_rom(tile_blocks, position, state):
    raw = tile_blocks.copy()
    if state is None:
        del raw[position]
    else:
        raw[position] = state
    with pytest.raises(ValueError):
        program_rom.decode(raw, **PINS)


@pytest.mark.parametrize(
    "words", [None, [], [0] * 63, [0] * 65, [False] * 64, [-1] * 64, [1 << 32] * 64, [1.5] * 64]
)
def test_words_are_exact_unsigned_machine_words(words):
    with pytest.raises(ValueError, match="64"):
        program_rom.make(words, **PINS)


@pytest.mark.parametrize(
    "change",
    [
        {"x": True},
        {"y": -65},
        {"y": 314},
        {"y": 72.5},
        {"address_z": ADDR[:-1]},
        {"data_z": DATA[:-1]},
        {"address_z": (-30, -26, *ADDR[2:])},
        {"address_z": (-31, *ADDR[1:])},
        {"data_z": (ADDR[-1] + 2, *DATA[1:])},
        {"data_z": (DATA[0], *DATA[:-1])},
        {"address_z": [v + 1 for v in ADDR], "data_z": [v + 1 for v in DATA]},
    ],
)
def test_physical_pin_spacing_and_height(change):
    with pytest.raises(ValueError):
        program_rom.make(image(), **{**PINS, **change})
