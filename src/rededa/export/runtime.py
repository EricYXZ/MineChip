"""Discover or prepare a local, offline Java 26.4/Fabric lab runtime.

Only game version metadata, libraries, assets and the selected Fabric API
are read. There is no launcher profile, account, network or game operation.
The two classpaths and their manifest belong in the ignored build directory.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from minechip.paths import LAB, ROOT
VERSION = "26.4"
LOADER = "0.20.1"
PROFILE = f"fabric-loader-{LOADER}-{VERSION}"
MAIN = "net.fabricmc.loader.impl.launch.knot.KnotClient"
FORMAT = "rededa/runtime-1"
SYSTEM = {"Windows": "windows", "Darwin": "osx", "Linux": "linux"}.get(
    platform.system(), "unknown"
)
_WINDOWS = os.name == "nt"
_BAD = (
    ValueError,
    TypeError,
    KeyError,
    IndexError,
    AttributeError,
    OSError,
    zipfile.BadZipFile,
    RuntimeError,
    subprocess.SubprocessError,
)
_API_CLASSES = {
    "net/fabricmc/fabric/api/client/event/lifecycle/v1/ClientTickEvents.class",
    "net/fabricmc/fabric/api/event/lifecycle/v1/ServerTickEvents.class",
    "net/fabricmc/fabric/api/event/lifecycle/v1/ServerLifecycleEvents.class",
}


def _setting(key):
    """MineChip settings take precedence over legacy instance variables."""
    return os.getenv("MINECHIP_" + key) or os.getenv("REDSTONEEDA_" + key)


def _need(condition, message):
    if not condition:
        raise ValueError(message)


def _json(blob):
    def unique(items):
        obj = dict(items)
        _need(len(obj) == len(items), "duplicate JSON key")
        return obj

    return json.loads(blob, object_pairs_hook=unique)


def _hash(path, algorithm="sha256"):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, algorithm).hexdigest()


def _under(root, rel):
    """Metadata controls only relative filenames within this local tree."""
    _need(
        isinstance(rel, str)
        and re.fullmatch(r"[A-Za-z0-9_+./~-]+", rel)
        and all(k not in ("", ".", "..") for k in rel.split("/")),
        f"unsafe local game path {rel!r}",
    )
    p = (root / rel).resolve()
    _need(
        p.is_relative_to(root.resolve()),
        f"game path outside configured directory: {rel}",
    )
    return p


def _checked(path, meta):
    _need(path.is_file(), f"missing local file {path.name}")
    size = path.stat().st_size
    _need(size > 0 and meta.get("size", size) == size, f"wrong size for {path.name}")
    for name in ("sha256", "sha1"):
        if name in meta:
            _need(
                _hash(path, name) == meta[name].lower(),
                f"{name} mismatch for {path.name}",
            )
            break
    else:
        if path.suffix == ".jar":
            _need(zipfile.is_zipfile(path), f"invalid jar {path.name}")
    return path


def _cp(path):
    text = path.read_text(encoding="utf-8-sig").strip()
    rows = text.split(os.pathsep)
    _need(
        text and all(row and not any(c in row for c in '\r\n"*?') for row in rows),
        f"malformed {path.name}",
    )
    files = [Path(a) for a in rows]
    _need(
        all(p.is_absolute() and p.suffix.lower() == ".jar" for p in files)
        and len(files) == len(set(files)),
        f"invalid or duplicate entry in {path.name}",
    )
    return files


def _locations(game_root, instance):
    base = ROOT.parent
    selected = game_root or _setting("GAME_ROOT")
    hint = None
    try:
        for jar in _cp(base / "tools/build" / f"{VERSION}.cp"):
            if jar.parts[-3:] == ("versions", VERSION, VERSION + ".jar"):
                hint = jar.parents[2]
                break
    except _BAD:
        pass
    if selected:
        root = Path(selected).expanduser()
    else:
        roots = [hint, base]
        if os.getenv("APPDATA"):
            roots.append(Path(os.environ["APPDATA"]) / ".minecraft")
        roots.extend(
            [
                Path.home() / ".minecraft",
                Path.home() / "Library/Application Support/minecraft",
            ]
        )
        root = next(
            (
                p
                for p in roots
                if p and (p / "versions" / VERSION / (VERSION + ".json")).is_file()
            ),
            None,
        )
    selected_instance = instance or _setting("INSTANCE")
    if selected_instance:
        target = Path(selected_instance).expanduser()
    elif (base / ("game-" + VERSION)).is_dir() and (
        not selected or (hint and hint.resolve() == root.resolve())
    ):
        target = base / ("game-" + VERSION)
    else:
        target = root
    return (root.resolve() if root else None, target.resolve() if target else None)


def _allowed(entry):
    rules = entry.get("rules")
    if rules is None:
        return True
    allowed = False
    for rule in rules:
        osrule = rule.get("os", {})
        if osrule.get("name", SYSTEM) != SYSTEM:
            continue
        if osrule.get("arch"):
            arch = platform.machine().lower()
            aliases = {"amd64": "x86_64", "arm64": "aarch64"}
            if osrule["arch"].lower() not in (arch, aliases.get(arch, arch)):
                continue
        if osrule.get("version"):
            _need(len(osrule["version"]) <= 128, "unsupported OS version rule")
            if not re.search(osrule["version"], platform.version()):
                continue
        if any(rule.get("features", {}).values()):
            continue
        _need(rule["action"] in ("allow", "disallow"), "unknown local library rule")
        allowed = rule["action"] == "allow"
    return allowed


def _artifact(entry):
    coord = entry["name"]
    fields = coord.removesuffix("@jar").split(":")
    _need(
        len(fields) in (3, 4)
        and all(
            re.fullmatch(r"[A-Za-z0-9_+.~-]+", s) and s not in (".", "..")
            for s in fields
        ),
        "unsafe library coordinate",
    )
    group, artifact, ver, *extra = fields
    fallback = "/".join(
        [
            group.replace(".", "/"),
            artifact,
            ver,
            "-".join([artifact, ver, *extra]) + ".jar",
        ]
    )
    metadata = entry.get("downloads", {}).get("artifact", entry)
    rel = metadata.get("path", fallback)
    _need(rel.endswith(".jar"), "library is not a local JAR")
    return (group, artifact, *extra), rel, metadata


def _member(z, name, limit):
    matches = [i for i in z.infolist() if i.filename == name]
    _need(
        len(matches) == 1 and 0 < matches[0].file_size <= limit,
        f"missing, ambiguous or oversize JAR entry {name}",
    )
    return z.read(matches[0])


def _loader(root, version=VERSION):
    expected = f"net.fabricmc:fabric-loader:{LOADER}"
    jar = _under(root / "libraries", _artifact({"name": expected})[1])
    _need(jar.is_file(), f"Fabric Loader {LOADER} is not installed")
    with zipfile.ZipFile(jar) as z:
        mod = _json(_member(z, "fabric.mod.json", 2**20))
        _need(
            mod["id"] == "fabricloader"
            and mod["version"] == LOADER
            and MAIN.replace(".", "/") + ".class" in z.namelist()
            and "net/fabricmc/api/ClientModInitializer.class" in z.namelist(),
            f"wrong Fabric Loader, expected {LOADER}",
        )
        profile_id = f"fabric-loader-{LOADER}-{version}"
        profile = _under(root, f"versions/{profile_id}/{profile_id}.json")
        if profile.is_file():
            m = _json(profile.read_bytes())
            _need(
                m["id"] == profile_id
                and m["inheritsFrom"] == version
                and m["mainClass"] == MAIN,
                "Fabric profile has the wrong game, loader or main class",
            )
            libs = m["libraries"]
        else:
            # Local installers can leave a complete Fabric installation
            # without an inherited launcher profile. The Loader carries its
            # own exact dependency coordinates. Never guess newer versions.
            meta = _json(_member(z, "fabric-installer.json", 2**20))
            libs = [
                *meta["libraries"]["common"],
                *meta["libraries"].get("client", []),
                {"name": expected},
            ]
    loaders = [
        v["name"] for v in libs if v["name"].startswith("net.fabricmc:fabric-loader:")
    ]
    _need(
        loaders == [expected], "Fabric classpath must have exactly the selected loader"
    )
    return jar, libs


def _game(root, *, version=VERSION, fabric_root=None):
    _need(root is not None and root.is_dir(), "game root not found, pass --game-root")
    path = _under(root, f"versions/{version}/{version}.json")
    _need(
        path.is_file(), f"missing versions/{version}/{version}.json, check --game-root"
    )
    meta = _json(path.read_bytes())
    _need(
        meta["id"] == version
        and meta.get("javaVersion", {}).get("majorVersion", 25) == 25,
        "unexpected Java Edition version metadata",
    )
    client = _under(root, f"versions/{version}/{version}.jar")
    _checked(client, meta.get("downloads", {}).get("client", {}))
    with zipfile.ZipFile(client) as z:
        _need(
            _json(_member(z, "version.json", 2**20))["id"] == version
            and "net/minecraft/client/Minecraft.class" in z.namelist(),
            "wrong Minecraft client JAR",
        )
    fabric_root = fabric_root or root
    loader, overlay = _loader(fabric_root, version)
    libs = {}
    entries = [(fabric_root, entry) for entry in reversed(overlay)]
    entries.extend((root, entry) for entry in meta["libraries"])
    for base, entry in entries:
        if not _allowed(entry):
            continue
        key, rel, detail = _artifact(entry)
        if key in libs:
            continue
        libs[key] = _checked(_under(base / "libraries", rel), detail)
    _need(
        libs.get(("net.fabricmc", "fabric-loader")) == loader,
        "mismatched Fabric loader JAR",
    )
    mixin = libs.get(("net.fabricmc", "sponge-mixin"))
    _need(mixin, "missing Sponge Mixin library")
    with zipfile.ZipFile(mixin) as z:
        _need(
            "org/spongepowered/asm/mixin/Mixin.class" in z.namelist(),
            "bad Sponge Mixin JAR",
        )
    jars = [loader, *[p for p in libs.values() if p != loader], client]
    _need(len(jars) == len(set(jars)), "duplicate runtime library paths")
    index = meta["assetIndex"]
    idx = index["id"]
    _need(
        isinstance(idx, str)
        and re.fullmatch(r"[A-Za-z0-9_.-]+", idx)
        and idx not in (".", ".."),
        "invalid asset index name",
    )
    asset_file = _checked(_under(root, "assets/indexes/" + idx + ".json"), index)
    assets = _json(asset_file.read_bytes())["objects"]
    _need(assets, "empty asset index")
    missing = 0
    folders = {}
    for obj in assets.values():
        h = obj["hash"]
        _need(
            re.fullmatch(r"[a-f0-9]{40}", h) and type(obj["size"]) is int,
            "invalid local asset record",
        )
        if h[:2] not in folders:
            folders[h[:2]] = _under(root, "assets/objects/" + h[:2])
        f = folders[h[:2]] / h
        try:
            if f.stat().st_size != obj["size"]:
                missing += 1
        except FileNotFoundError:
            missing += 1
    _need(not missing, f"{missing} missing or wrong-size assets for index {idx}")
    return jars, {
        "game_root": str(root),
        "assets": str(root / "assets"),
        "asset_index": idx,
        "asset_objects": len(assets),
        "client_jar": str(client),
        "loader_jar": str(loader),
    }


def _compatible(spec, installed):
    """Evaluate numeric versions and the ranges used by Fabric API's local metadata."""
    if isinstance(spec, list):
        return any(_compatible(s, installed) for s in spec)
    if spec in (None, "*"):
        return True
    actual = tuple(map(int, installed.split(".")))
    for term in spec.replace(",", " ").split():
        match = re.fullmatch(
            r"(>=|<=|>|<|~|\^|=)?([0-9]+(?:\.[0-9]+)*)(?:-|\.[xX*])?", term
        )
        if not match:
            return False
        op, version = match.groups()
        expected = tuple(map(int, version.split(".")))
        n = max(len(actual), len(expected))
        left, right = (
            actual + (0,) * (n - len(actual)),
            expected + (0,) * (n - len(expected)),
        )
        if op == "~":
            ok = left >= right and (
                left[0] == right[0] if len(expected) == 1 else left[:2] == right[:2]
            )
        elif op == "^":
            i = next((i for i, k in enumerate(expected) if k), len(expected) - 1)
            ok = left >= right and left[: i + 1] == right[: i + 1]
        elif term.endswith(("x", "X", "*")):
            ok = actual[: len(expected)] == expected
        else:
            ok = {
                None: left == right,
                "=": left == right,
                ">=": left >= right,
                "<=": left <= right,
                ">": left > right,
                "<": left < right,
            }[op]
        if not ok:
            return False
    return bool(spec.strip())


