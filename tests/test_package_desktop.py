"""The desktop publisher can be exercised with tiny data-only fixtures, on any OS."""

from __future__ import annotations

import json
from zipfile import ZipFile

import pytest

from tools import package_desktop as desktop


def put(root, name, data=b"fixture"):
    file = root / name
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_bytes(data if isinstance(data, bytes) else desktop._payload(data))
    return file


def identity(file):
    return json.loads(file.read_bytes())


def fake_exe():
    return b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86"


def host(app, nuget):
    put(app, "MineChip.exe", fake_exe())
    put(
        app,
        "MineChip.runtimeconfig.json",
        {
            "runtimeOptions": {
                "tfm": "net8.0",
                "includedFrameworks": [{"name": f, "version": "8.0.15"} for f in desktop.DOTNET],
            }
        },
    )
    target = ".NETCoreApp,Version=v8.0/win-x64"
    records = {"MineChip/2.1.0": {"runtime": {"MineChip.dll": {}}}}
    put(app, "MineChip.dll")
    for framework in desktop.DOTNET:
        names = (
            ["PresentationFramework.dll"]
            if framework.endswith("WindowsDesktop.App")
            else ["coreclr.dll", "hostfxr.dll", "hostpolicy.dll"]
        )
        runtime = framework.lower() + ".runtime.win-x64"
        records[f"runtimepack.{framework}.Runtime.win-x64/8.0.15"] = {
            "native": dict.fromkeys(names, {})
        }
        for name in names:
            put(app, name, fake_exe())
        for n in ("LICENSE", "LICENSE.TXT", "THIRD-PARTY-NOTICES.TXT"):
            put(nuget / runtime / "8.0.15", n)
    put(
        app, "MineChip.deps.json", {"runtimeTarget": {"name": target}, "targets": {target: records}}
    )
    put(app, "zh-Hans/PresentationFramework.resources.dll")
    for name in (
        "MineChip.pdb",
        "extra.dll",
        "setup.exe",
        "index.html",
        "history.zip",
        "secret.json",
    ):
        put(app, name)


@pytest.fixture
def components(tmp_path, monkeypatch):
    root = tmp_path / "source"
    monkeypatch.setattr(desktop, "ROOT", root)
    put(root, "THIRD_PARTY_NOTICES.md")
    put(root, "desktop/NOTICE.txt")
    put(root, "desktop/README.md")
    app, python, routers, nuget = [tmp_path / n for n in ("host", "python", "routers", "nuget")]
    host(app, nuget)
    for f in ("python.exe", "python314.zip", "licenses/data.txt", "runtime.json"):
        put(python, f)

    def verify(p):
        return {
            "python": "3.14.11",
            "files": {
                f: desktop._sha(python / f)
                for f in ("python.exe", "python314.zip", "licenses/data.txt")
            },
        }

    monkeypatch.setattr(desktop.desktop_runtime, "verify", verify)
    for key in desktop.ROUTERS:
        put(root, f"src/rededa/native/{key}.cpp")
        put(routers, key + ".exe", fake_exe())
    put(routers, "do-not-ship.deb")
    monkeypatch.setattr(
        desktop,
        "CROSS_NOTICES",
        {n: desktop._sha(put(routers, "licenses/" + n)) for n in desktop.CROSS_NOTICES},
    )
    monkeypatch.setattr(desktop, "EXAMPLE_CODE", {"vexrom/source.py"})
    for member in (
        "src/minechip/__init__.py",
        "src/minechip/web/studio.html",
        "src/minechip/lab/java/eda/Harness.java",
        "src/rededa/toolchain.py",
        "src/minechip/pdk/weave26.json",
        "examples/vexrom/source.py",
        "examples/vexrom/VexRiscv_flash.v",
        "examples/vexrom/kit.html",
        "examples/vexrom/experiment.zip",
        "examples/vexrom/__pycache__/bad.pyc",
    ):
        put(root, member)
    return dict(
        app=app, python=python, routers=routers, nuget=nuget, board=None, out=tmp_path / "MineChip"
    )


