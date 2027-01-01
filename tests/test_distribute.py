"""Test MineChip release packaging in disposable folders, without starting Java."""

from __future__ import annotations

import hashlib
import io
import json
import stat
from zipfile import ZipFile, ZipInfo

import pytest

from tools import distribute as d
from minechip import verify as verifier


def put(file, contents=b"fixture"):
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_bytes(contents if isinstance(contents, bytes) else d.encode(contents))
    return file


def fake_workspace(root):
    for f in (
        "README.md",
        "docs/implementation.md",
        "requirements.txt",
        "pyproject.toml",
        "src/minechip/verify.py",
        "tools/benchmark.py",
        "tools/distribute.py",
        "MineChip.cmd",
        "中文启动.cmd",
        "index.html",
        "src/rededa/source.py",
        "src/minechip/__main__.py",
        "examples/test.sv",
        "docs/说明.md",
        "tests/test_ok.py",
        "src/minechip/web/logo.svg",
        "src/minechip/web/Geist.woff2",
        "src/minechip/web/site.css",
        "src/minechip/lab/java/eda/Harness.java",
        "src/minechip/lab/new_world.py",
        "src/minechip/lab/run.ps1",
        "src/minechip/lab/java/eda/meter/Tick.java",
        "src/minechip/lab/flat.snbt",
        "build/macro-lib/macro.lib",
        "build/memory-pdk/a.cell",
    ):
        put(root / f)
    put(root / "build/pdk/cells/F/formal/gold.log", b"proof log")
    put(
        root / "build/pdk/cells/manifest.json",
        {"files": {"F/formal/gold.log": d.sha(b"proof log")}},
    )
    for path in (
        "unreleased.zip",
        "benchmarks/compaction/data/regfile-wall.zip",
        "src/minechip/lab/flat/level.dat",
        "src/minechip/web/world.zip",
        "examples/region/r.1.1.mca",
        "src/minechip/lab/java/eda/meter/bad.exe",
        "src/minechip/lab/flat/userdata.dat.bak",
        "src/minechip/lab/java/eda/meter/cache/junk.java",
        "src/minechip/lab/flat/region/r.0.0.mca",
        "src/minechip/lab/runs/tmp/token.json",
        "src/minechip/lab/.env",
        "src/minechip/lab/secrets.py",
        "build/research/trace",
        "src/rededa/__pycache__/f.pyc",
        "src/rededa/.env.local",
        "tests/auth.json",
        "examples/local.key",
        "examples/.git/config",
        "docs/credentials.json",
        "benchmarks/compaction/isa/icarus/bench.vvp",
        "benchmarks/compaction/isa/icarus/automatic.txt",
        "benchmarks/compaction/isa/icarus/automatic.log",
    ):
        put(root / path, b"private-test-marker")
    return root