def _api(instance, selected):
    _need(instance and instance.is_dir(), "instance not found, pass --instance")
    paths = (
        [Path(selected).expanduser().resolve()]
        if selected
        else sorted((instance / "mods").glob("fabric-api-*.jar"))
    )
    good = []
    failures = []
    for p in paths:
        try:
            _need(
                p.is_file() and p.suffix.lower() == ".jar", "Fabric API jar not found"
            )
            with zipfile.ZipFile(p) as z:
                mod = _json(_member(z, "fabric.mod.json", 2**20))
                deps = mod.get("depends", {})
                _need(
                    mod["id"] == "fabric-api"
                    and (
                        mod["version"].endswith("+" + VERSION)
                        or deps.get("minecraft") in (VERSION, "~" + VERSION + "-")
                    )
                    and all(
                        _compatible(deps.get(k), v)
                        for k, v in [
                            ("minecraft", VERSION),
                            ("fabricloader", LOADER),
                            ("java", "25"),
                        ]
                    ),
                    f"incompatible Fabric API for {VERSION}, loader {LOADER} and JDK 25",
                )
                modules = {}
                classes = set()
                entries = mod["jars"]
                _need(0 < len(entries) <= 512, "bad Fabric API module count")
                total = 0
                for e in entries:
                    key = e["file"]
                    _need(
                        re.fullmatch(r"META-INF/jars/[a-zA-Z0-9_+.~-]+\.jar", key)
                        and key.casefold() not in {k.casefold() for k in modules},
                        "unsafe or duplicate Fabric API module",
                    )
                    blob = _member(z, key, 32 * 2**20)
                    total += len(blob)
                    _need(
                        total <= 128 * 2**20,
                        "oversize embedded Fabric API dependencies",
                    )
                    with zipfile.ZipFile(io.BytesIO(blob)) as sub:
                        classes.update(_API_CLASSES.intersection(sub.namelist()))
                    modules[key] = blob
                _need(
                    classes == _API_CLASSES,
                    "Fabric API is missing required lifecycle classes",
                )
                good.append((p.resolve(), mod["version"], modules))
        except _BAD as exc:
            failures.append(f"{p.name} ({exc})")
    _need(
        good,
        "no matching Fabric API in instance/mods, pass --fabric-api. "
        + " ".join(failures[:3]),
    )
    _need(
        len(good) == 1,
        "multiple compatible Fabric APIs, pass --fabric-api to select one",
    )
    return good[0]