def test_development_release_is_closed_over_its_inputs(components):
    out = components["out"]
    result = desktop.package(**components)
    assert result == desktop.verify(out)
    assert result["board"] is None and not (out / "samples").exists()
    record = identity(out / desktop.INDEX)
    names = set(record["files"])
    assert {
        "MineChip.exe",
        "zh-Hans/PresentationFramework.resources.dll",
        "runtime/python/python314.zip",
        "runtime/Code/src/minechip/lab/java/eda/Harness.java",
        "runtime/Code/src/minechip/pdk/weave26.json",
        "runtime/Code/examples/vexrom/VexRiscv_flash.v",
        "runtime/Code/examples/vexrom/source.py",
        "runtime/routers/compact.exe",
    } <= names
    assert not {"setup.exe", "MineChip.pdb", "extra.dll", "secret.json"} & names
    assert not any(n.endswith((".html", ".pyc", ".deb")) for n in names)
    routers = identity(out / "runtime/routers/routers.json")
    assert routers["format"] == "minechip/native-win-x64-1"
    assert routers["compact"] == {
        "source": record["files"]["runtime/Code/src/rededa/native/compact.cpp"],
        "binary": record["files"]["runtime/routers/compact.exe"],
    }
    assert desktop.main(["--verify", "--out", str(out)]) is None
    with pytest.raises(ValueError, match="new directory"):
        desktop.package(**components)
    with ZipFile(desktop.archive_name(out), "a") as archive:
        archive.writestr("MineChip/unlisted.exe", b"unexpected")
    with pytest.raises(ValueError, match="ZIP members"):
        desktop.verify(out)
    (out / "MineChip.dll").write_bytes(b"changed")
    with pytest.raises(ValueError, match="directory checksum"):
        desktop.verify(out)


def test_production_mode_is_explicit_and_never_replaces_a_file(components):
    out = components["out"]
    with pytest.raises(SystemExit):
        desktop.main(
            ["--app", "app", "--python", "python", "--routers", "routers", "--out", str(out)]
        )
    archive = desktop.archive_name(out)
    archive.write_bytes(b"existing")
    with pytest.raises(ValueError, match="new directory"):
        desktop.package(**components)
    assert archive.read_bytes() == b"existing" and not out.exists()


def test_unqualified_or_private_payload_is_not_published(components):
    out = components["out"]
    board = out.parent / "board"
    put(board, "closure.json", {"status": "LAYOUT_PROVED", "top": "vex_flash8"})
    with pytest.raises(ValueError, match="CLOSED"):
        desktop.package(**{**components, "board": board})
    put(desktop.ROOT, "desktop/NOTICE.txt", b"example" + b" C:" + b"/Users/private/workspace")
    with pytest.raises(ValueError, match="local path"):
        desktop.package(**components)
    assert not out.exists() and not desktop.archive_name(out).exists()


def test_invalid_router_and_missing_notice_fail_before_publication(components):
    helper = components["routers"] / "compact.exe"
    helper.write_bytes(b"wrong architecture")
    with pytest.raises(ValueError, match="Windows executable"):
        desktop.package(**components)
    helper.write_bytes(fake_exe())
    (components["routers"] / "licenses/GPL-3.txt").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="unexpected checksum"):
        desktop.package(**components)
    assert not components["out"].exists()


def test_host_must_be_self_contained(components):
    file = components["app"] / "MineChip.runtimeconfig.json"
    file.write_bytes(b'{"runtimeOptions":{"tfm":"net8.0"}}')
    with pytest.raises(ValueError, match="self-contained"):
        desktop.package(**components)


