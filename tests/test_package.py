"""Installation, workspace and generated-data boundaries."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import nbtlib as nbt
import pytest

import minechip
from minechip import cli, paths, technology
from minechip.lab import new_world
from rededa import cellbook, masterbook, studio, toolchain, weave


def test_packaged_entry_points_and_read_only_assets(capsys):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"MineChip {minechip.__version__}"
    assert minechip.build is not None and minechip.MemorySpec("sram", 7, 3).depth == 7
    assert paths.PROCESS == weave.PDK
    assert paths.PROCESS.is_file()
    assert set(f.name for f in paths.NATIVE.glob("*.cpp")) == {"compact.cpp"}
    assert (paths.LAB / "java/eda/Harness.java").is_file()
    assert (paths.LAB / "flat.snbt").is_file()
    assert not list(paths.LAB.rglob("*.dat"))
    assert (paths.WEB / "MineChip.woff2").is_file()
    assert all((paths.examples(paths.ROOT) / (key + ".sv")).is_file() for key in studio.TEMPLATES)


def test_workspace_override_does_not_relocate_templates(monkeypatch, tmp_path):
    target = tmp_path / "isolated workspace"
    original = paths.examples(paths.ROOT)
    monkeypatch.setenv("MINECHIP_WORKSPACE", str(target))
    monkeypatch.setattr(paths, "ROOT", paths.workspace())
    assert paths.ROOT == target
    assert paths.examples(target) == original
    assert paths.web_assets(target) == paths.WEB
    assert not target.exists()


def test_installed_paths_have_no_checkout_dependency(tmp_path, monkeypatch):
    package = tmp_path / "site-packages/minechip"
    work = tmp_path / "design"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.delenv("MINECHIP_WORKSPACE", raising=False)
    monkeypatch.setattr(paths, "PACKAGE", package)
    monkeypatch.setattr(paths, "SOURCE", package.parent)
    monkeypatch.setattr(paths, "ROOT", paths.workspace())
    assert paths.ROOT == work
    assert paths.examples(work) == package / "templates"


@pytest.mark.parametrize(
    "low,expected,spawn_y",
    [(85, [1, 122], 59), (45, [1, 107], 44), (30, [1, 92], 29),
     (-63, [1], -63), (-64, [1], -63)],
)
def test_blank_lab_world_uses_local_rules_and_layout(tmp_path, low, expected, spawn_y):
    target = tmp_path / "lab" / "world"
    settings = {"spawn": [1, 59, 3], "top": "counter", "low": {"y": low}}
    (tmp_path / "layout.json").write_text(json.dumps(settings), encoding="utf8")
    new_world.create(target, tmp_path)
    data = target / "data/minecraft"
    world = nbt.load(target / "level.dat")["Data"]
    rules = nbt.load(data / "game_rules.dat")["data"]
    generation = nbt.load(data / "world_gen_settings.dat")["data"]
    layers = generation["dimensions"]["minecraft:overworld"]["generator"]["settings"]["layers"]
    assert list(map(int, world["spawn"]["pos"])) == [1, spawn_y, 3]
    assert world["Version"]["Name"] == "26.4"
    assert "singleplayer_uuid" not in world and "Player" not in world
    assert [int(block["height"]) for block in layers] == expected
    assert rules["minecraft:command_blocks_work"] == 0
    assert not any(target.rglob("*.mca"))
    with pytest.raises(FileExistsError):
        new_world.create(target, tmp_path)


@pytest.mark.parametrize("bad", [{"low": [0, 320, 0]}, {"pitch": -91}, {"yaw": float("inf")}])
def test_invalid_lab_spawn_never_creates_a_partial_world(tmp_path, bad):
    target = tmp_path / "world"
    settings = {"top": "counter", "spawn": [0, 59, 0], **bad}
    (tmp_path / "layout.json").write_text(json.dumps(settings), encoding="utf8")
    with pytest.raises(ValueError):
        new_world.create(target, tmp_path)
    assert not target.exists()


def test_pdk_stages_verifies_then_installs_once(tmp_path):
    path = tmp_path / "output/memory-pdk"
    builds = []

    def generate(dest):
        builds.append(dest)
        dest.mkdir()
        (dest / "library.json").write_text("verified", encoding="utf8")

    def verify(folder):
        return (folder / "library.json").read_text(encoding="utf8")

    with pytest.raises(ValueError, match="Missing library"):
        technology._ensure(path, generate, verify, check=True)
    assert not path.parent.exists()
    for check in [False, False, True]:
        assert technology._ensure(path, generate, verify, check=check) == "verified"
    assert len(builds) == 1 and builds[0] != path and not builds[0].exists()


def test_failed_pdk_check_leaves_destination_untouched(tmp_path):
    path = tmp_path / "cells"

    def failed(_folder):
        raise ValueError("mismatched proof")

    with pytest.raises(ValueError, match="mismatched proof"):
        technology._ensure(path, Path.mkdir, failed, check=False)
    assert not list(tmp_path.iterdir())


def test_valid_partial_catalogues_do_not_pass_as_the_default_pdk(monkeypatch, tmp_path):
    monkeypatch.setattr(masterbook, "records", lambda p: {})
    with pytest.raises(ValueError, match="Memory selection"):
        technology._verify_memory(tmp_path)
    monkeypatch.setattr(
        cellbook,
        "verify",
        lambda p: {"process": weave.load_process(weave.PDK), "cells": [{"name": "BUF"}]},
    )
    with pytest.raises(ValueError, match="Cell selection"):
        technology._verify_cells(tmp_path)


def test_native_cache_only_publishes_successful_builds(monkeypatch, tmp_path):
    # Exercise the source compiler even when other tests use the Windows bundle.
    monkeypatch.delenv("MINECHIP_PORTABLE_ROUTERS", raising=False)
    native = tmp_path / "sources"
    native.mkdir()
    source = native / "compact.cpp"
    shutil.copyfile(paths.NATIVE / source.name, source)
    monkeypatch.setattr(toolchain, "NATIVE", native)
    monkeypatch.setattr(toolchain, "compiler_command", lambda: ["g++"])
    runs = []

    def compile_source(cmd, **kwargs):
        runs.append(cmd)
        folder = Path(kwargs["cwd"])
        assert (folder / cmd[-1]).read_bytes() == source.read_bytes()
        (folder / cmd[cmd.index("-o") + 1]).write_bytes(b"fixture")
        return subprocess.CompletedProcess(cmd, 1 if len(runs) == 1 else 0, stderr=b"test")

    monkeypatch.setattr(toolchain.subprocess, "run", compile_source)
    target = tmp_path / "native cache"
    with pytest.raises(OSError, match="test"):
        toolchain.compile_helper("compact", target)
    assert not list(target.iterdir())
    first = toolchain.compile_helper("compact", target)
    assert Path(first[0]).parent == target
    assert toolchain.compile_helper("compact", target) == first
    assert len(runs) == 2
    source.write_bytes(source.read_bytes() + b"\n")
    assert toolchain.compile_helper("compact", target) != first
    with pytest.raises(ValueError, match="Unknown"):
        toolchain.compile_helper("../private", target)