def _jdks(root, java_home):
    explicit = java_home or _setting("JAVA_HOME")
    if explicit:
        yield Path(explicit).expanduser()
        return
    if os.getenv("JAVA_HOME"):
        yield Path(os.environ["JAVA_HOME"]).expanduser()
    javac = shutil.which("javac")
    if javac:
        yield Path(javac).resolve().parent.parent
    runtimes = []
    if os.getenv("LOCALAPPDATA"):
        local = Path(os.environ["LOCALAPPDATA"])
        runtimes.append(
            local
            / "Packages/Microsoft.4297127D64EC6_8wekyb3d8bbwe/LocalCache/Local/runtime"
        )
    if root:
        runtimes.append(root / "runtime")
    for base in runtimes:
        for arch in ("windows-x64", "windows-arm64", "linux", "mac-os", "mac-os-arm64"):
            sub = base / "java-runtime-epsilon" / arch / "java-runtime-epsilon"
            yield sub / "jre.bundle/Contents/Home" if arch.startswith("mac") else sub
    if os.getenv("ProgramFiles"):
        for vendor in ("Java", "Eclipse Adoptium", "Microsoft"):
            location = Path(os.environ["ProgramFiles"]) / vendor
            yield from sorted(location.glob("jdk-25*"), reverse=True)
    if SYSTEM == "linux":
        yield from Path("/usr/lib/jvm").glob("java-25*")