def fake_project(root, folder, top, prefix, kind=None):
    p = root / "build/v2" / folder
    p.mkdir(parents=True, exist_ok=True)
    key = "00adc42"
    name = prefix + top + ("-" + key if kind == "cold" else "")
    dest = p / (top + ".zip")
    with ZipFile(dest, "w") as z:
        z.writestr(name + "/", b"")
        z.writestr(name + "/level.dat", b"level-" + top.encode())
        z.writestr(name + "/region/", b"")
        z.writestr(name + "/region/r.-1.0.mca", b"\x00\x01raw-region" + top.encode())
        z.writestr(name + "/data/minecraft/game_rules.dat", b"rules")
    props = {
        "top": top,
        "size": [5, 3, 7],
        "area": 35,
        "volume": 105,
        "blocks": 24,
        "physical_graph_sha256": "2" * 64,
    }
    formal = {"status": "PROVED", "rtl_sha256": "3" * 64, "checked_bits": 7}
    bindings = {}
    for f in (
        "input.sv",
        "physical.json",
        "layout.json",
        "formal/proof.smt2",
        "formal/rtl/gold.sv",
    ):
        bindings[f] = d.sha(put(p / f))
    sg = {
        **props,
        "drc": "PASS",
        "lvs": "PASS",
        "formal": formal,
        "pads": {"status": "PASS"},
        "timing": {"status": "PASS"},
        "samples_per_load": 4,
        "bindings": bindings,
    }
    put(p / "signoff.json", sg)
    game = {
        "status": "PASS",
        "lab": key,
        "save": f"C:\\Users\\Person\\saves\\{name}",
        "runs": ["placed", "reloaded"],
    }
    for field, branch in (("retention", "retention"), ("cold_reload", "cold")):
        put(p / branch / "29043299c1/old.csv", b"private-test-marker")
        if kind == branch:
            details = {"status": "PASS", "evidence": branch + "/" + key}
            game[field] = details
            put(p / branch / key / "readback.csv")
            if branch == "retention":
                put(p / branch / "summary.json", details)
    report = {
        **props,
        "game": game,
        "formal": {**formal, "physical_graph_sha256": props["physical_graph_sha256"]},
    }
    put(p / "report.json", report)
    closure = {k: v for k, v in sg.items() if k != "bindings"}
    closure.update(
        format="rededa/closure-1",
        status="CLOSED",
        archive_sha256=d.sha(dest),
        game="PASS",
        signoff_sha256=d.sha(p / "signoff.json"),
        snapshot_sha256="4" * 64,
        loads=2,
        sampled_vectors=8,
        cold_reload={} if kind == "cold" else None,
        retention={} if kind == "retention" else None,
    )
    put(p / "closure.json", closure)
    for path in (
        "index.html",
        "macro.html",
        "overview.png",
        "placed.csv",
        "reloaded.csv",
        "clock-hold.csv",
        "exports/macro.zip",
        "masters/a/formal/gold.log",
        "masters/a/macro.html",
        "masters/a/data.lib",
    ):
        put(p / path)
    put(
        p / "masters/a/manifest.json",
        {
            "files": {
                "formal/gold.log": d.sha(b"fixture"),
                "macro.html": d.sha(b"fixture"),
            }
        },
    )
    for path in (
        "release.log",
        "studio.json",
        "studio-build.log",
        "private_key.json",
        "session.lock",
        "api_key.txt",
    ):
        put(p / path, b"private-test-marker")
    return {
        "name": top,
        "folder": f"build/v2/{folder}/",
        "world": name,
        "archive_sha256": closure["archive_sha256"],
        "game": "PASS",
        "formal": "PROVED",
        "closure": "CLOSED",
    }


@pytest.fixture
def tree(tmp_path, monkeypatch):
    root = fake_workspace(tmp_path / "repo")
    catalog = [
        fake_project(root, "stack20", "serial_stack", "RedstoneEDA-II-", "retention"),
        fake_project(root, "new_machine", "new_machine", "MineChip-", "cold"),
    ]
    put(root / "build/v2/catalog.json", catalog)
    put(root / "build/v2/research/report.json", {"game": {"status": "NOT_RUN"}})
    calls = []

    def verify(path, *, installed, rtl):
        calls.append((path.name, installed, rtl))
        r = d.read(path / "closure.json")
        return {
            "top": r["top"],
            "directory": path.name,
            "status": "PASS",
            "closure": r["status"],
            "formal": "PROVED",
            "archive": {"sha256": r["archive_sha256"], "installed": installed},
            "physical_graph_sha256": r["physical_graph_sha256"],
            "snapshot_sha256": r["snapshot_sha256"],
            "rtl": r["formal"],
            "blocks": r["blocks"],
            "samples": 4,
            "runs": ["placed", "reloaded"],
        }

    monkeypatch.setattr(verifier, "verify", verify)
    monkeypatch.setattr(d, "ROOT", root)
    return root, tmp_path / "out", calls


def test_source_works_alone_and_excludes_private_runtime(tmp_path):
    root = fake_workspace(tmp_path / "repo")
    target = tmp_path / "stage"
    result = d.build(root, only="source", out=target)
    assert set(result) == {"MineChip-source.zip"}
    with ZipFile(target / "MineChip-source.zip") as z:
        assert all(f.startswith("MineChip/") for f in z.namelist())
        assert not any(b"private-test-marker" in z.read(f) for f in z.namelist())
        for required in (
            "docs/implementation.md",
            "MineChip.cmd",
            "中文启动.cmd",
            "src/minechip/__main__.py",
            "src/minechip/lab/java/eda/meter/Tick.java",
            "src/minechip/lab/flat.snbt",
            "build/pdk/cells/F/formal/gold.log",
            "build/macro-lib/macro.lib",
            "build/memory-pdk/a.cell",
            "src/minechip/web/Geist.woff2",
            "src/minechip/web/site.css",
            "src/minechip/web/logo.svg",
        ):
            assert "MineChip/" + required in z.namelist()
        assert "MineChip/index.html" not in z.namelist()
    assert not (root / "build/v2/validation.json").exists()
    assert d.build(root, only="source", out=target) == result


