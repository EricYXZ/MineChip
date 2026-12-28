"""Public offline delivery, relative placement and independent export checks."""

import csv
import hashlib
import io
import json
from zipfile import ZIP_DEFLATED, ZipFile

import nbtlib as nbt
import pytest

from minechip import cli
from rededa import delivery, litematic, structure_nbt, weave


def test_default_cli_exports_both_formats_without_a_world(tmp_path, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("compiling without --world must not start qualification")

    monkeypatch.setattr(weave, "release", unexpected)
    source = tmp_path / "inverter.sv"
    source.write_text("module inverter(input a, output y); assign y = ~a; endmodule\n")
    project = tmp_path / "design"
    # Deliberately omit --offline and --world.
    assert cli.main([str(source), "--out", str(project), "--effort", "fast"]) in (None, 0)
    exports = project / "exports"
    record = delivery.audit(project)
    assert record["state"] == "parked-layout"
    assert list(record["files"])[:2] == ["litematic", "nbt"]
    assert not (project / "inverter.zip").exists()
    assert cli.main(["export", str(project), "--verify"]) == 0
    a = litematic.read(exports / "inverter.litematic")
    b = structure_nbt.read(exports / "inverter.nbt")
    assert a["size"] == b["size"] == record["size"]
    assert a["blocks"] == b["blocks"] and len(a["blocks"]) == record["blocks"]
    ports = record["ports"]
    assert "powered=false" in b["blocks"][tuple(ports["inputs"]["a"])]
    assert b["blocks"][tuple(ports["outputs"]["y"])] == "redstone_lamp[lit=true]"


LOW = (-73, -33, -112)


def point(dx, dy, dz):
    return (LOW[0] + dx, LOW[1] + dy, LOW[2] + dz)


def boundary_project(project, last):
    # The first 48-wide cell ends at local 47. Put a comparator exactly
    # on a corner of the next cell and preserve its local position in both
    # formats. The X, Y and Z boundaries are crossed independently.
    blocks = {LOW: "gold_block", point(47, 47, 47): "blue_concrete"}
    if last > 47:
        for pos in ((48, 0, 0), (0, 48, 0), (0, 0, 48), (48, 48, 0), (48, 0, 48), (0, 48, 48)):
            blocks[point(*pos)] = "yellow_terracotta"
    high = point(last, last, last)
    blocks[high] = "comparator[facing=east,mode=subtract,powered=false]"
    layout = dict(
        top="SliceCase",
        blocks=[[*q, state] for q, state in blocks.items()],
        inputs={"in": LOW},
        outputs={"out": high},
    )
    (project / "layout.json").write_text(json.dumps(layout))
    return blocks, high


@pytest.mark.parametrize("last", [47, 48])
def test_inclusive_negative_coordinates_and_slices_reassemble(tmp_path, last):
    expected, high = boundary_project(tmp_path, last)
    record = delivery.export(tmp_path)
    folder = tmp_path / "exports"
    assert record == delivery.audit(tmp_path)
    assert record["low"] == list(LOW) and record["high"] == list(high)
    assert record["size"] == [last + 1] * 3 and record["block_entities"] == 1
    assert record["ports"] == {"inputs": {"in": [0, 0, 0]}, "outputs": {"out": [last] * 3}}
    lite = litematic.read(folder / "SliceCase.litematic", origin=LOW)
    whole = structure_nbt.read(folder / "slicecase.nbt", origin=LOW)
    assert lite["blocks"] == whole["blocks"] == expected
    for result in (lite, whole):
        assert set(result["block_entities"]) == {high}
        entity = result["block_entities"][high]
        assert entity["id"] == "minecraft:comparator" and entity["OutputSignal"] == 0
    assert tuple(lite["block_entities"][high][k] for k in "xyz") == high
    if last == 47:
        assert "parts" not in record["files"] and not list(folder.glob("*.zip"))
        return
    parts = record["files"]["parts"]
    assert parts["count"] == 8 and parts["max_axis"] == 48
    reconstructed, entities = {}, {}
    with ZipFile(folder / parts["name"]) as archive:
        rows = list(csv.DictReader(io.StringIO(archive.read("placements.csv").decode("ascii"))))
        assert len(rows) == 8
        for row in rows:
            delta = tuple(int(row["d" + axis]) for axis in "xyz")
            assert set(delta) <= {0, 48}
            size = [int(row["size_" + axis]) for axis in "xyz"]
            assert size == [48 if component == 0 else 1 for component in delta]
            resource = row["name"].removeprefix("minechip:")
            raw = archive.read(f"generated/minechip/structure/{resource}.nbt")
            assert hashlib.sha256(raw).hexdigest() == row["sha256"]
            part = tmp_path / "part.nbt"
            part.write_bytes(raw)
            piece = structure_nbt.read(part, origin=point(*delta))
            assert piece["size"] == size and len(piece["blocks"]) == int(row["blocks"])
            assert piece["blocks"].keys().isdisjoint(reconstructed)
            reconstructed.update(piece["blocks"])
            entities.update(piece["block_entities"])
    assert reconstructed == expected and entities == whole["block_entities"]


def reseal(path, entry):
    entry.update(bytes=path.stat().st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("litematic", "block entity data"),
        ("nbt", "hardware round trip"),
        ("placement", "structure placement"),
        ("slice", "hardware round trip"),
        ("manifest", "implementation manifest"),
    ],
)
def test_relabeling_hashes_cannot_hide_semantic_damage(tmp_path, damage, reason):
    boundary_project(tmp_path, 48)
    record = delivery.export(tmp_path)
    folder = tmp_path / "exports"
    if damage == "manifest":
        record["ports"]["outputs"]["out"][0] -= 1
    elif damage in ("nbt", "litematic"):
        entry = record["files"][damage]
        path = folder / entry["name"]
        root = nbt.load(path)
        if damage == "nbt":
            root["palette"][0]["id"] = nbt.String("minecraft:diamond_block")
        else:
            root["Regions"]["SliceCase"]["TileEntities"][0]["OutputSignal"] = nbt.Int(9)
        root.save(path, gzipped=True)
        reseal(path, entry)
    else:
        entry = record["files"]["parts"]
        path = folder / entry["name"]
        with ZipFile(path) as archive:
            members = {key: archive.read(key) for key in archive.namelist()}
        table = list(csv.reader(io.StringIO(members["placements.csv"].decode("ascii"))))
        if damage == "placement":
            table[1][1] = "1"
        else:
            first = "generated/minechip/structure/slicecase/p0000.nbt"
            part = tmp_path / "changed.nbt"
            part.write_bytes(members[first])
            root = nbt.load(part)
            root["palette"][0]["id"] = nbt.String("minecraft:stone")
            root.save(part, gzipped=True)
            members[first] = part.read_bytes()
            table[1][-1] = hashlib.sha256(members[first]).hexdigest()
        text = io.StringIO(newline="")
        csv.writer(text).writerows(table)
        members["placements.csv"] = text.getvalue().encode("ascii")
        with ZipFile(path, "w", ZIP_DEFLATED) as archive:
            for key, value in members.items():
                archive.writestr(key, value)
        reseal(path, entry)
    (folder / "implementation.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match=reason):
        delivery.audit(tmp_path)