def _jdk(root, java_home):
    for home in _jdks(root, java_home):
        release = home / "release"
        if not release.is_file():
            continue
        match = re.search(
            r'(?m)^JAVA_VERSION="(25(?:[.+-][^"\n]+)?)"',
            release.read_text(encoding="utf8"),
        )
        if not match:
            continue
        paths = {
            name: home / "bin" / (name + (".exe" if _WINDOWS else ""))
            for name in ("java", "javac", "jar", "javaw")
        }
        if not _WINDOWS:
            paths["javaw"] = paths["java"]
        if not all(p.is_file() and os.access(p, os.X_OK) for p in paths.values()):
            continue
        return {
            "java_home": str(home.resolve()),
            "java_version": match[1],
            **{k: str(p.resolve()) for k, p in paths.items()},
        }
    raise ValueError(
        "JDK 25 with javac, jar and Java runtime not found, pass --java-home"
    )


def _command(cmd, *, stdin=b""):
    proc = subprocess.run(
        cmd,
        input=stdin,
        capture_output=True,
        timeout=25,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    _need(
        proc.returncode == 0,
        f"{Path(cmd[0]).name} probe failed with exit {proc.returncode}",
    )
    return (
        (proc.stdout + proc.stderr).decode("utf8", "replace").replace("\0", "").strip()
    )


def shell_path():
    """Resolve the same PowerShell for a CLI, a GUI and a desktop shortcut.

    Explorer can have a much shorter PATH than the shell used for prepare.
    Only reuse a local executable from a matching prepared installation.
    """
    explicit = _setting("PWSH")
    if explicit:
        path = Path(explicit).expanduser()
        _need(path.is_absolute() and path.is_file(), "MINECHIP_PWSH must name an absolute executable")
        return str(path.resolve())
    exe = shutil.which("pwsh")
    if exe:
        return str(Path(exe).resolve())
    try:
        path = Path(load()["pwsh"])
        if (path.is_absolute() and path.name.lower() in ("pwsh", "pwsh.exe")
                and path.resolve() == path and not path.is_relative_to(ROOT)):
            return str(path)
    except _BAD:
        pass
    raise ValueError("PowerShell 7+ missing. Put pwsh on PATH or set MINECHIP_PWSH and run prepare")


def lab_command():
    """Use this Python even when a venv was launched without activation."""
    return [shell_path(), "-NoProfile", "-File", str(LAB / "run.ps1"),
            "-Workspace", str(ROOT), "-PythonExe", sys.executable]


def _powershell():
    exe = shell_path()
    version = _command(
        [
            exe,
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$PSVersionTable.PSVersion.ToString()",
        ]
    )
    _need(
        re.match(r"^\d+\.", version) and int(version.split(".")[0]) >= 7,
        "PowerShell 7 or later required",
    )
    return {"pwsh": str(Path(exe).resolve()), "pwsh_version": version}


def _yosys():
    exe = shutil.which("yosys")
    _need(exe, "yosys not found on PATH")
    match = re.search(r"\bYosys\s+([^\s]+)", _command([exe, "-V"]))
    _need(match, "cannot identify yosys -V output")
    return {"yosys": str(Path(exe).resolve()), "yosys_version": match[1]}


def _cpp():
    from ..synth.toolchain import compiler_command, bundled_helper

    try:
        if bundled_helper("compact"):
            return {"compiler": ["MineChip Desktop"], "standard": "C++17", "via_wsl": False}
        args = compiler_command()
    except OSError as exc:
        raise ValueError(str(exc)) from exc
    source = b"#include <optional>\nstatic_assert(__cplusplus>=201703L);\nint main(){std::optional<int> x=1;return *x;}\n"
    _command([*args, "-x", "c++", "-std=c++17", "-fsyntax-only", "-"], stdin=source)
    return {"compiler": args, "standard": "C++17", "via_wsl": len(args) > 1}


def _python():
    required = {
        "pyslang": ("pyslang", "==12.3.0"),
        "nbtlib": ("nbtlib", "==2.0.4"),
        "numpy": ("numpy", ""),
        "lz4": ("lz4", ">=4.3"),
        "xxhash": ("xxhash", ">=3.4"),
        "z3-solver": ("z3", ">=4.12"),
        "pytest": ("pytest", ">=8"),
    }

    def version(s):
        m = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.dev(\d+))?", s)
        return (
            tuple(
                int(k or default)
                for k, default in zip(m.groups(), (0, 0, 0, 10**9), strict=True)
            )
            if m
            else ()
        )

    result = {}
    for dist, (module, rule) in required.items():
        actual = None
        try:
            actual = importlib.metadata.version(dist)
            ok = importlib.util.find_spec(module) is not None
            if rule.startswith("=="):
                ok = ok and actual == rule[2:]
            if rule.startswith(">="):
                ok = ok and version(actual) >= version(rule[2:])
        except (ImportError, ValueError, OSError):
            ok = False
        result[dist] = {"version": actual, "required": rule or "installed", "ok": ok}
    return result


