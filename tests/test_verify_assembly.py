"""Exercise the opt-in assembly lab staging without a running game."""

from __future__ import annotations

from pathlib import Path
import json

import nbtlib as nbt
import pytest

from minechip.lab import assembly
from rededa import delivery, weave
from tools import verify_java_structure
from tools.verify_assembly import controls

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def split(tmp_path, monkeypatch):
    project = tmp_path / "split"
    weave.build(
        EXAMPLES / "long_input.sv",
        out=project,
        physical=dict(input_span=69, io="rail", effort="fast"),
        trace=EXAMPLES / "long_input.csv",
    )
    monkeypatch.setattr(assembly, "ROOT", tmp_path.resolve())
    folder = tmp_path / "build/lab/fixture"
    (folder / "saves").mkdir(parents=True)
    (folder / "build-only.txt").write_text("1")
    (folder / "test.txt").write_bytes((project / "test.txt").read_bytes())
    return project, folder


def test_pack_is_regenerated_in_an_empty_save_with_only_inspection_coordinates(split):
    project, folder = split
    record = delivery.audit(project)
    assembly.stage(project, "fixture")
    world = folder / "saves/chip"
    assert nbt.load(world / "level.dat")["Data"]["DataPacks"]["Enabled"] == [
        "vanilla",
        "file/minechip.zip",
    ]
    original = project / "exports" / record["files"]["datapack"]["name"]
    assert (world / "datapacks/minechip.zip").read_bytes() == original.read_bytes()
    assert (
        not (folder / "inspect.mcfunction").exists() and not (folder / "place.mcfunction").exists()
    )
    top, *points = (folder / "assembly.txt").read_text().splitlines()
    assert top == record["top"].lower()
    cells = json.loads((project / "layout.json").read_bytes())["blocks"]
    assert [tuple(map(int, p.split())) for p in points] == [tuple(row[:3]) for row in cells]
    with pytest.raises(ValueError, match="fresh build"):
        assembly.stage(project, "fixture")


def test_rejects_untrusted_content_before_any_save_is_created(split):
    project, folder = split
    for invalid in ("../fixture", "old/fixture", "D:/saves/chip"):
        with pytest.raises(ValueError, match="take name"):
            assembly.stage(project, invalid)
    source = project / "exports" / "long_input-datapack.zip"
    source.write_bytes(source.read_bytes() + b"extra bytes")
    with pytest.raises(ValueError):
        assembly.stage(project, "fixture")
    assert not any((folder / "saves").iterdir())


def test_assembly_enforces_target_and_origin(split):
    project, folder = split
    delivery.export(project, at=(-71, 64, 1))
    with pytest.raises(ValueError, match="wrong placement"):
        assembly.stage(project, "fixture")
    delivery.export(project, target_version="1.21.4")
    with pytest.raises(ValueError, match="wrong target"):
        assembly.stage(project, "fixture")
    assert not any((folder / "saves").iterdir())


def test_changed_signoff_never_reaches_the_game(split):
    project, folder = split
    signoff = project / "signoff.json"
    payload = json.loads(signoff.read_bytes())
    payload["blocks"] += 1
    signoff.write_text(json.dumps(payload), encoding="utf8")
    with pytest.raises(ValueError, match="physical signoff"):
        assembly.stage(project, "fixture")
    assert not any((folder / "saves").iterdir())


def test_legacy_structure_verifier_uses_the_profile_directory(tmp_path):
    from rededa.export.profiles import target

    project = tmp_path / "chip"
    weave.build(
        EXAMPLES / "long_input.sv",
        out=project,
        physical=dict(input_span=69, io="pads", effort="fast"),
        trace=EXAMPLES / "long_input.csv",
    )
    dest = tmp_path / "old"
    record = delivery.export(project, dest=dest, target_version="1.20.4")
    archive = dest / record["files"]["parts"]["name"]
    with pytest.raises(ValueError, match="missing or repeated tile"):
        verify_java_structure._parts(archive, tmp_path)
    table, count = verify_java_structure._parts(archive, tmp_path, target("1.20.4"))
    assert count == 2
    assert len(table.read_text().splitlines()) == count
    assert all(nbt.load(tmp_path / f"part-{i}.nbt")["DataVersion"] == 3700 for i in range(count))


def test_assembly_controls_cannot_twitch_or_be_repaired_by_the_fixture():
    design = dict(clock="step", inputs={"step": [0, 65, 1]}, oscillator={"run": [0, 65, 2]})
    cmd = "execute positioned 0 64 0 run function minechip:example/assemble"

    def event(kind, detail=""):
        tick = "69" if kind in ("SETTLED", "COMPLETE") else "53"
        return dict(kind=kind, detail=detail, tick=tick, vector="-1")

    logs = [
        event("READY"),
        event("ASSEMBLE", cmd),
        event("clock", "0, 65, 1 Block{minecraft:lever}[face=wall,facing=west,powered=false]"),
        event("W0", "0, 65, 2 Block{minecraft:lever}[face=wall,facing=west,powered=false]"),
        event("WAIT", "ASSEMBLY"),
        event("SETTLED"),
        event("COMPLETE"),
    ]
    controls(design, logs, cmd)
    for extra in (event("INSTALL"), event("DRIVE"), logs[1], logs[2], logs[3]):
        with pytest.raises(ValueError):
            controls(design, [*logs[:3], extra, *logs[3:]], cmd)
    for idx in (2, 3):
        record = logs[idx]
        with pytest.raises(ValueError):
            controls(
                design,
                [
                    *logs[:idx],
                    event(record["kind"], record["detail"].replace("false", "true")),
                    *logs[idx + 1 :],
                ],
                cmd,
            )
