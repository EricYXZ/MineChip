"""Independent checks of wire encodings, coordinates and generated commands."""

import gzip
import hashlib
import io
import json
from pathlib import Path
from zipfile import ZipFile

import nbtlib as nbt
import pytest

from minechip import cli
from rededa import delivery, structure_nbt
from rededa.export.construction import loading, materials
from rededa.export.transform import rotate_state, replacements


def project(root, state="redstone_wall_torch[facing=east]", *, clock=False):
    layout = dict(
        top="Split",
        inputs={"clk": [-17, 64, -1]},
        outputs={"Y": [31, 68, 5]},
        blocks=[
            [-17, 64, -1, "lever[powered=false,facing=north,face=wall]"],
            [31, 68, 5, state],
            [30, 66, 4, "repeater[facing=north,delay=4]"],
        ],
    )
    if clock:
        layout["clock"] = "clk"
        layout["blocks"][0][3] = "lever[powered=true]"
    (root / "layout.json").write_text(json.dumps(layout))
    return root


@pytest.mark.parametrize(
    "java,version,pack,plural,strict",
    [
        ("26.4.1", 5141, 129, False, True),
        ("26.4", 5136, 129, False, True),
        ("1.21.4", 4189, 61, False, False),
        ("1.21.1", 3955, 48, False, False),
        ("1.20.4", 3700, 26, True, False),
    ],
)
def test_each_target_has_real_slices_and_correct_vanilla_directories(
    tmp_path, java, version, pack, plural, strict
):
    record = delivery.export(project(tmp_path), target_version=java, at=(-80, 55, 34))
    where = tmp_path / "exports"
    assert record == delivery.audit(tmp_path, target_version=java)
    assert record["data_version"] == version
    assert record["target"]["java"] == java
    assert record["construction"]["origin"] == [-80, 55, 34]
    assert record["construction"]["last"] == [-32, 59, 40]
    assert "RUN" in (where / "construction.txt").read_text(encoding="utf8")
    n = nbt.load(where / "split.nbt")
    assert n["DataVersion"] == version
    assert set(n["palette"][0]) == ({"id", "properties"} if strict else {"Name", "Properties"})
    assert nbt.load(where / "Split.litematic")["MinecraftDataVersion"] == version
    directory = "structures" if plural else "structure"
    functions = "functions" if plural else "function"
    with (
        ZipFile(where / "split-datapack.zip") as z,
        ZipFile(where / "split-structures.zip") as manual,
    ):
        meta = json.loads(z.read("pack.mcmeta"))["pack"]
        if strict:
            assert meta["min_format"] == meta["max_format"] == [pack, 0]
        else:
            assert meta["pack_format"] == pack
        lines = z.read(f"data/minechip/{functions}/split/assemble.mcfunction").decode().splitlines()
        suffix = " none none 1 0 strict" if strict else ""
        assert lines[1:] == [
            f"place template minechip:split/p000{i} ~{dx} ~0 ~0{suffix}"
            for i, dx in enumerate([0, 48])
        ]
        for index in range(2):
            part = f"minechip/{directory}/split/p000{index}.nbt"
            raw = z.read("data/" + part)
            assert raw == z.read("generated/" + part) == manual.read("generated/" + part)
            assert nbt.File.parse(io.BytesIO(gzip.decompress(raw)))["DataVersion"] == version
    with pytest.raises(ValueError, match="wrong target"):
        delivery.audit(tmp_path, target_version="1.21.1" if java != "1.21.1" else "26.4")


def test_datapack_commands_are_verified_even_with_resealed_manifest(tmp_path):
    report = delivery.export(project(tmp_path))
    item = report["files"]["datapack"]
    file = tmp_path / "exports" / item["name"]
    with ZipFile(file) as z:
        payloads = {key: z.read(key) for key in z.namelist()}
    with ZipFile(file, "w") as z:
        for key, value in payloads.items():
            z.writestr(key, value + b"say edited\n" if key.endswith(".mcfunction") else value)
    item.update(bytes=file.stat().st_size, sha256=hashlib.sha256(file.read_bytes()).hexdigest())
    file.with_name("implementation.json").write_text(json.dumps(report))
    with pytest.raises(ValueError, match="changed datapack"):
        delivery.audit(tmp_path)


def test_capability_and_control_rejections_do_not_replace_previous_exports(tmp_path):
    project(tmp_path, "waxed_copper_bulb")
    report = delivery.export(tmp_path)
    with pytest.raises(ValueError, match="has no waxed_copper_bulb"):
        delivery.export(tmp_path, target_version="1.20.4")
    assert delivery.audit(tmp_path) == report
    project(tmp_path, clock=True)
    with pytest.raises(ValueError, match="RUN and CLK"):
        delivery.export(tmp_path)
    assert json.loads((tmp_path / "exports/implementation.json").read_bytes()) == report