@dataclass
class _Plan:
    config: dict
    client: list[Path]
    modules: dict[str, bytes]
    local: list[Path]
    errors: dict


def _plan(
    *, game_root=None, instance=None, java_home=None, fabric_api=None, rebuild=False
):
    # A standalone checkout can be probed again after an explicit prepare.
    # Do not let an old instance override a newly selected game installation.
    if not (game_root or _setting("GAME_ROOT")):
        try:
            previous = _config()
        except _BAD:
            previous = {}
        if previous:
            game_root = previous.get("game_root")
            if not (instance or _setting("INSTANCE")):
                instance = previous.get("instance")
                if not (fabric_api or _setting("FABRIC_API")):
                    selected = previous.get("fabric_api")
                    if selected and Path(selected).is_file():
                        fabric_api = selected
            if not (
                java_home
                or _setting("JAVA_HOME")
                or os.getenv("JAVA_HOME")
            ):
                java_home = previous.get("java_home")
    root, target = _locations(game_root, instance)
    cfg = {
        "format": FORMAT,
        "version": VERSION,
        "version_id": PROFILE,
        "loader": LOADER,
        "main_class": MAIN,
    }
    errors = {}
    client = []
    local = []
    modules = {}
    try:
        client, game = _game(root)
        cfg.update(game)
    except _BAD as exc:
        errors["minecraft"] = str(exc)
    try:
        api, version, modules = _api(
            target, fabric_api or _setting("FABRIC_API")
        )
        cfg.update(
            instance=str(target),
            saves=str(target / "saves"),
            fabric_api=str(api),
            fabric_api_version=version,
            fabric_api_sha256=_hash(api),
        )
    except _BAD as exc:
        errors["fabric_api"] = str(exc)
    try:
        cfg.update(_jdk(root, java_home))
    except _BAD as exc:
        errors["java"] = str(exc)
    try:
        cfg.update(_powershell())
    except _BAD as exc:
        errors["pwsh"] = str(exc)
    # A cache can be reused only if it is exactly the classpath computed
    # from this installation, including byte-identical nested API modules.
    cfg["source"] = "libraries"
    if not errors and not rebuild:
        cache = ROOT.parent / "tools/build"
        try:
            run = _cp(cache / (VERSION + ".cp"))
            full = _cp(cache / "full.cp")
            expected = [_under(cache / "api", k) for k in modules]
            if (
                client == run
                and full == run + expected
                and all(
                    f.is_file()
                    and f.stat().st_size == len(blob)
                    and f.read_bytes() == blob
                    for f, blob in zip(expected, modules.values(), strict=True)
                )
            ):
                local = expected
                cfg["source"] = "workspace"
        except _BAD:
            pass
    cfg.update(
        client_entries=len(client),
        full_entries=len(client) + len(modules),
        api_modules=len(modules),
        status="INCOMPLETE" if errors else "READY",
    )
    return _Plan(cfg, client, modules, local, errors)


