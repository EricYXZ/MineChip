"""Offline checks for the public 40-edge monitor and text-only burn replay."""

from pathlib import Path
from zipfile import ZipFile

import pytest

from minechip import flash
from tools.hybrid4 import chip_blind as blind, lab_io as io


def test_constant_size_sweep_has_a_full_branch_free_period_and_nontrivial_data(tmp_path):
    target = tmp_path / "traverse.hex"
    assert blind.fixture(target) == flash.digest(target)
    lines = target.read_text(encoding="ascii").splitlines()
    words = [int(s, 16) for s in lines]
    assert len(words) == 16 and all(len(s) == 5 for s in lines)
    assert all(w < 1 << 17 and not w & (1 << 11) for w in words)
    for shift in (0, 4, 12):
        assert {w >> shift & 15 for w in words} == set(range(16))
    assert {w >> 8 & 15 for w in words} == set(range(8))
    assert [w >> 16 for w in words] == [1, 0] * 8
    with pytest.raises(FileExistsError):
        blind.fixture(target)
    with pytest.raises(ValueError):
        blind.fixture(tmp_path / "sweep.S")


def _monitor(tmp_path):
    source = tmp_path / "input"
    trial = tmp_path / "receipt"
    game = {"lab": "flash_123456789a"}
    well = dict(format="minechip/flash-run-1", check=True, edges=blind.EDGES, states=[[1, 2, 3]])
    for sub in ("logs", "classes", "mods"):
        (source / sub).mkdir(parents=True)
    flash.write(source / "well.json", well)
    mod = source / "classes/fabric.mod.json"
    flash.write(mod, {"entrypoints": {"client": ["eda.FlashMonitor"]}})
    with ZipFile(source / "mods/probe.jar", "x") as archive:
        archive.write(mod, "fabric.mod.json")
        archive.writestr("eda/FlashMonitor.class", b"test placeholder")
    (source / "pid.txt").write_text("17")
    (source / "place.mcfunction").write_bytes(b"\r\n")
    (source / "logs/latest.log").write_text(
        "[thread]: Loading Minecraft 26.4 with Fabric Loader test\n"
        "[thread]: Stopping server\n"
        "[thread]: Saving chunks for level one/minecraft:overworld\n",
        encoding="utf8",
    )
    trial.mkdir()
    for name in blind.RAW:
        (source / name).write_text(name)
        (trial / name).write_text(name)
    return source, trial, well, game


@pytest.mark.parametrize(
    "issue", ["answers", "installer", "extra-class", "retouched-trace", "harness", "extra-launch"]
)
def test_a_resealed_observer_is_still_bound_to_only_the_public_monitor(tmp_path, issue):
    source, trial, well, game = _monitor(tmp_path)
    if issue == "answers":
        flash.write(source / "well.json", dict(well, expected=[1]))
    elif issue == "installer":
        (source / "place.mcfunction").write_text("setblock 1 2 3 stone")
    elif issue == "extra-class":
        with ZipFile(source / "mods/probe.jar", "a") as jar:
            jar.writestr("eda/Harness.class", b"test placeholder")
    elif issue == "retouched-trace":
        (trial / "raw-trace.csv").write_text("different")
    elif issue == "harness":
        (source / "test.txt").write_text("test 0 1")
    elif issue == "extra-launch":
        (trial / "raw" / "flash_9999999999").mkdir(parents=True)
    capture = blind._inventory(source, trial / "raw" / game["lab"])
    io.freeze(trial / "launches.json", {game["lab"]: capture}, False)
    with pytest.raises(ValueError):
        blind._blind(trial, well, game)


def test_inert_monitor_fixture_and_no_live_world_in_receipt(tmp_path):
    source, trial, well, game = _monitor(tmp_path)
    captured = blind._inventory(source, trial / "raw" / game["lab"])
    io.freeze(trial / "launches.json", {game["lab"]: captured}, False)
    assert blind._blind(trial, well, game)["pid"] == 17
    assert not any(Path(k).suffix in (".jar", ".bin", ".zip", ".class") for k in captured["files"])
