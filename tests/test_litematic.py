"""Independent format oracles for the MineChip Litematica interchange."""

from copy import deepcopy
import gzip
import hashlib
import struct

import nbtlib as n
import pytest

from rededa import litematic


def _xyz(x, y, z):
    return n.Compound(x=n.Int(x), y=n.Int(y), z=n.Int(z))


def _state(tag):
    name = str(tag["Name"])
    props = tag.get("Properties", {})
    assert name.startswith("minecraft:")
    assert all(isinstance(v, n.String) for v in props.values())
    return name.removeprefix("minecraft:") + (
        "[" + ",".join(f"{k}={props[k]}" for k in sorted(props)) + "]" if props else ""
    )


@pytest.mark.parametrize("states", [0, 1, 2, 3, 4, 7, 8, 15, 16, 31, 32, 63, 64, 127, 128])
def test_independent_integer_oracle_checks_crossing_longs_and_xyz_order(tmp_path, states):
    # A single large integer serves as the oracle. No boundary-case
    # handling or packing operations are shared with the implementation.
    path = tmp_path / "packing.litematic"
    low = (-34, -18, 12)
    blocks = {}
    cell = []
    for index in range(11 * 3 * 9):
        x, z, y = index % 11, index // 11 % 9, index // 99
        if states and index % 5 != 0:
            number = len(blocks) % states
            state = f"note_block[instrument=i{number // 25},note={number % 25}]"
            blocks[x - 34, y - 18, z + 12] = state
        else:
            state = "air"
        cell.append(state)
    summary = litematic.write(path, name="矩阵", low=low, high=(-24, -16, 20), blocks=blocks)
    assert summary["bits_per_block"] == max(2, states.bit_length())
    assert summary["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert summary["bytes"] == path.stat().st_size
    document = n.load(path)
    assert (document["Version"], document["SubVersion"], document["MinecraftDataVersion"]) == (
        7,
        1,
        5136,
    )
    assert document["Metadata"]["EnclosingSize"] == _xyz(11, 3, 9)
    assert document["Metadata"]["TotalBlocks"] == len(blocks)
    assert document["Metadata"]["TotalVolume"] == 297
    region = document["Regions"]["矩阵"]
    assert region["Position"] == _xyz(0, 0, 0)
    assert region["Size"] == _xyz(11, 3, 9)
    palette = [_state(tag) for tag in region["BlockStatePalette"]]
    assert len(palette) == states + 1 and palette[0] == "air"
    ids = {name: i for i, name in enumerate(palette)}
    expected = sum(ids[value] << (i * summary["bits_per_block"]) for i, value in enumerate(cell))
    raw = region["BlockStates"]
    assert len(raw) == (297 * summary["bits_per_block"] + 63) // 64
    assert sum((int(v) % 2**64) << (64 * i) for i, v in enumerate(raw)) == expected
    assert litematic.read(path, origin=low)["blocks"] == blocks


def test_repeatable_export_and_entity_relocation_do_not_mutate_the_world(tmp_path):
    point = (107, -2, 36)
    low = (100, -4, 32)
    high = (111, 4, 41)
    blocks = {
        point: "minecraft:comparator[mode=subtract,powered=true,facing=west]",
        low: "stone",
        high: "minecraft:chest[facing=north]",
        (101, -1, 35): "minecraft:stone",
    }
    entities = {
        point: n.Compound(
            **_xyz(*point), id=n.String("minecraft:comparator"), OutputSignal=n.Int(8)
        ),
        high: n.Compound(
            id=n.String("minecraft:chest"),
            Items=n.List[n.Compound](
                [
                    n.Compound(
                        id=n.String("minecraft:quartz"),
                        count=n.Int(3),
                        Slot=n.Byte(5),
                        extra=_xyz(90, 91, 92),
                    )
                ]
            ),
        ),
    }
    before = deepcopy(entities)
    a, b = tmp_path / "one.litematic", tmp_path / "two.litematic"
    options = dict(name="红石 CPU", description="ROM 和拨杆", low=low, high=high)
    litematic.write(a, blocks=blocks, block_entities=entities, **options)
    litematic.write(
        b,
        blocks=dict(reversed(blocks.items())),
        block_entities=dict(reversed(entities.items())),
        **options,
    )
    assert a.read_bytes() == b.read_bytes() and entities == before
    document = n.load(a)
    region = next(iter(document["Regions"].values()))
    assert all(not region[key] for key in ("Entities", "PendingBlockTicks", "PendingFluidTicks"))
    first, second = region["TileEntities"]
    assert [int(first[k]) for k in "xyz"] == [7, 2, 4]
    assert [int(second[k]) for k in "xyz"] == [11, 8, 9]
    assert second["Items"][0]["extra"] == _xyz(90, 91, 92)
    assert len(region["BlockStatePalette"]) == 4
    moved = litematic.read(a, origin=(1, 2, 3))
    assert moved["name"] == "红石 CPU" and moved["description"] == "ROM 和拨杆"
    assert moved["size"] == [12, 9, 10]
    assert moved["blocks"][8, 4, 7] == "comparator[facing=west,mode=subtract,powered=true]"
    comparator = moved["block_entities"][8, 4, 7]
    assert comparator["OutputSignal"] == 8 and [int(comparator[k]) for k in "xyz"] == [8, 4, 7]
    assert moved["block_entities"][12, 10, 12]["Items"][0]["extra"] == _xyz(90, 91, 92)


def test_java_modified_utf_and_nested_typed_arrays(tmp_path):
    path = tmp_path / "typed.litematic"
    label = "刻度\x00😀"
    tile = n.Compound(
        id=n.String("minecraft:chest"),
        CustomName=n.String(label),
        Bytes=n.ByteArray([-128, 0, 127]),
        Ints=n.IntArray([-3, 10]),
        Longs=n.LongArray([-(2**63), 2**63 - 1]),
    )
    litematic.write(
        path,
        name=label,
        low=(0, 0, 0),
        high=(0, 0, 0),
        blocks={(0, 0, 0): "chest"},
        block_entities={(0, 0, 0): tile},
    )
    # A Java writeUTF reader sees an encoded zero and a UTF-16 surrogate pair.
    assert b"\xc0\x80\xed\xa0\xbd\xed\xb8\x80" in gzip.decompress(path.read_bytes())
    snapshot = litematic.read(path)
    entity = snapshot["block_entities"][0, 0, 0]
    assert snapshot["name"] == entity["CustomName"] == label
    for key in ("Ints", "Longs", "Bytes"):
        assert type(tile[key]) is type(entity[key]) and list(entity[key]) == list(tile[key])


def test_chunked_sparse_unpack_with_a_non_power_of_two_palette(tmp_path):
    path = tmp_path / "sparse.litematic"
    points = (0, 1, 21, 65_535, 65_536, 65_537, 131_070)
    blocks = {(x, 0, 0): f"composter[level={i}]" for i, x in enumerate(points)}
    litematic.write(path, name="sparse", blocks=blocks, low=(0, 0, 0), high=(131_070, 0, 0))
    assert litematic.read(path)["blocks"] == blocks


def test_import_signed_multiregion_v6_and_vanilla_palette_spelling(tmp_path):
    # Build an external file with nbtlib alone. The first region points
    # west and north. Its local storage still starts at its minimum corner.
    path = tmp_path / "external.litematic"
    palette = n.List[n.Compound](
        [
            n.Compound(id=n.String("minecraft:air")),
            n.Compound(
                id=n.String("minecraft:comparator"), properties=n.Compound(facing=n.String("south"))
            ),
            n.Compound(Name=n.String("minecraft:stone")),
        ]
    )
    left = n.Compound(
        Position=_xyz(4, 3, 7),
        Size=_xyz(-3, 2, -2),
        BlockStatePalette=palette,
        BlockStates=n.LongArray([1 | (2 << 22)]),
        TileEntities=n.List[n.Compound](
            [
                n.Compound(
                    **_xyz(0, 0, 0), id=n.String("minecraft:comparator"), OutputSignal=n.Int(12)
                )
            ]
        ),
    )
    right = n.Compound(
        Position=_xyz(6, 3, 6),
        Size=_xyz(1, 1, 1),
        BlockStatePalette=palette,
        BlockStates=n.LongArray([2]),
    )
    doc = n.File(
        dict(
            Version=n.Int(6),
            MinecraftDataVersion=n.Int(3953),
            Metadata=n.Compound(
                Name=n.String("signed"), RegionCount=n.Int(2), EnclosingSize=_xyz(5, 2, 2)
            ),
            Regions=n.Compound(A=left, B=right),
        )
    )
    doc.save(path, gzipped=True)
    imported = litematic.read(path, origin=(10, -10, 20))
    assert imported["blocks"] == {
        (12, -7, 26): "comparator[facing=south]",
        (14, -6, 27): "stone",
        (16, -7, 26): "stone",
    }
    assert imported["block_entities"][12, -7, 26]["OutputSignal"] == 12
    assert imported["version"] == 6 and imported["region_count"] == 2


@pytest.mark.parametrize(
    "fault",
    [
        "truncated",
        "outside",
        "trailing",
        "padding",
        "wrong_count",
        "wrong_palette",
        "duplicate_key",
    ],
)
def test_corrupt_data_never_creates_a_silent_empty_layout(tmp_path, fault):
    path = tmp_path / "bad.litematic"
    litematic.write(path, name="a", low=(0, 0, 0), high=(2, 0, 0), blocks={(1, 0, 0): "stone"})
    document = n.load(path)
    region = document["Regions"]["a"]
    if fault == "truncated":
        path.write_bytes(path.read_bytes()[:-4])
    elif fault == "duplicate_key":
        raw = gzip.decompress(path.read_bytes())
        field = b"\x03\x00\x07Version" + struct.pack(">i", 7)
        path.write_bytes(gzip.compress(raw[:3] + field + raw[3:]))
    elif fault == "trailing":
        path.write_bytes(gzip.compress(gzip.decompress(path.read_bytes()) + b"?"))
    else:
        if fault == "outside":
            region["BlockStates"] = n.LongArray([3])
        if fault == "padding":
            region["BlockStates"] = n.LongArray([1 << 55])
        if fault == "wrong_count":
            document["Metadata"]["TotalBlocks"] = n.Int(0)
        if fault == "wrong_palette":
            region["BlockStatePalette"][1]["id"] = n.String("minecraft:dirt")
        document.save(path, gzipped=True)
    with pytest.raises(ValueError):
        litematic.read(path)


def test_invalid_export_cannot_replace_an_existing_schematic(tmp_path):
    path = tmp_path / "safe.litematic"
    path.write_bytes(b"existing")
    options = dict(path=path, name="test", low=(0, 0, 0), high=(1, 0, 0))
    for blocks in ({(2, 0, 0): "stone"}, {(0, 0, 0): "chest[a=1,a=2]"}, {(0, 0, 0): "air"}):
        with pytest.raises(ValueError):
            litematic.write(blocks=blocks, **options)
    with pytest.raises(ValueError, match="orphan"):
        litematic.write(
            blocks={},
            block_entities={(0, 0, 0): n.Compound(id=n.String("minecraft:chest"))},
            **options,
        )
    with pytest.raises(ValueError, match="UTF length"):
        litematic.write(blocks={}, description="哈" * 22000, **options)
    assert path.read_bytes() == b"existing"


def test_malformed_array_length_and_encoded_property_injection_are_rejected(tmp_path):
    path = tmp_path / "bad.litematic"
    # One short stream declaring a 16-GiB LongArray.
    path.write_bytes(gzip.compress(b"\x0a\x00\x00\x0c\x00\x01X\x7f\xff\xff\xff"))
    with pytest.raises(ValueError, match="truncated"):
        litematic.read(path)
    litematic.write(path, name="board", low=(0, 0, 0), high=(1, 0, 0), blocks={(0, 0, 0): "lever"})
    doc = n.load(path)
    entry = doc["Regions"]["board"]["BlockStatePalette"][1]
    entry["Properties"] = n.Compound(facing=n.String("west,powered=true"))
    doc.save(path, gzipped=True)
    with pytest.raises(ValueError, match="palette"):
        litematic.read(path)