def doctor(*, native=False, **options):
    """Return readiness diagnostics, including optional tools. Never write caches."""
    plan = _plan(**options)
    packages = _python()
    if native:
        packages = {k: v for k, v in packages.items() if k not in ("pyslang", "z3-solver")}
    errors = dict(plan.errors)
    tools = {}
    if sys.version_info[:2] < (3, 11):  # noqa: UP036 - diagnose an older interpreter
        errors["python"] = "Python 3.11+ required"
    for name, entry in packages.items():
        if not entry["ok"] and name != "pytest":
            errors[name] = f"{name} {entry['required']} required"
    checks = (("cpp", _cpp),) if native else (("yosys", _yosys), ("cpp", _cpp))
    for label, test in checks:
        try:
            tools.update(test())
        except _BAD as exc:
            errors[label] = str(exc)
    return {
        "format": "rededa/doctor-1",
        "status": "INCOMPLETE" if errors else "READY",
        "lab": plan.config,
        "python": platform.python_version(),
        "packages": packages,
        "tools": tools,
        "optional": {"iverilog": shutil.which("iverilog"), "vvp": shutil.which("vvp")},
        "errors": errors,
    }


def _runtime_dir():
    return ROOT / "build" / "runtime"


def _safe_folder(path):
    _need(
        path.resolve() == path.absolute() and path.is_relative_to(ROOT),
        f"runtime directory must stay in the current project: {path.name}",
    )
    path.mkdir(parents=True, exist_ok=True)
    _need(path.resolve() == path.absolute(), "runtime directory was redirected")