def test_validation_then_complete_portable_bundles_and_checksums(tree):
    root, out, calls = tree
    v = root / "build/v2"
    reports = {f: d.sha(f) for f in v.glob("*/report.json")}
    assert d.main(["--validate-only", "--installed", "--out", str(out)]) == 0
    assert calls == [("new_machine", True, True), ("stack20", True, True)]
    assert not out.exists()
    verification = d.read(v / "validation.json")
    assert verification["status"] == "PASS" and verification["unpublished"] == [
        "research"
    ]
    assert d.main(["--reuse-validation", "--out", str(out)]) == 0
    assert len(calls) == 2
    assert {f: d.sha(f) for f in reports} == reports
    expected = {f"MineChip-{kind}.zip" for kind in d.PACKAGES}
    assert {f.name for f in out.glob("*.zip")} == expected
    assert sorted((out / "SHA256SUMS.txt").read_text().splitlines()) == sorted(
        f"{hashlib.sha256((out / f).read_bytes()).hexdigest()}  {f}" for f in expected
    )
    with (
        ZipFile(out / "MineChip-kit.zip") as kit,
        ZipFile(out / "MineChip-worlds.zip") as worlds,
    ):
        assert "MineChip/index.html" in kit.namelist()
        assert json.loads(kit.read("MineChip/build/v2/validation.json")) == verification
        assert not any(b"private-test-marker" in kit.read(f) for f in kit.namelist())
        assert not any(
            "29043299c1" in f or "build/v2/research/" in f for f in kit.namelist()
        )
        original = {}
        for row in d.read(v / "catalog.json"):
            path = root / row["folder"]
            folder = "MineChip/" + row["folder"]
            assert (
                json.loads(kit.read(folder + "report.json"))["game"]["save"]
                == row["world"]
            )
            for f in (
                "closure.json",
                "signoff.json",
                "overview.png",
                "index.html",
                "masters/a/formal/gold.log",
                "placed.csv",
            ):
                assert kit.read(folder + f) == (path / f).read_bytes()
            zipname = row["name"] + ".zip"
            assert kit.read(folder + zipname) == (path / zipname).read_bytes()
            with ZipFile(path / zipname) as old:
                original.update({k: old.read(k) for k in old.namelist()})
        assert {k: worlds.read(k) for k in worlds.namelist()} == original
        assert "MineChip/build/v2/stack20/retention/summary.json" in kit.namelist()
        assert (
            "MineChip/build/v2/new_machine/cold/00adc42/readback.csv" in kit.namelist()
        )
        assert all(not k.startswith("MineChip/") for k in worlds.namelist())
    assert d.build(root, out=out, only="kit", reuse_validation=True).keys() == expected


@pytest.mark.parametrize(
    "filename,why",
    [
        ("signoff.json", "signoff"),
        ("input.sv", "bound file"),
        ("formal/proof.smt2", "bound file"),
        ("reloaded.csv", "stale"),
        ("masters/a/formal/gold.log", "bound file"),
        ("serial_stack.zip", "archive hash"),
    ],
)
def test_reuse_rejects_changed_receipts_or_evidence(tree, filename, why):
    root, out, _ = tree
    d.build(root, validate_only=True)
    with (root / "build/v2/stack20" / filename).open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError, match=why):
        d.build(root, out=out, reuse_validation=True)
    assert not out.exists()


def test_missing_or_stale_validation_and_catalog_do_not_publish(tree):
    root, out, calls = tree
    with pytest.raises(ValueError, match="validate-only"):
        d.build(root, out=out, reuse_validation=True)
    d.build(root, validate_only=True)
    with pytest.raises(ValueError, match="matching RTL validation"):
        d.build(root, out=out, reuse_validation=True, installed=True)
    put(root / "build/v2/catalog.json", [])
    with pytest.raises(ValueError, match="catalog"):
        d.build(root, out=out, reuse_validation=True)
    assert len(calls) == 2 and not out.exists()


