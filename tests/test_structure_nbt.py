"""Verify the actual binary schema independently of the streaming reader."""

import gzip
import hashlib
import io
from zipfile import ZipFile

import nbtlib as nbt
import pytest

from rededa import structure_nbt as structure
from tools import verify_java_structure


LOW = (-221, -54, 77)
HIGH = (-174, -7, 124)
BLOCKS = {
    LOW: "minecraft:repeater[facing=east,delay=2,locked=false,powered=true]",
    (-201, -42, 81): "yellow_concrete",
    HIGH: "comparator[facing=north,mode=compare,powered=true]",
    (-175, -52, 101): "minecraft:yellow_concrete",
}
COMPARATOR = nbt.Compound(id=nbt.String("minecraft:comparator"), OutputSignal=nbt.Int(13))


def write(file, **overrides):
    args = dict(name="chip", low=LOW, high=HIGH, blocks=BLOCKS, block_entities={HIGH: COMPARATOR})
    return structure.write(file, **{**args, **overrides})


def test_native_template_has_relative_int_lists_and_26_4_names(tmp_path):
    path = tmp_path / "nested/chip.nbt"
    report = write(path)
    produced = path.read_bytes()
    assert report == dict(
        name="chip",
        size=[48] * 3,
        blocks=4,
        block_entities=1,
        palette=3,
        structure_block_compatible=True,
        data_version=5136,
        bytes=len(produced),
        sha256=hashlib.sha256(produced).hexdigest(),
    )
    assert structure.MAX_SIZE_PER_AXIS == 48
    assert produced.startswith(b"\x1f\x8b")
    root = nbt.File.parse(io.BytesIO(gzip.decompress(produced)))
    assert root.root_name == ""
    assert set(root) == {"size", "entities", "blocks", "palette", "DataVersion"}
    assert isinstance(root["DataVersion"], nbt.Int) and root["DataVersion"] == 5136
    assert isinstance(root["size"], nbt.List[nbt.Int]) and root["size"] == [48] * 3
    assert root["entities"] == []
    assert isinstance(root["palette"], nbt.List[nbt.Compound])
    assert root["palette"][0] == {
        "id": "minecraft:repeater",
        "properties": {"facing": "east", "delay": "2", "locked": "false", "powered": "true"},
    }
    assert root["palette"][1] == {"id": "minecraft:yellow_concrete"}
    assert all(isinstance(v, nbt.String) for v in root["palette"][0]["properties"].values())
    assert [entry["state"] for entry in root["blocks"]] == [0, 1, 2, 1]
    assert all(
        isinstance(entry["state"], nbt.Int) and isinstance(entry["pos"], nbt.List[nbt.Int])
        for entry in root["blocks"]
    )
    assert root["blocks"][0]["pos"] == [0, 0, 0]
    assert root["blocks"][2] == {"pos": [47, 47, 47], "state": 2, "nbt": COMPARATOR}
    assert "nbt" not in root["blocks"][3]
    # A stable gzip header does not contain the temporary output filename.
    write(tmp_path / "again.nbt")
    assert produced == (tmp_path / "again.nbt").read_bytes()
    result = structure.read(path, origin=LOW)
    assert result["size"] == report["size"] and result["data_version"] == 5136
    assert result["blocks"] == {p: s.removeprefix("minecraft:") for p, s in BLOCKS.items()}
    assert result["block_entities"] == {HIGH: COMPARATOR}
    local = structure.read(path)
    assert local["block_entities"] == {(47, 47, 47): COMPARATOR}


def test_large_sparse_files_and_empty_slices_do_not_allocate_the_volume(tmp_path):
    path = tmp_path / "whole.nbt"
    limit = (20000, 30000, 40000)
    blocks = {LOW: "stone", limit: "redstone_torch[lit=false]"}
    report = write(path, high=limit, blocks=blocks, block_entities=None)
    assert not report["structure_block_compatible"] and report["bytes"] < 1024
    result = structure.read(path, origin=LOW)
    assert result["blocks"] == blocks and result["size"] == [20222, 30055, 39924]
    assert not result["structure_block_compatible"]
    write(path, blocks={}, block_entities=None)
    assert structure.read(path)["blocks"] == {}


def test_sign_uses_java_modified_utf_and_preserves_typed_entities(tmp_path):
    text = "芯片💡\0A"
    sign = nbt.Compound(
        id=nbt.String("minecraft:sign"),
        front_text=nbt.Compound(
            messages=nbt.List[nbt.String]([text, "二", "", ""]), has_glowing_text=nbt.Byte(1)
        ),
        is_waxed=nbt.Byte(0),
        foo=nbt.Short(-1),
        bar=nbt.Long(2**44),
        small=nbt.Float(0.25),
        large=nbt.Double(1.25),
        array_b=nbt.ByteArray([-1, 127]),
        array_i=nbt.IntArray([-2, 3]),
        array_l=nbt.LongArray([2**44, -1]),
        empty=nbt.List[nbt.String]([]),
    )
    path = tmp_path / "sign.nbt"
    write(path, blocks={LOW: "oak_sign[rotation=1,waterlogged=false]"}, block_entities={LOW: sign})
    raw = gzip.decompress(path.read_bytes())
    # The supplementary code point takes two three-byte surrogate encodings.
    assert b"\xed\xa0\xbd\xed\xb2\xa1\xc0\x80A" in raw and text.encode("utf-8") not in raw
    got = structure.read(path, origin=LOW)["block_entities"][LOW]
    assert got.snbt() == sign.snbt()
    assert got["front_text"]["messages"][0] == text
    assert got["empty"].subtype is nbt.String