def _write(path, blob):
    """Nothing is written until the complete runtime has been validated."""
    _safe_folder(path.parent)
    _need(
        not path.is_symlink() and path.resolve() == path.absolute(),
        "unexpected link in runtime output",
    )
    if (
        path.is_file()
        and path.stat().st_size == len(blob)
        and path.read_bytes() == blob
    ):
        return
    with tempfile.NamedTemporaryFile(
        prefix=".prepare-", dir=path.parent, delete=False
    ) as f:
        tmp = Path(f.name)
        f.write(blob)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _encode_cp(paths):
    _need(
        paths
        and all(
            p.is_absolute()
            and not any(c in str(p) for c in (os.pathsep, "\r", "\n", '"'))
            for p in paths
        ),
        "classpath paths cannot contain quotes, newlines or the classpath separator",
    )
    return (os.pathsep.join(map(str, paths)) + "\n").encode("utf8")


def prepare(**options):
    """Construct build/runtime only from local files, with the manifest committed last."""
    plan = _plan(**options)
    if plan.errors:
        raise ValueError(" | ".join(f"{k}: {v}" for k, v in plan.errors.items()))
    cfg = plan.config.copy()
    folder = _runtime_dir()
    api_dir = folder / "api" / cfg["fabric_api_sha256"]
    modules = plan.local or [api_dir / Path(k).name for k in plan.modules]
    client = _encode_cp(plan.client)
    full = _encode_cp([*plan.client, *modules])
    cfg.update(
        client_cp=str(folder / (VERSION + ".cp")),
        full_cp=str(folder / "full.cp"),
        client_cp_sha256=hashlib.sha256(client).hexdigest(),
        full_cp_sha256=hashlib.sha256(full).hexdigest(),
    )
    if not plan.local:
        for path, data in zip(modules, plan.modules.values(), strict=True):
            _write(path, data)
    _write(Path(cfg["client_cp"]), client)
    _write(Path(cfg["full_cp"]), full)
    _write(
        folder / "runtime.json",
        (json.dumps(cfg, indent=2, ensure_ascii=False) + "\n").encode("utf8"),
    )
    return cfg


def _config():
    folder = _runtime_dir()
    path = folder / "runtime.json"
    _need(path.resolve() == path.absolute(), "unexpected link in runtime configuration")
    cfg = _json(path.read_bytes())
    _need(
        isinstance(cfg, dict)
        and cfg.get("format") == FORMAT
        and cfg.get("status") == "READY"
        and cfg.get("version") == VERSION
        and cfg.get("version_id") == PROFILE
        and cfg.get("loader") == LOADER,
        "stale runtime configuration, run python -m minechip prepare",
    )
    instance = Path(cfg["instance"])
    _need(
        instance.is_absolute()
        and instance.resolve() == instance
        and instance.is_dir()
        and Path(cfg["saves"]) == instance / "saves"
        and (instance / "saves").resolve() == instance / "saves",
        "invalid or redirected runtime instance",
    )
    return cfg


