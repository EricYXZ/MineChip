"""A local-only test installation built from tiny synthetic ZIP entries.

No part of a game, mod or JDK is bundled in this suite. Fixture executables
are inert placeholders. Runtime discovery and filesystem checks are real.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import runtime as rt


def archive(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for name, blob in entries.items():
            z.writestr(name, json.dumps(blob) if isinstance(blob, dict) else blob)
    return stream.getvalue()


def write(path, blob):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(blob).encode() if isinstance(blob, dict) else blob)
    return path


def info(path):
    return {
        "size": path.stat().st_size,
        "sha1": hashlib.sha1(path.read_bytes()).hexdigest(),
    }


def snapshot(root):
    return {
        str(p.relative_to(root)): (
            hashlib.sha256(p.read_bytes()).hexdigest(),
            p.stat().st_mtime_ns,
        )
        for p in root.rglob("*")
        if p.is_file()
    }


def api_blob(
    *, version="0.169.3+26.4", dependency=">=0.20.0", minecraft="~26.4-", bad=None
):
    keys = [
        "META-INF/jars/fabric-events-1.0+foo.jar",
        "META-INF/jars/fabric-api-base-2.0.jar",
    ]
    events = archive(
        {k: b"event" for k in rt._API_CLASSES}
        if bad != "missing_class"
        else {"empty": b"x"}
    )
    pieces = {keys[0]: events, keys[1]: archive({"marker": b"base"})}
    if bad == "escaped_name":
        keys[0] = "../../outside.jar"
    if bad == "nested_dir":
        keys[0] = "META-INF/jars/a/other.jar"
    if bad == "duplicate":
        keys.append(keys[0])
    if bad == "bad_module":
        pieces[keys[1]] = b"incomplete"
    if bad == "missing_module":
        del pieces[keys[0]]
    mod = {
        "id": "fabric-api",
        "version": version,
        "depends": {"minecraft": minecraft, "fabricloader": dependency, "java": ">=25"},
        "jars": [{"file": k} for k in keys],
    }
    return archive({"fabric.mod.json": mod, **pieces})


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = (tmp_path / "source kit" / "RedstoneEDA").resolve()
    root.mkdir(parents=True)
    monkeypatch.setattr(rt, "ROOT", root)
    for name in (
        "REDSTONEEDA_GAME_ROOT",
        "REDSTONEEDA_INSTANCE",
        "REDSTONEEDA_JAVA_HOME",
        "REDSTONEEDA_FABRIC_API",
        "JAVA_HOME",
        "APPDATA",
        "LOCALAPPDATA",
    ):
        monkeypatch.delenv(name, raising=False)
    game = tmp_path / "本机 游戏数据"
    instance = root.parent / "game-26.4"
    api = write(instance / "mods/fabric-api-local.jar", api_blob())
    client = write(
        game / "versions/26.4/26.4.jar",
        archive(
            {
                "version.json": {"id": rt.VERSION},
                "net/minecraft/client/Minecraft.class": b"fake",
            }
        ),
    )
    asset = b"icon"
    h = hashlib.sha1(asset).hexdigest()
    obj = write(game / "assets/objects" / h[:2] / h, asset)
    idx = write(
        game / "assets/indexes/36.json",
        {"objects": {"icon": {"hash": h, "size": len(asset)}}},
    )

    def lib(name, blob=None):
        rel = rt._artifact({"name": name})[1]
        jar = write(
            game / "libraries" / rel,
            archive({"stub": b"jar"}) if blob is None else blob,
        )
        return jar, {"name": name, **info(jar)}

    mixin, mix = lib(
        "net.fabricmc:sponge-mixin:1.0+extra",
        archive({"org/spongepowered/asm/mixin/Mixin.class": b"class"}),
    )
    asm, asm_meta = lib("org.ow2.asm:asm:9.10.1")
    loader, loader_meta = lib(
        "net.fabricmc:fabric-loader:0.20.1",
        archive(
            {
                "fabric.mod.json": {"id": "fabricloader", "version": rt.LOADER},
                "fabric-installer.json": {
                    "libraries": {
                        "common": [asm_meta, mix],
                        "client": [],
                        "server": [{"name": "optional:server:1"}],
                    }
                },
                "net/fabricmc/api/ClientModInitializer.class": b"class",
                rt.MAIN.replace(".", "/") + ".class": b"launcher",
            }
        ),
    )
    native, nmeta = lib("org.example:demo:1:natives-" + rt.SYSTEM)
    nmeta["rules"] = [{"action": "allow", "os": {"name": rt.SYSTEM}}]
    data, common = lib("org.example:data:2")
    common = {
        "name": common["name"],
        "downloads": {
            "artifact": {
                "path": data.relative_to(game / "libraries").as_posix(),
                **info(data),
            }
        },
    }
    base = write(
        game / "versions/26.4/26.4.json",
        {
            "id": rt.VERSION,
            "javaVersion": {"majorVersion": 25},
            "assetIndex": {"id": "36", **info(idx)},
            "downloads": {"client": info(client)},
            "libraries": [
                common,
                nmeta,
                {
                    "name": "missing:other-os:1",
                    "rules": [{"action": "allow", "os": {"name": "other"}}],
                },
            ],
        },
    )
    profile = write(
        game / "versions" / rt.PROFILE / (rt.PROFILE + ".json"),
        {
            "id": rt.PROFILE,
            "inheritsFrom": rt.VERSION,
            "mainClass": rt.MAIN,
            "libraries": [asm_meta, mix, loader_meta],
        },
    )
    jdk = tmp_path / "jdk 25"
    write(jdk / "release", b'JAVA_VERSION="25.0.5.1"\n')
    ext = ".exe" if os.name == "nt" else ""
    for key in ("java", "javaw", "javac", "jar"):
        write(jdk / "bin" / (key + ext), b"not executable code").chmod(0o755)
    pwsh = write(tmp_path / "pwsh.exe", b"placeholder")
    monkeypatch.setattr(
        rt, "_powershell", lambda: {"pwsh": str(pwsh), "pwsh_version": "7.6.0"}
    )
    monkeypatch.setattr(
        rt, "_yosys", lambda: {"yosys": "/bin/yosys", "yosys_version": "0.67"}
    )
    monkeypatch.setattr(rt, "_cpp", lambda: {"compiler": ["g++"], "standard": "C++17"})
    monkeypatch.setattr(
        rt,
        "_python",
        lambda: {"package": {"version": "1", "required": "1", "ok": True}},
    )
    # Sentinel files are never involved in discovery.
    private = [
        write(folder / file, b"DO NOT READ")
        for folder, file in [
            (game, "launcher_accounts.json"),
            (game, "launcher_profiles.json"),
            (instance, "usercache.json"),
            (instance, "options.txt"),
            (instance, "saves/own/level.dat"),
        ]
    ]
    return SimpleNamespace(
        root=root,
        game=game,
        instance=instance,
        api=api,
        base=base,
        profile=profile,
        client=client,
        loader=loader,
        mixin=mixin,
        asm=asm,
        native=native,
        data=data,
        jdk=jdk,
        asset=obj,
        index=idx,
        options={"game_root": game, "instance": instance, "java_home": jdk},
        private=private,
        out=root / "build/runtime",
        client_paths=[loader, mixin, asm, data, native, client],
    )


def cache(env):
    folder = env.root.parent / "tools/build"
    modules = rt._api(env.instance, None)[2]
    extra = [write(folder / "api" / name, blob) for name, blob in modules.items()]
    write(folder / "26.4.cp", rt._encode_cp(env.client_paths))
    write(folder / "full.cp", rt._encode_cp([*env.client_paths, *extra]))
    return folder, extra


def test_doctor_never_reads_accounts_or_writes_files(env, monkeypatch):
    original = snapshot(env.root.parent.parent)
    permitted = Path.open

    def guarded(self, *a, **kw):
        assert self not in env.private, f"unexpected private access {self.name}"
        return permitted(self, *a, **kw)

    with monkeypatch.context() as check:
        check.setattr(Path, "open", guarded)
        summary = rt.doctor(**env.options)
    assert summary["status"] == summary["lab"]["status"] == "READY"
    assert summary["lab"]["client_entries"] == 6 and summary["lab"]["api_modules"] == 2
    assert summary["lab"]["asset_objects"] == 1
    assert not env.out.exists() and snapshot(env.root.parent.parent) == original


def test_prepare_standalone_works_after_relocation_and_preserves_originals(env):
    refs = [snapshot(p) for p in (env.game, env.instance, env.jdk)]
    result = rt.prepare(**env.options)
    assert result == rt.load() and rt.saves() == env.instance / "saves"
    assert result["source"] == "libraries" and result["asset_index"] == "36"
    assert rt._cp(env.out / "26.4.cp") == env.client_paths
    full = rt._cp(env.out / "full.cp")
    assert full[:6] == env.client_paths and len(full) == 8
    assert all(
        p.is_relative_to(env.out / "api") and zipfile.is_zipfile(p) for p in full[6:]
    )
    assert all(p.is_file() for p in full)
    for name in ("runtime.json", "26.4.cp", "full.cp"):
        assert not (env.out / name).read_bytes().startswith(b"\xef\xbb\xbf")
    before = snapshot(env.out)
    assert rt.doctor()["status"] == "READY"
    assert rt.prepare() == result and snapshot(env.out) == before
    assert [snapshot(p) for p in (env.game, env.instance, env.jdk)] == refs


def test_existing_parent_workspace_is_preferred_only_when_identical(env, monkeypatch):
    folder, modules = cache(env)
    monkeypatch.setenv("JAVA_HOME", str(env.jdk))
    settings = rt.prepare()
    assert settings["source"] == "workspace" and not (env.out / "api").exists()
    assert rt._cp(Path(settings["full_cp"])) == rt._cp(folder / "full.cp")
    assert rt.load() == settings
    modules[0].write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="Fabric API"):
        rt.load()
    updated = rt.prepare()
    assert updated["source"] == "libraries"
    assert rt.load() == updated and modules[0].read_bytes() == b"corrupt"


def test_classpath_injection_cannot_add_unrecognized_library(env, monkeypatch):
    folder, _ = cache(env)
    extra = write(env.root.parent / "unrelated.jar", archive({"x": b"x"}))
    cp = folder / "26.4.cp"
    cp.write_bytes(rt._encode_cp([*rt._cp(cp), extra]))
    monkeypatch.setenv("JAVA_HOME", str(env.jdk))
    got = rt.prepare()
    assert got["source"] == "libraries"
    assert extra not in rt._cp(env.out / "26.4.cp")


def test_cli_rebuild_environment_overrides_and_explicit_api(env, monkeypatch, capsys):
    cache(env)
    monkeypatch.setenv("REDSTONEEDA_GAME_ROOT", str(env.game))
    monkeypatch.setenv("REDSTONEEDA_INSTANCE", str(env.instance))
    monkeypatch.setenv("REDSTONEEDA_JAVA_HOME", str(env.jdk))
    monkeypatch.setenv("REDSTONEEDA_FABRIC_API", str(env.api))
    assert rt.main(["prepare", "--json", "--rebuild"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == rt.load() and result["source"] == "libraries"
    assert rt.main(["doctor"]) == 0
    text = capsys.readouterr().out
    assert "READY" in text and str(env.game) not in text and str(env.jdk) not in text


def test_installed_loader_metadata_can_replace_absent_profile(env):
    env.profile.unlink()
    assert rt.prepare(**env.options)["source"] == "libraries"
    assert rt._cp(env.out / "26.4.cp") == env.client_paths


@pytest.mark.parametrize(
    "failure",
    [
        "wrong_minecraft",
        "wrong_fabric",
        "bad_jar",
        "bad_index",
        "bad_asset",
        "missing_client",
        "missing_library",
        "changed_library",
        "wrong_jdk",
        "no_javac",
        "wrong_loader",
        "bad_path",
        "bad_mod",
        "wrong_game_mod",
        "newer_loader_required",
        "duplicate_api",
        "other_mixin",
        "missing_api",
        "empty_index",
        "changed_client",
        "version_path_escape",
    ],
)
def test_missing_or_incompatible_installation_cannot_generate_configuration(
    env, failure
):
    def update(path, key, val):
        obj = json.loads(path.read_bytes())
        obj[key] = val
        write(path, obj)

    if failure == "wrong_minecraft":
        update(env.base, "id", "26.5")
    if failure == "wrong_fabric":
        update(env.profile, "inheritsFrom", "1.21.11")
    if failure == "bad_jar":
        env.api.write_bytes(b"not a jar")
    if failure == "bad_index":
        env.index.write_bytes(b"{}")
    if failure == "bad_asset":
        env.asset.unlink()
    if failure == "missing_client":
        env.client.unlink()
    if failure == "missing_library":
        env.native.unlink()
    if failure == "changed_library":
        raw = env.data.read_bytes()
        env.data.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    if failure == "wrong_jdk":
        (env.jdk / "release").write_bytes(b'JAVA_VERSION="21.0.11"\n')
    if failure == "no_javac":
        next((env.jdk / "bin").glob("javac*")).unlink()
    if failure == "wrong_loader":
        env.loader.unlink()
    if failure == "bad_path":
        update(
            env.base,
            "libraries",
            [
                {
                    "name": "bad:lib:1",
                    "downloads": {"artifact": {"path": "../other.jar"}},
                }
            ],
        )
    if failure == "bad_mod":
        env.api.write_bytes(api_blob(version="1.0+1.21", minecraft="~1.21"))
    if failure == "wrong_game_mod":
        env.api.write_bytes(api_blob(minecraft="~26.3-"))
    if failure == "newer_loader_required":
        env.api.write_bytes(api_blob(dependency=">=0.21.0"))
    if failure == "duplicate_api":
        shutil.copyfile(env.api, env.api.with_name("fabric-api-other.jar"))
    if failure == "other_mixin":
        env.mixin.write_bytes(archive({"dummy": b"jar"}))
    if failure == "missing_api":
        env.api.unlink()
    if failure == "empty_index":
        update(env.base, "assetIndex", {})
    if failure == "changed_client":
        env.client.write_bytes(b"not a client")
    if failure == "version_path_escape":
        update(env.base, "assetIndex", {"id": "../../unauthorized"})
    status = rt.doctor(**env.options)
    assert status["status"] == "INCOMPLETE" and status["errors"]
    with pytest.raises(ValueError):
        rt.prepare(**env.options)
    assert not env.out.exists()


@pytest.mark.parametrize(
    "bad",
    [
        "escaped_name",
        "nested_dir",
        "duplicate",
        "missing_class",
        "bad_module",
        "missing_module",
    ],
)
def test_only_declared_flat_valid_nested_jars_are_used(env, bad):
    env.api.write_bytes(api_blob(bad=bad))
    with pytest.raises(ValueError, match="Fabric API"):
        rt.prepare(**env.options)
    assert not env.out.exists() and not (env.root / "outside.jar").exists()


def test_explicit_jar_selects_one_compatible_copy(env):
    shutil.copyfile(env.api, env.api.with_name("fabric-api-other.jar"))
    assert rt.prepare(**env.options, fabric_api=env.api)["fabric_api"] == str(env.api)


def test_failing_refresh_preserves_previous_local_configuration(env):
    rt.prepare(**env.options)
    cache_files = snapshot(env.out)
    env.asm.unlink()
    with pytest.raises(ValueError):
        rt.prepare(**env.options)
    assert snapshot(env.out) == cache_files
    with pytest.raises(ValueError, match="incomplete"):
        rt.load()


def test_configuration_is_tied_to_the_project_and_saves_path(env):
    with pytest.raises(FileNotFoundError):
        rt.load()
    assert rt.saves() == env.instance / "saves"
    cfg = rt.prepare(**env.options)
    target = env.out / "runtime.json"
    other = {**cfg, "saves": str(env.game / "other")}
    write(target, other)
    with pytest.raises(ValueError, match="instance"):
        rt.saves()
    write(target, cfg)
    (env.out / "full.cp").write_bytes(b"unrelated")
    with pytest.raises(ValueError, match="changed"):
        rt.load()


def test_badly_redirected_output_is_never_written(env):
    other = env.game / "versions"
    dest = env.root / "build"
    try:
        dest.symlink_to(other, target_is_directory=True)
    except OSError:
        winapi = pytest.importorskip("_winapi")
        winapi.CreateJunction(str(other), str(dest))
    with pytest.raises(ValueError, match="runtime directory"):
        rt.prepare(**env.options)
    assert not (other / "runtime").exists()


def test_missing_eda_tools_do_not_block_lab_only_prepare(env, monkeypatch):
    def no_tool():
        raise ValueError("missing")

    monkeypatch.setattr(rt, "_yosys", no_tool)
    monkeypatch.setattr(rt, "_cpp", no_tool)
    d = rt.doctor(**env.options)
    assert d["status"] == "INCOMPLETE" and d["lab"]["status"] == "READY"
    assert set(d["errors"]) == {"cpp", "yosys"}
    assert rt.prepare(**env.options)["status"] == "READY"


def test_native_probe_is_syntax_only(monkeypatch):
    monkeypatch.delenv("MINECHIP_PORTABLE_ROUTERS", raising=False)
    seen = []
    monkeypatch.setattr(
        rt.shutil, "which", lambda tool: {"g++": "/tools/compiler"}.get(tool)
    )

    def run(cmd, **kw):
        seen.append((cmd, kw))
        return subprocess.CompletedProcess(cmd, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(rt.subprocess, "run", run)
    assert rt._cpp()["standard"] == "C++17"
    cmd, kw = seen[0]
    assert "-fsyntax-only" in cmd and "-std=c++17" in cmd and "-o" not in cmd
    assert b"__cplusplus" in kw["input"] and "shell" not in kw


def test_os_filter_uses_last_matching_rule():
    assert rt._allowed(
        {
            "rules": [
                {"action": "allow"},
                {"action": "disallow", "os": {"name": "foreign"}},
            ]
        }
    )
    assert not rt._allowed(
        {
            "rules": [
                {"action": "allow"},
                {"action": "disallow", "os": {"name": rt.SYSTEM}},
            ]
        }
    )
    assert not rt._allowed(
        {"rules": [{"action": "allow", "features": {"is_demo_user": True}}]}
    )
def test_desktop_path_falls_back_to_prepared_pwsh_and_current_venv(env, monkeypatch):
    import sys

    record = rt.prepare(**env.options)
    monkeypatch.delenv("MINECHIP_PWSH", raising=False)
    monkeypatch.delenv("REDSTONEEDA_PWSH", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert rt.shell_path() == record["pwsh"]
    assert rt.lab_command() == [
        record["pwsh"], "-NoProfile", "-File", str(rt.LAB / "run.ps1"),
        "-Workspace", str(env.root), "-PythonExe", sys.executable]
    (env.out / "full.cp").write_text("moved")
    with pytest.raises(ValueError, match="PowerShell"):
        rt.shell_path()


def test_explicit_powershell_is_not_interpreted_as_shell_code(tmp_path, monkeypatch):
    tool = write(tmp_path / "PowerShell 7" / "pwsh.exe", b"placeholder")
    monkeypatch.setenv("MINECHIP_PWSH", str(tool))
    assert rt.shell_path() == str(tool.resolve())
    monkeypatch.setenv("MINECHIP_PWSH", "pwsh --not-an-executable")
    with pytest.raises(ValueError, match="MINECHIP_PWSH"):
        rt.shell_path()


def test_shell_cache_never_uses_an_executable_in_the_project(tmp_path, monkeypatch):
    bad = write(tmp_path / "bin" / "pwsh.exe", b"placeholder")
    monkeypatch.setattr(rt, "ROOT", tmp_path)
    monkeypatch.setattr(rt, "load", lambda: {"pwsh": str(bad)})
    monkeypatch.delenv("MINECHIP_PWSH", raising=False)
    monkeypatch.delenv("REDSTONEEDA_PWSH", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="PowerShell"):
        rt.shell_path()


def test_mac_patch_client_can_use_separate_loader_without_a_launcher_profile(env, tmp_path):
    version = "26.4.1"
    fabric = tmp_path / "private loader"
    for jar in (env.loader, env.mixin, env.asm):
        target = fabric / jar.relative_to(env.game)
        target.parent.mkdir(parents=True, exist_ok=True)
        jar.rename(target)
    meta = json.loads(env.base.read_bytes())
    meta["id"] = version
    folder = env.game / "versions" / version
    client = write(folder / (version + ".jar"), archive({
        "version.json": {"id": version},
        "net/minecraft/client/Minecraft.class": b"fake",
    }))
    meta["downloads"]["client"] = info(client)
    write(folder / (version + ".json"), meta)
    before = snapshot(env.game)
    jars, game = rt._game(env.game, version=version, fabric_root=fabric)
    assert jars[0].is_relative_to(fabric) and jars[-1] == client
    assert env.native in jars and game["asset_index"] == "36"
    assert snapshot(env.game) == before
