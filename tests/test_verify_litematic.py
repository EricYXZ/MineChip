"""Offline contract tests for the Litematica checker. Never launch a JVM."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from tools import verify_litematic as check


def sha(data):
    return hashlib.sha256(data).hexdigest()


@pytest.fixture(autouse=True)
def no_process(monkeypatch):
    monkeypatch.setattr(check.subprocess, "run", lambda *a, **k: pytest.fail("process started"))


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    """A synthetic prepared installation with non-executable JDK placeholders."""
    root = tmp_path / "空格 path"
    runtime = root / "build/runtime"
    runtime.mkdir(parents=True)
    monkeypatch.setattr(check, "ROOT", root)
    cfg = dict(format="rededa/runtime-1", status="READY", version="26.4", java_version="25")
    cfg["java_home"] = str(root / "jdk")
    (root / "jdk/bin").mkdir(parents=True)
    for key in ("java", "javac"):
        path = root / "jdk/bin" / (key + (".exe" if os.name == "nt" else ""))
        path.write_bytes(b"placeholder")
        cfg[key] = str(path)
    client = runtime / "client.jar"
    client.write_bytes(b"client")
    cfg["client_jar"] = str(client)
    cp = runtime / "test.cp"
    cp.write_text(str(client), encoding="utf8")
    for stem in ("client", "full"):
        cfg[stem + "_cp"] = str(cp)
        cfg[stem + "_cp_sha256"] = check._sha(cp)
        cfg[stem + "_entries"] = 1
    (runtime / "runtime.json").write_text(json.dumps(cfg), encoding="utf8")
    mods = {}
    for name, (release, version, _, _) in check.RELEASES.items():
        jar = root / (name + ".jar")
        with ZipFile(jar, "w") as z:
            z.writestr("fabric.mod.json", json.dumps(dict(id=name, version=version)))
        mods[name] = jar
        monkeypatch.setitem(
            check.RELEASES,
            name,
            (release, version, jar.stat().st_size, hashlib.sha512(jar.read_bytes()).hexdigest()),
        )
    return SimpleNamespace(mods=mods, cfg=cfg, cp=cp)


def export(tmp_path, *, large=False, offsets="0,0,0,48,1,1", corrupt=False):
    source = tmp_path / "board/exports"
    source.mkdir(parents=True)
    files = {}

    def register(key, name, **extra):
        data = (source / name).read_bytes()
        files[key] = dict(name=name, bytes=len(data), sha256=sha(data), **extra)

    for key in ("litematic", "nbt"):
        name = "chip." + key
        (source / name).write_bytes(b"reference bytes")
        register(key, name)
    if large:
        data = b"tile"
        digest = sha(data) if not corrupt else "0" * 64
        name = "chip-structures.zip"
        with ZipFile(source / name, "w") as archive:
            archive.writestr("generated/minechip/structure/chip/p0000.nbt", data)
            archive.writestr("README.txt", "fixture")
            archive.writestr(
                "placements.csv",
                "name,dx,dy,dz,size_x,size_y,size_z,blocks,sha256\n"
                f"minechip:chip/p0000,{offsets},1,{digest}\n",
            )
        register("parts", name, count=1, max_axis=48)
    meta = dict(
        format="minechip/implementation-1",
        status="PASS",
        data_version=5136,
        top="chip",
        state="construction",
        size=[49 if large else 2, 1, 1],
        blocks=1,
        block_entities=0,
        origin="minimum-xyz",
        source_layout_sha256="a" * 64,
        ports={},
        files=files,
    )
    (source / "implementation.json").write_text(json.dumps(meta))
    return source


def test_published_release_pins():
    assert {k: v[:3] for k, v in check.RELEASES.items()} == {
        "litematica": ("grGye6UL", "0.30.3", 2085418),
        "malilib": ("2j9AnLrn", "0.31.2", 2183651),
    }
    assert all(len(bytes.fromhex(item[3])) == 64 for item in check.RELEASES.values())


def test_preflight_never_reports_an_official_read(prepared, tmp_path):
    source = export(tmp_path)
    before = {f: f.read_bytes() for f in source.iterdir()}
    result = check.verify(
        [source.parent, source / "chip.litematic"], **prepared.mods, preflight=True
    )
    assert result["status"] == "PREFLIGHT" and len(result["results"]) == 2
    for board in result["results"]:
        assert board["status"] == "PREFLIGHT" and board["reference_tiles"] == 1
        assert "program_sha256" not in board and "blocks" not in board
    assert before == {f: f.read_bytes() for f in source.iterdir()}


@pytest.mark.parametrize("bad", ["litematica", "malilib", "cp", "litematic", "nbt", "parts"])
def test_reject_changes_before_launch(bad, prepared, tmp_path):
    source = export(tmp_path, large=True)
    files = json.loads((source / "implementation.json").read_bytes())["files"]
    paths = {key: source / value["name"] for key, value in files.items()}
    path = {**prepared.mods, **paths, "cp": prepared.cp}[bad]
    data = bytearray(path.read_bytes())
    data[-1] ^= 1
    path.write_bytes(data)
    with pytest.raises(ValueError, match="SHA-512|classpath|SHA-256"):
        check.verify([source], **prepared.mods)


@pytest.mark.parametrize("fault", ["digest", "offset", "filename", "count"])
def test_tiles_restricted_to_manifest_and_board(fault, tmp_path):
    source = export(
        tmp_path,
        large=True,
        corrupt=fault == "digest",
        offsets="32,0,0,48,1,1" if fault == "offset" else "0,0,0,48,1,1",
    )
    file = source / "implementation.json"
    meta = json.loads(file.read_bytes())
    if fault == "filename":
        meta["files"]["litematic"]["name"] = "../chip.litematic"
    elif fault == "count":
        meta["blocks"] = 2
    file.write_text(json.dumps(meta))
    with pytest.raises(ValueError, match="tile|placement|export name"):
        check._prepare(source, tmp_path, 0)


@pytest.mark.parametrize("analog", [False, True])
def test_rom_sites_never_include_expected_values(analog, tmp_path):
    program = "b" * 64
    if analog:
        rom = dict(cells=[[[i, 0, j] for j in range(11)] for i in range(64)])
        ports = {"composter_rom": rom}
    else:
        rom = dict(word_0_x=63, word_step_x=-1, mask_y=0, bit_z=list(range(32)))
        ports = {"program_rom": rom}
    rom["program_sha256"] = program
    meta = dict(ports=ports, size=[64, 1, 32])
    assert check._sites(meta, tmp_path) == program
    lines = (tmp_path / "sites.csv").read_text().splitlines()
    assert lines[0] == ("composter" if analog else "torch")
    assert len(lines) == 1 + 64 * (11 if analog else 32)
    assert len(set(lines[1:])) == len(lines) - 1 and program not in "".join(lines)
    if analog:
        rom["cells"][0][0] = [64, 0, 0]
    else:
        rom["word_step_x"] = 0
    with pytest.raises(ValueError, match="ROM coordinate"):
        check._sites(meta, tmp_path)


def test_receipt_requires_voxels_and_exact_rom_digest(tmp_path):
    target = check._prepare(export(tmp_path, large=True), tmp_path, 0)
    target.program = "a" * 64
    record = "MINECHIP_LITEMATICA board-0 [49,1,1,49,1,0,3,1,0,0,0]"
    decoded = "MINECHIP_PROGRAM board-0 " + target.program
    result = check._result(target, [record, decoded])
    assert result["air"] == 48 and result["program_words"] == 64
    for lines in (
        [record],
        [record, decoded, decoded],
        [record, record, decoded],
        [record.replace(",49,", ",48,"), decoded],
        [record, decoded[:-1] + "b"],
    ):
        with pytest.raises(ValueError):
            check._result(target, lines)
    (target.folder / "chip.litematic").write_bytes(b"changed")
    with pytest.raises(ValueError, match="input changed"):
        target.unchanged()


def test_isolated_java_arguments_with_no_real_process(prepared, tmp_path, monkeypatch):
    observed = []

    def capture(args, work):
        observed.append((args, work))
        return ["MINECHIP_BOOTSTRAP 5136", "MINECHIP_LITEMATICA board-0 [2,1,1,2,1,0,3,1,0,0,0]"]

    monkeypatch.setattr(check, "_run", capture)
    result = check.verify([export(tmp_path)], **prepared.mods)
    assert result["results"][0]["blocks"] == 1
    (compile_args, work), (args, cwd) = observed
    assert cwd == work and not work.exists()
    assert "-proc:none" in compile_args and "-J-Xmx96m" in compile_args
    assert "-Djava.awt.headless=true" in args and "-XX:ActiveProcessorCount=1" in args
    assert "-Xmx640m" in args and f"-Duser.home={work}" in args
    start = args.index("VerifyLitematica")
    assert args[start + 1] == prepared.cfg["client_jar"]
    assert all(Path(p).parent == work for p in args[start + 2 :])
    assert not any(str(p) in args for p in prepared.mods.values())


def test_cli_never_replaces_a_report(prepared, tmp_path):
    out = tmp_path / "check.json"
    out.write_text("keep")
    with pytest.raises(SystemExit) as exitcode:
        check.main(
            [
                str(export(tmp_path)),
                "--litematica",
                str(prepared.mods["litematica"]),
                "--malilib",
                str(prepared.mods["malilib"]),
                "--out",
                str(out),
            ]
        )
    assert exitcode.value.code == 1 and out.read_text() == "keep"