@pytest.mark.parametrize("top", ["vex_flash8", "vex_snake"])
def test_sample_board_retains_signed_bytes_and_rejects_wrong_program(components, top):
    board = components["out"].parent / "board"
    for name in (
        "snake.S",
        "cached.S",
        "short.S",
        "evidence/firmware.json",
        "cpu.py",
        "VexRiscv_snake.v",
        "profile.sv",
        "board.sv",
        "evidence/snake-machine.json",
    ):
        put(desktop.ROOT / "examples/snake", name)
    for name in desktop.BOARD_EXTRAS:
        put(board, name)
    world = board / (top + ".zip")
    put(board, desktop.CONTROL_TRACE[top])
    for suffix in (".litematic", ".nbt", "-structures.zip"):
        put(board / "exports", top + suffix)
    with ZipFile(world, "w") as z:
        z.writestr(f"MineChip-{top}/level.dat", b"test")
        z.writestr(f"MineChip-{top}/dimensions/minecraft/overworld/region/r.0.0.mca", b"region")
    bindings = {
        name: desktop._sha(put(board, name))
        for name in (
            "input.sv",
            "layout.json",
            "physical.json",
            "program-rom.json",
            "firmware/program.hex",
            "trace.csv",
            "route.json",
            "socket-formal/equivalence.json",
        )
    }
    shared = dict(
        top=top,
        lamp_panel={"status": "PASS", "size": [16, 16] if top == "vex_snake" else [8, 16]},
        formal={"status": "PROVED"},
        program_rom={"socket": {"status": "PROVED", "free_instruction_bits": 32}},
    )
    if top == "vex_snake":
        code = desktop.ROOT / "examples/snake"
        sources = {
            k: desktop._sha(code / k) for k in ("profile.sv", "VexRiscv_snake.v", "board.sv")
        }
        shared["phase"] = {"sources": [dict(name=k, sha256=v) for k, v in sources.items()]}
        put(
            code,
            "evidence/snake-machine.json",
            dict(
                format="minechip/snake-rtl-1",
                top=top,
                width=16,
                height=16,
                taps={"led": list(range(256))},
                program_sha256=bindings["firmware/program.hex"],
                sources=sources,
            ),
        )
    signed = put(board, "signoff.json", dict(**shared, bindings=bindings))
    put(
        board,
        "closure.json",
        dict(
            **shared,
            status="CLOSED",
            game="PASS",
            signoff_sha256=desktop._sha(signed),
            archive_sha256=desktop._sha(world),
        ),
    )
    put(board, "report.json", dict(top=top, game={"status": "PASS", "save": None}))
    files = {
        key: dict(
            name=top + suffix,
            sha256=desktop._sha(board / "exports" / (top + suffix)),
        )
        for key, suffix in (
            ("litematic", ".litematic"),
            ("nbt", ".nbt"),
            ("parts", "-structures.zip"),
        )
    }
    put(
        board,
        "exports/implementation.json",
        dict(
            top=top,
            status="PASS",
            files=files,
            source_layout_sha256=bindings["layout.json"],
            ports={"program_rom": {"program_sha256": bindings["firmware/program.hex"]}},
        ),
    )
    for extra in ("index.html", "debug.log", "saves/private/level.dat", "copy.zip"):
        put(board, extra)
    release = desktop.package(**{**components, "board": board})
    assert release["board"]["archive_sha256"] == desktop._sha(world)
    samples = components["out"] / "samples"
    target = samples / desktop.SAMPLES[top]
    assert list(samples.iterdir()) == [target]
    assert release["board"]["top"] == top
    assert (target / desktop.CONTROL_TRACE[top]).is_file()
    snake = components["out"] / "runtime/Code/examples/snake"
    for path in (
        "snake.S",
        "cached.S",
        "short.S",
        "evidence/snake-machine.json",
        "evidence/firmware.json",
    ):
        assert (snake / path).is_file()
    assert not (target / "index.html").exists() and not (target / "saves").exists()
    assert (target / "signoff.json").read_bytes() == signed.read_bytes()
    assert (target / (top + ".zip")).read_bytes() == world.read_bytes()
    if top == "vex_snake":
        root = components["out"] / "runtime/Code"
        put(root, "examples/snake/board.sv", b"unrelated RTL")
        with pytest.raises(ValueError, match="differs"):
            desktop._check_snake(target, root)
    (board / "firmware/program.hex").write_bytes(b"new firmware")
    with pytest.raises(ValueError, match="invalid board binding"):
        desktop._board(board)


@pytest.mark.parametrize("name", ["../file", "/outside", "a//b", "a/./b", r"a\b", "bad:stream"])
def test_untrusted_paths_are_never_followed(tmp_path, name):
    with pytest.raises(ValueError):
        desktop._file(tmp_path, name)
