"""Native entry points and portable input/firmware previews."""

import json
from pathlib import Path
import pytest

from minechip import cli, desktop
from rededa import litematic, structure_nbt

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("name", ["desktop", "studio"])
def test_studio_opens_native_executable_only(monkeypatch, name, tmp_path):
    calls = []
    monkeypatch.setattr(desktop, "launch", lambda args: calls.append(args) or 0)
    p = str(tmp_path / "方屏 16x16.nbt")
    assert cli.main([name, p]) == 0 and calls == [[p]]


def test_stale_portable_does_not_mask_a_new_desktop_build(tmp_path, monkeypatch):
    import os

    monkeypatch.setattr(desktop, "ROOT", tmp_path)
    monkeypatch.setattr(desktop, "checkout", lambda: tmp_path)
    monkeypatch.setattr(desktop.sys, "executable", str(tmp_path / "dev/python.exe"))
    old = tmp_path / "dist/MineChip/MineChip.exe"
    current = tmp_path / "desktop/MineChip.Desktop/bin/Release/net8.0-windows/MineChip.exe"
    for i, file in enumerate((old, current)):
        file.parent.mkdir(parents=True)
        file.touch()
        file.with_suffix(".dll").touch()
        os.utime(file.with_suffix(".dll"), (100 + i, 100 + i))
    assert desktop.locate() == current
    old.with_name("MineChip.package.json").touch()
    assert desktop.locate() == old
    monkeypatch.setattr(desktop.sys, "executable", str(old.parent / "runtime/python/python.exe"))
    current.with_suffix(".dll").touch()
    assert desktop.locate() == old


def test_assembly_defaults_to_unrestricted_mask_with_explicit_profile_options(monkeypatch, capsys):
    from examples.snake import cpu

    image = cpu.image()
    assert desktop.main(["assemble", str(cpu.PROGRAM)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert bytes.fromhex(result["binary"]) == image.binary()
    assert result["words"] == image.hex().splitlines()
    assert result["listing"] == image.listing()
    assert result["occupied"] == sum(w.bit_count() for w in image.words)
    with pytest.raises(ValueError, match="unsupported Vex flash"):
        desktop.assemble(cpu.PROGRAM, profile="rv32-store")
    assert desktop.assemble(ROOT / "examples/vexrom/well.S", "rv32-store")["supplied"] == 64


@pytest.mark.parametrize("ext,writer", [(".litematic", litematic), (".nbt", structure_nbt)])
def test_unsigned_external_asset_is_relocated_and_never_overwritten(ext, writer, tmp_path):
    file = tmp_path / ("12 方屏" + ext)
    out = tmp_path / "view"
    low = (-7, 20, -50)
    writer.write(
        file,
        name="snake",
        low=low,
        high=(-2, 22, -45),
        blocks={(-6, 20, -50): "stone", (-4, 21, -48): "redstone_lamp[lit=true]"},
    )
    original = file.read_bytes()
    meta = desktop.preview(file, out)
    assert meta == json.loads((out / "import.json").read_bytes())
    assert meta["format"] == "minechip/import-1" and meta["top"].startswith("view_12")
    assert meta["size"] == [3, 2, 3] and meta["low"] == [1, 0, 0]
    assert meta["source"] == file.name and meta["blocks"] == 2
    layout = json.loads((out / "layout.json").read_bytes())
    assert sorted(layout["blocks"]) == [[1, 0, 0, "stone"], [3, 1, 2, "redstone_lamp[lit=true]"]]
    assert not any((out / name).exists() for name in ("signoff.json", "closure.json", "index.html"))
    with pytest.raises(ValueError, match="新的导入目录"):
        desktop.preview(file, out)
    assert file.read_bytes() == original


def test_preview_rejects_empty_or_unrelated_file(monkeypatch, tmp_path):
    path = tmp_path / "empty.nbt"
    path.write_bytes(b"none")
    out = tmp_path / "view"
    monkeypatch.setattr(structure_nbt, "read", lambda _: dict(blocks={(3, 4, 8): "air"}))
    with pytest.raises(ValueError, match="没有可显示"):
        desktop.preview(path, out)
    with pytest.raises(ValueError, match="仅支持"):
        desktop.preview(path.with_suffix(".zip"), out)
    assert not out.exists()


def test_hardware_editor_uses_exactly_three_named_sources(tmp_path):
    from examples.snake import build

    names = ["VexRiscv_snake.v", "profile.sv", "board.sv"]
    for name in names[:2]:
        (tmp_path / name).write_text("module x; endmodule")
    with pytest.raises(ValueError, match="ordinary files"):
        build.sources(tmp_path)
    (tmp_path / names[-1]).write_text("module board; endmodule")
    assert build.sources(tmp_path) == [tmp_path / n for n in names]