def test_independent_vanilla_field_order_and_explicit_air(tmp_path):
    def pos(*values):
        return nbt.List[nbt.Int](values)

    # Original templates can have the entity payload first, palette after
    # blocks and dimensions anywhere in the root compound.
    root = nbt.File(
        dict(
            blocks=nbt.List[nbt.Compound](
                [
                    nbt.Compound(nbt=COMPARATOR, pos=pos(1, 2, 3), state=nbt.Int(1)),
                    nbt.Compound(state=nbt.Int(0), pos=pos(0, 0, 0)),
                ]
            ),
            palette=nbt.List[nbt.Compound](
                [
                    nbt.Compound(id=nbt.String("minecraft:air")),
                    nbt.Compound(
                        id=nbt.String("minecraft:comparator"),
                        properties=nbt.Compound(powered=nbt.String("true")),
                    ),
                ]
            ),
            size=pos(2, 3, 4),
            DataVersion=nbt.Int(5136),
            entities=nbt.List[nbt.Compound]([nbt.Compound(blockPos=pos(0, 0, 0))]),
        )
    )
    file = tmp_path / "native.nbt"
    root.save(file, gzipped=True)
    result = structure.read(file, origin=(1, 2, 3))
    assert result["blocks"] == {(1, 2, 3): "air", (2, 4, 6): "comparator[powered=true]"}
    assert result["entities"] == [{"blockPos": [0, 0, 0]}]
    assert result["block_entities"] == {(2, 4, 6): COMPARATOR}


@pytest.mark.parametrize(
    "fields",
    [
        {"low": (0, 0, 0)},
        {"high": (1, 2, False)},
        {"data_version": 3333},
        {"blocks": {HIGH: "air"}},
        {"blocks": {HIGH: "mod:stone"}},
        {"blocks": {HIGH: "repeater[delay=1,delay=2]"}},
        {"blocks": {HIGH: "redstone_lamp[lit]"}},
        {"blocks": {HIGH: "minecraft:minecraft:stone"}},
        {"blocks": {HIGH: "stone", (-300, -33, 100): "redstone_block"}},
        {"block_entities": {(0, 0, 0): COMPARATOR}},
        {"block_entities": {LOW: {"id": "minecraft:sign"}}},
        {"block_entities": {HIGH: nbt.Compound(id="untyped")}},
    ],
)
def test_reject_invalid_inputs_and_preserve_existing_artifacts(tmp_path, fields):
    path = tmp_path / "keep.nbt"
    path.write_bytes(b"previous")
    with pytest.raises(ValueError, match="Java structure"):
        write(path, **fields)
    assert path.read_bytes() == b"previous" and list(tmp_path.iterdir()) == [path]


def uppercase_palette(root):
    value = root["palette"][0]
    value["Name"] = value.pop("id")
    value["Properties"] = value.pop("properties")


@pytest.mark.parametrize(
    "corrupt",
    [
        uppercase_palette,
        lambda r: r["blocks"][0].update(state=nbt.Int(-1)),
        lambda r: r["blocks"][1].update(state=nbt.Int(3)),
        lambda r: r["blocks"][0].update(pos=r["blocks"][1]["pos"]),
        lambda r: r["blocks"][1].update(pos=nbt.List[nbt.Int]((0, 0, 48))),
        lambda r: r["blocks"][1].update(pos=nbt.IntArray((0, 0, 0))),
        lambda r: r.update(size=nbt.IntArray((48, 48, 48))),
        lambda r: r.update(DataVersion=nbt.Int(100)),
        lambda r: r.update(palettes=nbt.List([])),
        lambda r: r["blocks"][2].update(nbt=nbt.Int(1)),
    ],
)
def test_readback_rejects_corrupt_or_ambiguous_structures(tmp_path, corrupt):
    path = tmp_path / "bad.nbt"
    write(path)
    root = nbt.load(path)
    corrupt(root)
    root.save(path, gzipped=True)
    with pytest.raises(ValueError, match="Java structure"):
        structure.read(path)


def test_structure_integrity_requires_complete_gzip_and_nbt(tmp_path):
    path = tmp_path / "broken.nbt"
    write(path)
    raw = path.read_bytes()
    data = gzip.decompress(raw)
    for corrupt in (raw[:50], gzip.compress(data[:50]), gzip.compress(data + b"x"), b"not gzip"):
        path.write_bytes(corrupt)
        with pytest.raises(ValueError, match="Java structure"):
            structure.read(path)


def test_java_verifier_only_stages_manifest_bound_parts(tmp_path):
    file = tmp_path / "whole.nbt"
    report = write(file)
    header = ",".join(verify_java_structure.FIELDS) + "\n"
    line = "minechip:chip/p0,0,0,0,48,48,48,4," + report["sha256"] + "\n"
    archive = tmp_path / "parts.zip"

    def save(csv, data):
        with ZipFile(archive, "w") as z:
            z.writestr("placements.csv", csv)
            z.writestr("generated/minechip/structure/chip/p0.nbt", data)

    save(header + line, file.read_bytes())
    manifest, count = verify_java_structure._parts(archive, tmp_path)
    assert count == 1 and manifest.read_text() == "0,0,0,48,48,48,4\n"
    assert (tmp_path / "part-0.nbt").read_bytes() == file.read_bytes()
    for csv, data in (
        (header + line, b"wrong payload"),
        (header + line * 2, file.read_bytes()),
        (header + line.replace("chip/p0", "../bad"), file.read_bytes()),
    ):
        save(csv, data)
        with pytest.raises(ValueError):
            verify_java_structure._parts(archive, tmp_path)