def test_unsealed_zip_and_renamed_rtl_top_never_enter_cache(tree):
    root, out, _ = tree
    p = root / "build/v2/stack20/closure.json"
    c = d.read(p)
    put(p, {**c, "status": "LAYOUT_PROVED"})
    with pytest.raises(ValueError, match="incomplete signoff"):
        d.build(root, out=out)
    put(p, {**c, "top": "stack20"})
    with pytest.raises(ValueError, match="inconsistent RTL top"):
        d.build(root, out=out)
    assert not (root / "build/v2/validation.json").exists()


def test_failed_new_check_does_not_clobber_good_receipt(tree, monkeypatch):
    root, out, _ = tree
    cache = d.build(root, validate_only=True)
    previous = cache.read_bytes()

    def fail(*args, **kwargs):
        raise ValueError("test verification failed")

    monkeypatch.setattr(verifier, "verify", fail)
    with pytest.raises(ValueError, match="verification failed"):
        d.build(root, out=out)
    assert not out.exists() and cache.read_bytes() == previous


@pytest.mark.parametrize(
    "bad",
    [
        "C:/tmp/x",
        "/a",
        "a\\b",
        "a/../b",
        "a/./b",
        "a/",
        "a//b",
        "a./b",
        "NUL",
        "com1.ini",
        "sub/aux",
        "sub/CONOUT$",
        "a\0file",
        "file:stream",
        "file ",
        "q?x",
        "foo|bar",
    ],
)
def test_unsafe_archive_names_are_rejected(bad):
    with pytest.raises(ValueError):
        d.Paths().add(bad)


@pytest.mark.parametrize(
    "a,b",
    [
        ("a", "a"),
        ("a", "a/b"),
        ("d/file", "d"),
        ("D/x", "d/y"),
        ("page.TXT", "page.txt"),
        ("café", "cafe\u0301"),
    ],
)
def test_collisions_on_windows_and_macos(a, b):
    tree = d.Paths()
    tree.add(a)
    with pytest.raises(ValueError):
        tree.add(b)


@pytest.mark.parametrize(
    "bad",
    [
        "Other/level.dat",
        "MineChip-x/../save.txt",
        "MineChip-x/playerdata/u.dat",
        "MineChip-x/level.dat_old",
        "MineChip-x/data/minecraft/link.dat",
        "MineChip-x/session.lock",
    ],
)
def test_runtime_or_link_in_world_cannot_bypass_paths(bad):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as z:
        z.writestr("MineChip-x/level.dat", b"raw")
        item = ZipInfo(bad)
        if bad.endswith("link.dat"):
            item.external_attr = (stat.S_IFLNK | 0o777) << 16
        z.writestr(item, b"extra")
    with ZipFile(stream) as z, pytest.raises(ValueError):
        list(d._world_files(z, "MineChip-x"))


def test_link_inside_public_tree_is_rejected(tmp_path, monkeypatch):
    root = fake_workspace(tmp_path / "src")
    secret = put(tmp_path / "not-public.txt")
    try:
        (root / "docs" / "linked.txt").symlink_to(secret)
    except OSError:
        # Windows installations without Developer Mode commonly disallow
        # creating a link. Still exercise the junction detection branch.
        path = type(root)
        original = getattr(path, "is_junction", lambda _: False)
        monkeypatch.setattr(
            path,
            "is_junction",
            lambda p: p == root / "docs" or original(p),
            raising=False,
        )
    with pytest.raises(ValueError, match="links are not release inputs"):
        d.build(root, out=tmp_path / "out", only="source")


def test_detect_change_between_discovery_and_zip_write(tmp_path):
    root = fake_workspace(tmp_path / "src")
    items = d.source_files(root)
    (root / "README.md").write_bytes(b"changed")
    writer = d.Bundle(tmp_path / "invalid.zip")
    with writer.archive, pytest.raises(ValueError, match="changed while packing"):
        writer.entries(items)


def test_embedded_credential_rejected_without_echo_or_partial_publication(tmp_path):
    root = fake_workspace(tmp_path / "src")
    target = tmp_path / "dest"
    previous = d.build(root, only="source", out=target)
    token = b"x" * 45
    put(
        root / "docs/fixture.json",
        b" " * (d.CHUNK - 5) + b'{"access_token":"' + token + b'"}',
    )
    with pytest.raises(ValueError, match="possible private credential") as error:
        d.build(root, only="source", out=target)
    assert token.decode() not in str(error.value)
    assert d.sha(target / "MineChip-source.zip") == previous["MineChip-source.zip"]