def test_loading_negative_coordinates_and_rectangles_fit_forceload():
    plan = loading((-17, 65, -1), (40, 9, 17))
    assert plan["add"] == ["/forceload add -17 -1 22 15"]
    assert plan["chunk_min"] == [-2, -1] and plan["chunk_max"] == [1, 0]
    assert plan["radius_chunks"] == 2
    assert plan["anchor"] == [-8, 65, -8]
    plan = loading((-257, 65, -312), (876, 17, 821))
    covered = set()
    for cmd in plan["add"]:
        a, b, c, d = [int(x) // 16 for x in cmd.split()[2:]]
        tile = {(x, z) for x in range(a, c + 1) for z in range(b, d + 1)}
        assert len(tile) <= 256 and covered.isdisjoint(tile)
        covered.update(tile)
    assert len(covered) == plan["chunks"] and (619 // 16, 509 // 16) in covered
    assert len(plan["remove"]) == len(plan["add"])


def test_shared_recipe_batches_and_safe_color_classes():
    bill = materials(
        dict(
            enumerate(
                [
                    "repeater",
                    "comparator",
                    "redstone_wall_torch",
                    "redstone_wire",
                    "waxed_copper_bulb",
                    "iron_trapdoor",
                    "red_concrete",
                    "lever",
                ]
            )
        )
    )
    assert bill["ingredients"] == {
        "log": 1,
        "redstone": 9,
        "stone": 6,
        "quartz": 1,
        "blaze_rod": 1,
        "copper_ingot": 27,
        "honeycomb": 3,
        "iron_ingot": 4,
        "cobblestone": 1,
        "sand": 4,
        "gravel": 4,
        "red_dye": 1,
    }
    assert bill["surplus"]["stick"] == 1 and bill["surplus"]["red_concrete"] == 7
    for change in (
        "black_terracotta=black_wool",
        "red_concrete=glass",
        "glass=lever",
        "iron_block=air",
    ):
        with pytest.raises(ValueError):
            replacements([change])


@pytest.mark.parametrize(
    "raw,want",
    [
        ("powered_rail[shape=east_west]", "shape=north_south"),
        ("rail[shape=ascending_north]", "shape=ascending_east"),
        ("rail[shape=north_east]", "shape=south_east"),
        ("oak_stairs[facing=west,shape=outer_left]", "facing=north,shape=outer_left"),
        ("observer[facing=up]", "facing=up"),
        ("deepslate_brick_wall[east=tall,west=low]", "south=tall,up=true"),
        ("oak_sign[rotation=15]", "rotation=3"),
        ("oak_log[axis=x]", "axis=z"),
    ],
)
def test_quarter_turn_state(raw, want):
    assert want in rotate_state(raw, 1)


@pytest.mark.parametrize(
    "angle,lever,output",
    [(90, [6, 0, 0], [0, 4, 48]), (180, [48, 0, 6], [0, 4, 0]), (270, [0, 0, 48], [6, 4, 0])],
)
def test_rotation_updates_ports_and_keeps_the_input_file(tmp_path, angle, lever, output):
    project(tmp_path)
    before = (tmp_path / "layout.json").read_bytes()
    r = delivery.export(tmp_path, rotate=angle)
    assert delivery.audit(tmp_path) == r
    assert r["ports"] == {"inputs": {"clk": lever}, "outputs": {"Y": output}}
    assert (tmp_path / "layout.json").read_bytes() == before
    assert "lever" in structure_nbt.read(tmp_path / "exports/split.nbt")["blocks"][tuple(lever)]


def test_clocked_export_reruns_extraction_and_leaves_signoff_intact(tmp_path):
    path = Path(__file__).resolve().parents[1] / "examples/clocked/bcd_counter.sv"
    assert cli.main(
        [str(path), "--clock-source", "ring", "--effort", "fast", "--out", str(tmp_path)]
    ) in (0, None)
    original = delivery.audit(tmp_path)
    data = (tmp_path / "signoff.json").read_bytes()
    report = delivery.export(tmp_path, rotate=90, replace=["blue_concrete=blue_wool"])
    assert report["transform_lvs"]["status"] == "PASS"
    assert report["size"] == original["size"][::-1]
    assert "blue_wool" in report["materials"]["blocks"]
    assert (tmp_path / "signoff.json").read_bytes() == data
    assert report == delivery.audit(tmp_path)
