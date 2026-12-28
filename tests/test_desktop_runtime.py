"""Offline desktop runtime tests. The opt-in smoke test uses an explicitly built package."""

from __future__ import annotations

from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile, ZipInfo

import pytest

from tools import desktop_runtime as runtime


def test_exact_production_wheels_and_pinned_sources():
    assets = list(runtime.sources(runtime.ROOT / "uv.lock"))
    assert len({item.name for item in assets}) == len(assets)
    assert all(len(item.sha256) == 64 and item.url.startswith("https://") for item in assets)
    wheels = [item.name for item in assets if item.name.endswith(".whl")]
    assert {name.partition("-")[0] for name in wheels} == {"numpy", "nbtlib", "lz4", "xxhash"}
    assert all(name.endswith(("cp314-cp314-win_amd64.whl", "py3-none-any.whl")) for name in wheels)
    assert b"import site" not in runtime.SEARCH_PATH
    assert runtime.SEARCH_PATH.splitlines()[-2:] == [b"../Code/src", b"../Code"]


def test_cache_offline_and_bad_download_do_not_publish(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    output = tmp_path / "portable"
    monkeypatch.setattr(runtime, "urlopen", lambda *a, **kw: pytest.fail("network in offline mode"))
    with pytest.raises(ValueError, match="offline cache"):
        runtime.build(output, cache=cache, offline=True)
    assert not output.exists()

    class BadResponse(io.BytesIO):
        def geturl(self):
            return runtime.BASE + runtime.EMBED

    monkeypatch.setattr(runtime, "urlopen", lambda *a, **kw: BadResponse(b"incomplete"))
    with pytest.raises(ValueError, match="download checksum"):
        runtime.build(output, cache=cache)
    assert not output.exists() and not any(cache.iterdir())
    (cache / runtime.EMBED).write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="cache checksum"):
        runtime.build(output, cache=cache, offline=True)
    assert not output.exists()


@pytest.mark.parametrize(
    "name", ["../bad.pyd", "/outside", "C:/foo", r"path\sub", "NUL.txt", "path/x."]
)
def test_unsafe_zip_names_are_rejected(tmp_path, name):
    archive = tmp_path / "bad.whl"
    with ZipFile(archive, "w") as writer:
        writer.writestr(name, b"test")
    if name == r"path\sub":
        # ZipFile normalizes separators during creation on Windows.
        archive.write_bytes(archive.read_bytes().replace(b"path/sub", rb"path\sub"))
    with pytest.raises(ValueError, match="unsafe package member"):
        runtime._extract(archive, tmp_path / "staging", wheel=True)
    assert not (tmp_path / "staging").exists()


def test_zip_links_and_case_aliases_are_rejected(tmp_path):
    archive = tmp_path / "input.whl"
    linked = ZipInfo("numpy/linked.dll")
    linked.external_attr = 0o120777 << 16
    for names in ([linked], ["numpy/one.dll", "NUMPY/One.DLL"]):
        with ZipFile(archive, "w") as writer:
            for name in names:
                writer.writestr(name, b"example")
        with pytest.raises(ValueError, match="unsafe package member"):
            runtime._extract(archive, tmp_path / "target", wheel=True)


def test_offline_build_identity_and_tampering(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    out = tmp_path / "runtime" / "python"
    with ZipFile(cache / runtime.EMBED, "w") as z:
        for name in (
            "python.exe",
            "python314.dll",
            "python314.zip",
            "pythonw.exe",
            "python314._pth",
            "LICENSE.txt",
            "python.cat",
        ):
            z.writestr(name, b"test")
    sig = sha256((cache / runtime.EMBED).read_bytes()).hexdigest()
    monkeypatch.setattr(runtime, "PYTHON_SHA", sig)
    spdx = {
        "packages": [
            dict(
                name="CPython",
                downloadLocation=runtime.BASE + runtime.EMBED,
                versionInfo=runtime.VERSION,
                checksums=[dict(algorithm="SHA256", checksumValue=sig)],
            )
        ]
    }
    (cache / (runtime.EMBED + ".spdx.json")).write_text(json.dumps(spdx), encoding="ascii")
    with ZipFile(cache / "test.whl", "w") as z:
        for name, ver in runtime.PACKAGES.items():
            z.writestr(f"{name}-{ver}.dist-info/licenses/LICENSE", b"notice")
            z.writestr(f"{name}/__init__.py", b"")
        z.writestr("numpy/tests/test_sample.py", b"")
        z.writestr("numpy.libs/blas.dll", b"test")
    pins = [
        runtime.Source(p.name, runtime.BASE + p.name, sha256(p.read_bytes()).hexdigest())
        for p in sorted(cache.iterdir())
    ]
    monkeypatch.setattr(runtime, "sources", lambda _: pins)
    record = runtime.build(out, cache=cache, offline=True)
    assert record == runtime.verify(out)
    files = record["files"]
    assert "pythonw.exe" not in files and "python.cat" not in files
    assert "Lib/site-packages/numpy/tests/test_sample.py" not in files
    assert "Lib/site-packages/numpy.libs/blas.dll" in files
    assert (out / "python314._pth").read_bytes() == runtime.SEARCH_PATH
    with pytest.raises(ValueError, match="new output"):
        runtime.build(out, cache=cache, offline=True)
    (out / "python.exe").write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum mismatch"):
        runtime.verify(out)
    (out / "python.exe").write_bytes(b"test")
    record["sources"][0]["sha256"] = "0" * 64
    (out / "runtime.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="identity"):
        runtime.verify(out)


@pytest.mark.skipif(
    os.name != "nt" or not os.getenv("MINECHIP_DESKTOP_RUNTIME_TEST"),
    reason="set MINECHIP_DESKTOP_RUNTIME_TEST to a trusted generated Windows x64 runtime",
)
def test_real_windows_runtime_in_an_isolated_workspace(tmp_path):
    app = tmp_path / "程序 目录" / "runtime"
    python = app / "python"
    source = Path(os.environ["MINECHIP_DESKTOP_RUNTIME_TEST"])
    runtime.verify(source)
    shutil.copytree(source, python)
    for package in ("minechip", "rededa"):
        shutil.copytree(
            runtime.ROOT / "src" / package,
            app / "Code" / "src" / package,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    work = tmp_path / "工作区 A"
    work.mkdir()
    (work / "minechip.py").write_text("raise AssertionError('untrusted directory import')")
    rtl = work / "全加器 示例.sv"
    rtl.write_bytes((runtime.ROOT / "examples/full_adder.sv").read_bytes())
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("MINECHIP", "PYTHON", "VIRTUAL_ENV"))
    }
    env.update(
        MINECHIP_WORKSPACE=str(work),
        PYTHONPATH=str(work),
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        PATH=str(Path(os.environ["SystemRoot"]) / "System32"),
    )

    def run(*args):
        return subprocess.run(
            [str(python / "python.exe"), "-B", "-X", "utf8", "-u", "-P", "-m", "minechip", *args],
            env=env,
            cwd=work,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=160,
            check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).stdout

    assert "MineChip " in run("--version")
    run(
        rtl.name, "--top", "full_adder", "--effort", "fast", "--topology", "matrix", "--out", "电路"
    )
    assert "PASS" in run("export", "电路", "--verify")
    out = work / "电路"
    manifest = json.loads((out / "exports/implementation.json").read_bytes())
    assert json.loads((out / "closure.json").read_bytes())["status"] == "LAYOUT_PROVED"
    assert set(manifest["files"]) == {"litematic", "nbt"}
    assert not (out / "full_adder.zip").exists() and not (work / "build/lab").exists()
    runtime.verify(python)