def load():
    """Read the prepared configuration and reject stale or moved local classpaths."""
    try:
        cfg = _config()
        cp = {}
        for field, name in [("client_cp", VERSION + ".cp"), ("full_cp", "full.cp")]:
            path = _runtime_dir() / name
            _need(
                Path(cfg[field]) == path
                and path.resolve() == path
                and path.is_file()
                and _hash(path) == cfg[field + "_sha256"],
                f"{name} changed or moved, run prepare",
            )
            cp[field] = _cp(path)
        _need(
            len(cp["client_cp"]) == cfg["client_entries"]
            and len(cp["full_cp"]) == cfg["full_entries"]
            and cp["full_cp"][: cfg["client_entries"]] == cp["client_cp"]
            and all(p.is_file() for p in cp["full_cp"]),
            "incomplete Java classpath, run prepare",
        )
        _need(
            all(
                Path(cfg[k]).is_file()
                for k in ("java", "javaw", "javac", "jar", "pwsh", "fabric_api")
            )
            and _hash(Path(cfg["fabric_api"])) == cfg["fabric_api_sha256"],
            "runtime tools changed, run prepare",
        )
        _need(
            str(cp["client_cp"][0]) == cfg["loader_jar"]
            and str(cp["client_cp"][-1]) == cfg["client_jar"]
            and (
                Path(cfg["assets"]) / "indexes" / (cfg["asset_index"] + ".json")
            ).is_file(),
            "game or asset index changed, run prepare",
        )
        _, _, modules = _api(Path(cfg["instance"]), cfg["fabric_api"])
        extra = cp["full_cp"][cfg["client_entries"] :]
        _need(
            len(extra) == cfg["api_modules"] == len(modules)
            and all(
                path.name == Path(key).name
                and path.stat().st_size == len(data)
                and path.read_bytes() == data
                for path, (key, data) in zip(extra, modules.items(), strict=True)
            ),
            "compile-time Fabric API dependencies changed, run prepare",
        )
        return cfg
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("malformed runtime configuration, run prepare") from exc


def saves():
    """Return the installation target without probing binaries or creating directories."""
    if (_runtime_dir() / "runtime.json").is_file():
        try:
            return Path(_config()["saves"])
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError("invalid runtime save target") from exc
    root = _setting("INSTANCE")
    return (
        Path(root).expanduser().resolve() if root else ROOT.parent / ("game-" + VERSION)
    ) / "saves"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("doctor", "prepare"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--native", dest="native", action="store_true", default=True,
                      help="check MineChip HDL and RedProof (default)")
    mode.add_argument("--comparison", dest="native", action="store_false",
                      help="also require the Slang, Yosys and Z3 comparison environment")
    parser.add_argument(
        "--game-root",
        type=Path,
        help="folder containing versions, libraries and assets",
    )
    parser.add_argument(
        "--instance", type=Path, help="folder containing mods and saves"
    )
    parser.add_argument(
        "--java-home", type=Path, help="JDK 25 home, containing bin and release"
    )
    parser.add_argument(
        "--fabric-api", type=Path, help="select one local Fabric API jar"
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="ignore cached classpaths and unpack local Fabric API in build/runtime",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print structured local diagnostics (includes paths)",
    )
    options = vars(parser.parse_args(argv))
    operation = options.pop("operation")
    structured = options.pop("json")
    native = options.pop("native")
    if operation == "doctor" and native:
        options["native"] = True
    try:
        result = (doctor if operation == "doctor" else prepare)(**options)
    except _BAD as exc:
        result = {"status": "INCOMPLETE", "errors": {"runtime": str(exc)}}
    if structured:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        lab = result.get("lab", result)
        print(f"{operation}: {result['status']}")
        if lab.get("status") == "READY":
            print(
                f"Java Edition {VERSION} | Loader {LOADER} | API {lab['fabric_api_version']} | "
                f"JDK {lab['java_version']} | pwsh {lab['pwsh_version']}"
            )
            print(
                f"Classpath {lab['source']} | {lab['client_entries']} runtime + {lab['api_modules']} compile modules"
            )
        if operation == "doctor" and "tools" in result:
            engine = "MineChip HDL + RedProof" if native else "Yosys " + result["tools"].get("yosys_version", "missing")
            print(
                f"Python {result['python']} | {engine} | "
                f"{result['tools'].get('standard', 'C++ unavailable')}"
            )
            print(
                " | ".join(
                    f"{k} {v['version'] or 'missing'}"
                    for k, v in result["packages"].items()
                )
            )
        if operation == "prepare" and result["status"] == "READY":
            print("Ready at build/runtime/runtime.json")
        for key, message in result.get("errors", {}).items():
            print(f"  {key}: {message}")
    return int(result["status"] != "READY")


if __name__ == "__main__":
    raise SystemExit(main())
