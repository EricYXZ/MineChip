"""Run the router build contract without requiring a network connection, WSL or a compiler."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

import pytest

from tools import build_desktop_routers as builders
from tools import package_desktop as publisher


def test_release_lock_is_complete():
    assert set(builders.PINS) == {
        "g++-mingw-w64-x86-64-posix",
        "gcc-mingw-w64-x86-64-posix",
        "gcc-mingw-w64-x86-64-posix-runtime",
        "binutils-mingw-w64-x86-64",
        "gcc-mingw-w64-base",
        "mingw-w64-x86-64-dev",
        "mingw-w64-common",
    }
    for name, (relative, size, sha) in builders.PINS.items():
        assert relative.startswith("pool/universe/")
        assert Path(relative).name.startswith(name + "_")
        assert (
            relative.endswith(".deb") and 0 < size < 64 * 1024**2 and len(bytes.fromhex(sha)) == 32
        )
    assert builders.ROUTERS == publisher.ROUTERS
    assert {"-static", "-std=c++17", "-Wl,--no-insert-timestamp"} <= set(builders.FLAGS)


def test_import_filter_rejects_private_runtime_dependencies():
    table = "  DLL Name: KERNEL32.dll\n\tDLL Name: msvcrt.dll\n"
    assert builders._dependencies(table) == ["KERNEL32.dll", "msvcrt.dll"]
    for wrong in ("", table.splitlines()[0], table + "  DLL Name: libwinpthread-1.dll"):
        with pytest.raises(ValueError, match="imports"):
            builders._dependencies(wrong)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    cache = tmp_path / "archive cache"
    cache.mkdir()
    data = b"verified compiler inputs"
    pin = ("pool/universe/file.deb", len(data), hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(builders, "PINS", {"compiler": pin})
    (cache / "compiler.deb").write_bytes(data)
    native = tmp_path / "source"
    native.mkdir()
    monkeypatch.setattr(builders, "NATIVE", native)
    for name in builders.ROUTERS:
        (native / (name + ".cpp")).write_text("// fixture " + name, encoding="ascii")
    grants = {"COPYING.txt": hashlib.sha256(b"copyright").hexdigest()}
    monkeypatch.setattr(publisher, "CROSS_NOTICES", grants)
    monkeypatch.setattr(builders, "urlopen", lambda *a, **k: pytest.fail("must stay offline"))

    def worker(stage, distro):
        assert distro == "Ubuntu" and (stage / "packages/compiler.deb").read_bytes() == data
        out = stage / "results"
        (out / "licenses").mkdir(parents=True)
        (out / "licenses/COPYING.txt").write_bytes(b"copyright")
        for name in builders.ROUTERS:
            source = (stage / f"src/rededa/native/{name}.cpp").read_bytes()
            assert source == (native / (name + ".cpp")).read_bytes()
            # Minimal DOS stub, PE signature, amd64 machine ID, zero timestamp.
            payload = b"MZ" + bytes(58) + (64).to_bytes(4, "little") + b"PE\0\0\x64\x86" + bytes(6)
            (out / (name + ".exe")).write_bytes(payload + source)

    monkeypatch.setattr(builders, "_compile", worker)
    return cache, tmp_path / "路由 器"


def test_repeat_build_and_manifest_bind_sources_binaries_and_licenses(fixture):
    cache, out = fixture
    report = builders.build(out, cache=cache)
    assert report == builders.verify(out)
    second = out.with_name("rebuild")
    assert builders.build(second, cache=cache, compare=out) == report
    assert builders.main(["--verify", "--out", str(second), "--compare", str(out)]) is None
    assert list(cache.iterdir()) == [cache / "compiler.deb"]
    assert {p.name for p in out.iterdir()} == {
        "licenses",
        "routers.json",
        "channel.exe",
        "compact.exe",
    }
    with pytest.raises(ValueError, match="new output"):
        builders.build(out, cache=cache)
    with pytest.raises(ValueError, match="separate"):
        builders.build(cache / "out", cache=cache)
    (out / "licenses/COPYING.txt").write_bytes(b"changed")
    with pytest.raises(ValueError, match="license"):
        builders.verify(out)
    (builders.NATIVE / "channel.cpp").write_bytes(b"changed")
    with pytest.raises(ValueError, match="source or executable"):
        builders.verify(second)


def test_corrupt_or_missing_cache_never_runs_a_compiler(fixture, monkeypatch):
    cache, out = fixture
    monkeypatch.setattr(builders, "_compile", lambda *_: pytest.fail("unverified compiler"))
    file = cache / "compiler.deb"
    file.write_bytes(b"X" * file.stat().st_size)
    with pytest.raises(ValueError, match="SHA-256"):
        builders.build(out, cache=cache)
    file.unlink()
    with pytest.raises(ValueError, match="missing offline"):
        builders.build(out, cache=cache)
    assert not out.exists() and not any(cache.iterdir())


def test_fetch_bad_hash_or_redirect_never_reaches_cache(fixture, monkeypatch):
    cache, out = fixture
    file = cache / "compiler.deb"
    file.unlink()

    class Reply(io.BytesIO):
        def geturl(self):
            return source

    for source, error in (
        ("https://example.invalid/other", "redirect"),
        ("https://archive.ubuntu.com/ubuntu/pool/universe/file.deb", "download mismatch"),
    ):
        monkeypatch.setattr(builders, "urlopen", lambda *a, **k: Reply(b"untrusted"))
        with pytest.raises(ValueError, match=error):
            builders.build(out, cache=cache, fetch=True)
        assert not out.exists() and not any(cache.iterdir())


def test_rewritten_timestamp_or_byte_is_detected(fixture):
    cache, out = fixture
    report = builders.build(out, cache=cache)
    file = out / "compact.exe"
    data = bytearray(file.read_bytes())
    data[-1] ^= 1
    file.write_bytes(data)
    with pytest.raises(ValueError, match="source or executable"):
        builders.verify(out)
    data[72] = 42
    file.write_bytes(data)
    report["compact"]["binary"] = builders._sha(file)
    (out / "routers.json").write_text(json.dumps(report), encoding="ascii")
    with pytest.raises(ValueError, match="timestamp"):
        builders.verify(out)
