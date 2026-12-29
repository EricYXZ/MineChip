"""Publish a portable, self-contained Windows x64 MineChip directory and deterministic ZIP.

The build consumes a self-contained WPF publish folder, the verified CPython
tree from desktop_runtime.py, and the two compiled routers plus their notices.
Use --no-board only for development. The publisher never runs the application,
touches a game instance, or modifies the inputs. Run --verify on the output.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo

if __package__:
    from . import desktop_runtime
else:
    import desktop_runtime

ROOT = Path(__file__).resolve().parents[1]
INDEX = "MineChip.package.json"
FORMAT = "minechip/windows-x64-1"
ROUTERS = ("channel", "compact")
# Original Ubuntu gcc-mingw-w64-base 13.2.0-6ubuntu1+26.1 and
# mingw-w64-x86-64-dev 13.0.0-2ubuntu1 dpkg copyright files. The former
# contains the complete GCC Runtime Library Exception v3.1 text.
CROSS_NOTICES = {
    "gcc-mingw-w64-base-copyright.txt": "a481f772f7a53335f13b32c6c54eb1c8577ce97704edd3757ab7ed4287a8e96a",
    "mingw-w64-x86-64-dev-copyright.txt": "43270e85280a76674fc840781d9863289b1565463d41696dabf61131a87ce710",
    "GPL-3.txt": "3972dc9744f6499f0f9b2dbf76696f2ae7ad8af9b23dde66d6af86c9dfb36986",
    "LGPL-3.txt": "e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118",
}
DOTNET = ("Microsoft.NETCore.App", "Microsoft.WindowsDesktop.App")
SAMPLES = {"vex_flash8": "flash8", "vex_snake": "snake"}
CONTROL_TRACE = {"vex_flash8": "program_pins.csv", "vex_snake": "controller.csv"}
EXAMPLE_CODE = {
    "long_input.csv",
    "clocked/board-run.json",
    "source_binding.py",
    "board/generate.py",
    "frontend/qualify.py",
    "frontend/serv_trace/generate.py",
    "frontend/evidence/serv-source.json",
    "serv/LICENSE",
    "vexriscv/upstream/LICENSE.VexRiscv",
    "vexriscv/upstream/LICENSE.LiteX",
    "vexriscv/evidence/icarus.txt",
    *(f"falling/{s}.py" for s in ("generate", "native8", "well8", "build", "build8", "measure")),
    *(f"vexriscv/{s}.py" for s in ("prepare", "observe", "generate", "evidence", "chip")),
    *(
        f"vexrom/{s}.py"
        for s in (
            "__init__",
            "assembler",
            "socket",
            "source",
            "flash_chip",
            "flash_trace",
            "observe",
            "generate",
            "multilevel",
            "memory_bench",
        )
    ),
}
BOARD_EXTRAS = set(
    """
    audit.json candidates.json clock-audit.json clock-hold.csv clock-skew.csv closure.json
    fab_status.json frame-audit.json initial.csv osc-activity.csv osc-status.json pin-audit.json
    readback.txt report.json rom-reads.csv run-trace.csv showcase.json
    signoff.json views.json exports/implementation.json
""".split()
)
for phase in ("placed", "reloaded"):
    BOARD_EXTRAS.add(phase + ".csv")
    BOARD_EXTRAS.add(phase + "_status.json")
    BOARD_EXTRAS.update(
        f"{phase}_{name}.csv" for name in ("activity", "events", "initial", "states", "timing")
    )

LOCAL = re.compile(
    rb"(?i)(?:[a-z]:[\\/]+(?:users|project|program files)[\\/]|"
    rb"file://[/\\]*(?:[a-z]:|users[/\\])|/(?:home|mnt/[a-z]|users)/[^/]+/)"
)
NAME = re.compile(r"[A-Za-z0-9_+.~-]+")
BINARY = {".dll", ".pyd", ".exe", ".zip", ".nbt", ".litematic", ".bin", ".ico"}


def require(ok, message):
    if not ok:
        raise ValueError("desktop package: " + message)


def _linked(file):
    return file.is_symlink() or getattr(file, "is_junction", lambda: False)()


def _file(root, relative):
    """Paths provided by a deps/bindings file must stay in their source directory."""
    require(isinstance(relative, str) and relative and not _linked(root), "invalid source root")
    file = root
    for part in relative.split("/"):
        require(
            NAME.fullmatch(part) and not part.startswith(".") and not part.endswith("."),
            "invalid package member: " + relative,
        )
        file = file / part
        require(not _linked(file), "linked member: " + relative)
    require(file.is_file(), "missing file: " + relative)
    return file


def _read(file):
    require(file.stat().st_size < 16 * 1024**2, "oversized metadata: " + file.name)
    return json.loads(file.read_bytes())


def _sha(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _payload(data):
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf8")


def _windows_x64(file):
    with file.open("rb") as f:
        header = f.read(64)
        require(header[:2] == b"MZ", "not a Windows executable: " + file.name)
        f.seek(int.from_bytes(header[60:64], "little"))
        require(f.read(6) == b"PE\0\0\x64\x86", "expected x64 executable: " + file.name)


def _host(app):
    """Use the actual published runtime graph and its satellite assemblies."""
    runtime = _read(_file(app, "MineChip.runtimeconfig.json"))["runtimeOptions"]
    frameworks = {f["name"]: f["version"] for f in runtime.get("includedFrameworks", [])}
    require(
        runtime["tfm"] == "net8.0"
        and set(frameworks) == set(DOTNET)
        and all(re.fullmatch(r"8\.0\.\d+", s) for s in frameworks.values()),
        "use a self-contained .NET 8 WPF publish",
    )
    deps = _read(_file(app, "MineChip.deps.json"))
    target = deps["runtimeTarget"]["name"]
    require(target.endswith("/win-x64"), "wrong runtime target")
    libraries = deps["targets"][target]
    names = {"MineChip.exe", "MineChip.runtimeconfig.json", "MineChip.deps.json"}
    for framework, version in frameworks.items():
        package = f"runtimepack.{framework}.Runtime.win-x64/{version}"
        require(package in libraries, "missing .NET runtime pack: " + framework)
        for section in ("runtime", "native"):
            for filename in libraries[package].get(section, {}):
                require(
                    filename == "createdump.exe" or re.fullmatch(r"[\w.-]+\.dll", filename),
                    "unexpected .NET dependency: " + filename,
                )
                names.add(filename)
    apps = [lib for key, lib in libraries.items() if key.startswith("MineChip/")]
    require(
        len(libraries) == 3 and len(apps) == 1 and set(apps[0]["runtime"]) == {"MineChip.dll"},
        "unexpected desktop dependencies",
    )
    names.add("MineChip.dll")
    require(
        {"PresentationFramework.dll", "coreclr.dll", "hostfxr.dll", "hostpolicy.dll"} <= names,
        "incomplete desktop runtime",
    )
    for language in ("zh-Hans", "en"):
        for item in (app / language).glob("*.resources.dll"):
            if item.name.removesuffix(".resources.dll") + ".dll" in names:
                names.add(language + "/" + item.name)
    for name in ("MineChip.exe", "coreclr.dll"):
        _windows_x64(_file(app, name))
    return names, frameworks


def _sources():
    source = ROOT / "src"
    for package in ("minechip", "rededa"):
        for file in (source / package).glob("*.py"):
            if file.stem.isidentifier() and file.name not in {"studio.py", "catalog.py"}:
                yield file.relative_to(ROOT).as_posix()
    for pattern in (
        "minechip/pdk/*.json",
        "minechip/lab/*.py",
        "minechip/lab/run.ps1",
        "minechip/lab/flat.snbt",
        "minechip/lab/java/eda/**/*.java",
        "rededa/export/*.py",
        "rededa/verify/*.py",
        "rededa/synth/*.py",
        "rededa/pnr/*.py",
        "rededa/frontend/*.py",
        "rededa/native/channel.cpp",
        "rededa/native/compact.cpp",
    ):
        for file in source.glob(pattern):
            if file.name not in {"studio.py", "catalog.py"}:
                yield file.relative_to(ROOT).as_posix()
    examples = ROOT / "examples"
    for name in EXAMPLE_CODE:
        yield "examples/" + name
    for item in (examples / "snake").glob("*.py"):
        if item.stem.isidentifier() and item.stem not in {"replay", "kit", "film"}:
            yield "examples/snake/" + item.name
    for name in (
        "snake-machine.json", "firmware.json",
        "joystick.evidence.zip", "victory.evidence.zip", "cached.evidence.zip",
    ):
        if (examples / "snake/evidence" / name).is_file():
            yield "examples/snake/evidence/" + name
    for file in examples.rglob("*"):
        part = file.relative_to(examples)
        if any(p.startswith((".", "__")) or p in ("evidence", "web", "traces") for p in part.parts):
            continue
        if part.parent.as_posix() in ("snake", "pdk", "hex") and part.suffix == ".json":
            yield "examples/" + part.as_posix()
        elif part.name == "__init__.py" or (
            part.suffix in {".sv", ".svh", ".v", ".S", ".hex", ".mem", ".asm"}
            and not part.name.startswith("bench")
            and (
                len(part.parts) == 1
                or part.parts[0]
                in {
                    "clocked",
                    "hex",
                    "peripherals",
                    "links",
                    "macros",
                    "memory",
                    "processor",
                    "reference",
                    "serv",
                    "snake",
                    "vexriscv",
                    "vexrom",
                    "board",
                    "falling",
                }
            )
        ):
            yield "examples/" + part.as_posix()


def _board(folder):
    """Require a closed, open-ROM board. Packaging is not another hardware proof."""
    closure = _read(_file(folder, "closure.json"))
    top = closure.get("top")
    require(
        closure.get("status") == "CLOSED" and top in SAMPLES and closure["game"] == "PASS",
        "expected CLOSED vex_flash8 or vex_snake",
    )
    signature = _file(folder, "signoff.json")
    require(_sha(signature) == closure["signoff_sha256"], "signoff changed")
    signed = _read(signature)
    size = [16, 16] if top == "vex_snake" else [8, 16]
    require(
        signed["lamp_panel"]["status"] == "PASS" and signed["lamp_panel"]["size"] == size,
        f"wrong lamp panel for {top}",
    )
    require(
        signed["formal"]["status"] == "PROVED"
        and signed["program_rom"]["socket"]["status"] == "PROVED"
        and signed["program_rom"]["socket"]["free_instruction_bits"] == 32
        and all(closure.get(k) == v for k, v in signed.items() if k != "bindings"),
        "unverified instruction socket or inconsistent release",
    )
    bindings = signed["bindings"]
    require(
        {
            "input.sv",
            "layout.json",
            "physical.json",
            "program-rom.json",
            "firmware/program.hex",
            "route.json",
            "socket-formal/equivalence.json",
        }
        <= bindings.keys(),
        "incomplete signed bindings",
    )
    for name, signature in bindings.items():
        file = _file(folder, name)
        require(
            file.suffix
            in {
                ".json",
                ".sv",
                ".v",
                ".S",
                ".csv",
                ".trace",
                ".mcfunction",
                ".txt",
                ".hex",
                ".lst",
                ".bin",
            }
            and _sha(file) == signature,
            "changed or invalid board binding: " + name,
        )
    report = _read(_file(folder, "report.json"))
    require(
        report["top"] == top
        and report["game"]["status"] == "PASS"
        and not report["game"].get("save"),
        "use --no-install for a portable board",
    )
    boardzip = _file(folder, top + ".zip")
    require(_sha(boardzip) == closure["archive_sha256"], "changed world archive")
    with ZipFile(boardzip) as contents:
        entries = contents.infolist()
        require(
            len({info.filename.casefold() for info in entries}) == len(entries)
            and len({info.filename.partition("/")[0] for info in entries}) == 1
            and any(info.filename.endswith("/level.dat") for info in entries)
            and any(info.filename.endswith(".mca") for info in entries),
            "incomplete or duplicate world files",
        )
        for item in contents.infolist():
            require(
                re.fullmatch(
                    rf"MineChip-{top}(?:-[a-f0-9]+)?/(?:icon\.png|level\.dat|"
                    r"(?:dimensions/minecraft/\w+/)?data/minecraft/\w+\.dat|"
                    r"dimensions/minecraft/\w+/region/r\.-?\d+\.-?\d+\.mca)",
                    item.filename,
                )
                and item.external_attr >> 28 != 10,
                "unexpected world content",
            )
    export = _read(_file(folder, "exports/implementation.json"))
    require(
        export["status"] == "PASS"
        and export["top"] == top
        and export["source_layout_sha256"] == bindings["layout.json"]
        and export["ports"]["program_rom"]["program_sha256"] == bindings["firmware/program.hex"],
        "export belongs to another board",
    )
    selected = set(bindings) | BOARD_EXTRAS | {boardzip.name}
    # The compiler signs trace.csv. Also include the original input under its
    # board-specific name if the project retained that byte-identical copy.
    trace = CONTROL_TRACE[top]
    if (folder / trace).exists():
        require(_sha(_file(folder, trace)) == bindings.get("trace.csv"), "wrong control trace")
        selected.add(trace)
    for key, suffix in (("litematic", ".litematic"), ("nbt", ".nbt"), ("parts", "-structures.zip")):
        part = export["files"][key]
        require(
            part["name"] == top + suffix
            and part["sha256"] == _sha(_file(folder, "exports/" + part["name"])),
            "invalid " + key + " export",
        )
        selected.add("exports/" + part["name"])
    return top, selected, closure["archive_sha256"]


def _check_snake(board, code):
    """Keep the desktop logic and the 16×16 physical sample on the same RTL."""
    machine = _read(_file(code, "examples/snake/evidence/snake-machine.json"))
    signed = _read(_file(board, "signoff.json"))
    sources = {
        name: _sha(_file(code, "examples/snake/" + name))
        for name in ("board.sv", "profile.sv", "VexRiscv_snake.v")
    }
    require(
        machine["format"] == "minechip/snake-rtl-1"
        and machine["top"] == "vex_snake"
        and machine["width"] == machine["height"] == 16
        and len(machine["taps"]["led"]) == 256
        and machine["program_sha256"] == signed["bindings"]["firmware/program.hex"]
        and machine["sources"]
        == sources
        == {p["name"]: p["sha256"] for p in signed["phase"]["sources"]},
        "the desktop Snake circuit differs from the 16x16 physical sample",
    )


class _Stage:
    def __init__(self, root):
        self.root = root
        self.files = {}

    def put(self, name, source, *, expected=None, scan=False):
        require(
            name not in self.files
            and not {"web", "__pycache__"}.intersection(name.split("/"))
            and PurePosixPath(name).suffix.lower() not in {".html", ".pdb", ".pyc", ".log"},
            "unexpected distribution member: " + name,
        )
        target = self.root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        with target.open("xb") as out:
            if isinstance(source, bytes):
                out.write(source)
                digest.update(source)
            else:
                with source.open("rb") as f:
                    previous = b""
                    for chunk in iter(lambda: f.read(1024**2), b""):
                        if scan and source.suffix.lower() not in BINARY:
                            require(not LOCAL.search(previous + chunk), "local path in " + name)
                            previous = chunk[-96:]
                        out.write(chunk)
                        digest.update(chunk)
        signature = digest.hexdigest()
        require(expected is None or expected == signature, "unexpected checksum: " + name)
        self.files[name] = signature
        return signature


def _assemble(stage, app, python, routers, board, nuget):
    names, frameworks = _host(app)
    for name in sorted(names):
        stage.put(name, _file(app, name))
    for framework, version in frameworks.items():
        package = nuget / (framework.lower() + ".runtime.win-x64") / version
        windows = framework == "Microsoft.WindowsDesktop.App"
        for notice in ("LICENSE",) if windows else ("LICENSE.TXT", "THIRD-PARTY-NOTICES.TXT"):
            stage.put("licenses/" + framework + "-" + notice, _file(package, notice))
    for name in ("README.md", "NOTICE.txt"):
        source = name
        if (
            name == "README.md"
            and board is not None
            and (ROOT / "desktop" / "PORTABLE.md").is_file()
        ):
            source = "PORTABLE.md"
        if (ROOT / "desktop" / source).is_file():
            stage.put(name, _file(ROOT / "desktop", source), scan=True)
    stage.put(
        "licenses/MineChip-THIRD_PARTY_NOTICES.md", _file(ROOT, "THIRD_PARTY_NOTICES.md"), scan=True
    )
    if (ROOT/"src/minechip/web/MineChip-LICENSE.txt").is_file():
        stage.put("licenses/Fusion-Pixel-Font.txt",_file(ROOT,"src/minechip/web/MineChip-LICENSE.txt"))
    version = desktop_runtime.verify(python)
    for name, expected in {
        **version["files"],
        "runtime.json": _sha(_file(python, "runtime.json")),
    }.items():
        stage.put("runtime/python/" + name, _file(python, name), expected=expected)
    for name in sorted(set(_sources())):
        stage.put("runtime/Code/" + name, _file(ROOT, name), scan=True)
    info = {"format": "minechip/native-win-x64-1"}
    for name in ROUTERS:
        helper = _file(routers, name + ".exe")
        _windows_x64(helper)
        info[name] = dict(
            source=stage.files["runtime/Code/src/rededa/native/" + name + ".cpp"],
            binary=stage.put("runtime/routers/" + name + ".exe", helper),
        )
    stage.put("runtime/routers/routers.json", _payload(info))
    for name, expected in CROSS_NOTICES.items():
        stage.put(
            "runtime/routers/licenses/" + name,
            _file(routers, "licenses/" + name),
            expected=expected,
        )
    stage.put(
        "runtime/routers/NOTICE.txt",
        (
            "MineChip native C++17 interval routing and compaction helpers, Windows x64.\n"
            "Compiled with g++-mingw-w64-x86-64-posix 13.2.0-6ubuntu1+26.1 using static runtimes.\n"
            "GCC Runtime Library Exception version 3.1: licenses/gcc-mingw-w64-base-copyright.txt\n"
            "MinGW-w64 13.0.0-2ubuntu1 and winpthreads: licenses/mingw-w64-x86-64-dev-copyright.txt\n"
            "Router sources: ../Code/src/rededa/native/\n"
        ).encode("ascii"),
    )
    sample = None
    if board is not None:
        top, selected, world = _board(board)
        if top == "vex_snake":
            require(
                "runtime/Code/examples/snake/evidence/snake-machine.json" in stage.files,
                "the snake desktop trace has not been generated",
            )
        for name in sorted(selected):
            stage.put(f"samples/{SAMPLES[top]}/" + name, _file(board, name), scan=True)
        sample = dict(top=top, status="CLOSED", archive_sha256=world)
    return dict(
        format=FORMAT,
        app="MineChip.exe",
        python=version["python"],
        frameworks=frameworks,
        board=sample,
        files=dict(stage.files),
    )


def _audit(folder):
    record = _read(_file(folder, INDEX))
    require(
        record["format"] == FORMAT and record["app"] == "MineChip.exe", "invalid package identity"
    )
    actual = {}
    for file in folder.rglob("*"):
        require(not _linked(file), "linked package member")
        if file.is_file():
            actual[file.relative_to(folder).as_posix()] = _sha(file)
    require(
        actual == {**record["files"], INDEX: actual[INDEX]} and INDEX not in record["files"],
        "directory checksum or file list mismatch",
    )
    names, frameworks = _host(folder)
    require(frameworks == record["frameworks"] and names <= actual.keys(), "host identity mismatch")
    runtime = folder / "runtime"
    require(
        desktop_runtime.verify(runtime / "python")["python"] == record["python"], "Python mismatch"
    )
    info = _read(runtime / "routers/routers.json")
    require(info["format"] == "minechip/native-win-x64-1", "invalid router metadata")
    for name in ROUTERS:
        require(
            info[name]
            == dict(
                binary=actual[f"runtime/routers/{name}.exe"],
                source=actual[f"runtime/Code/src/rededa/native/{name}.cpp"],
            ),
            "router does not match the bundled sources",
        )
    if record["board"] is None:
        require(not (folder / "samples").exists(), "unreported board")
    else:
        top = record["board"]["top"]
        require(top in SAMPLES, "unknown sample board")
        prefix = f"samples/{SAMPLES[top]}/"
        actual_top, selected, world = _board(folder / prefix)
        if top == "vex_snake":
            _check_snake(folder / prefix, runtime / "Code")
        require(
            record["board"] == dict(top=actual_top, status="CLOSED", archive_sha256=world)
            and {key for key in actual if key.startswith("samples/")}
            == {prefix + name for name in selected},
            "sample board mismatch",
        )
    return actual


def _zip(folder, archive, files):
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=6) as z:
        for name in sorted(files):
            entry = ZipInfo(folder.name + "/" + name, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            entry.compress_type = ZIP_DEFLATED
            with (folder / name).open("rb") as src, z.open(entry, "w") as out:
                shutil.copyfileobj(src, out, 1024**2)


def archive_name(folder):
    return folder.with_name(folder.name + "-win-x64.zip")


def verify(out):
    out = Path(out).absolute()
    files = _audit(out)
    archive = archive_name(out)
    require(archive.is_file() and not _linked(archive), "missing archive")
    with ZipFile(archive) as z:
        require(
            z.namelist() == [out.name + "/" + key for key in sorted(files)],
            "unexpected ZIP members",
        )
        for name, sha in files.items():
            key = out.name + "/" + name
            info = z.getinfo(key)
            require(
                info.file_size == (out / name).stat().st_size and info.external_attr >> 28 != 10,
                "invalid ZIP metadata: " + name,
            )
            with z.open(info) as stream:
                require(
                    hashlib.file_digest(stream, "sha256").hexdigest() == sha, "ZIP mismatch: " + key
                )
    return {
        "status": "PASS",
        "files": len(files),
        "zip_bytes": archive.stat().st_size,
        "zip_sha256": _sha(archive),
        "board": _read(out / INDEX)["board"],
    }


def package(app, python, routers, board, out, nuget=None):
    app, python, routers, out = [Path(p).absolute() for p in (app, python, routers, out)]
    board = Path(board).absolute() if board else None
    nuget = Path(nuget or os.getenv("NUGET_PACKAGES") or Path.home() / ".nuget/packages")
    archive = archive_name(out)
    require(
        not any(p.exists() or _linked(p) for p in (out, archive)), "choose a new directory and ZIP"
    )
    require(
        not any(
            out.resolve().is_relative_to(p.resolve())
            for p in (app, python, routers, board)
            if p is not None
        ),
        "keep the output outside the inputs",
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent, prefix=".desktop-release-") as temp:
        folder = Path(temp) / out.name
        stage = _Stage(folder)
        record = _assemble(stage, app, python, routers, board, nuget)
        stage.put(INDEX, _payload(record))
        _zip(folder, archive_name(folder), stage.files)
        result = verify(folder)
        require(not out.exists() and not _linked(out), "destination appeared during packaging")
        # Publish only verified bytes. Never replace another release or a player's files.
        with archive.open("xb") as dest:
            try:
                with archive_name(folder).open("rb") as stream:
                    shutil.copyfileobj(stream, dest, 1024**2)
                dest.flush()
                folder.rename(out)
            except BaseException:
                dest.close()
                archive.unlink(missing_ok=True)
                raise
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("app", "python", "routers", "nuget", "out"):
        p.add_argument("--" + arg, type=Path, required=arg == "out")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--board", type=Path)
    mode.add_argument("--no-board", action="store_true")
    p.add_argument(
        "--verify", action="store_true", help="read and compare an existing directory and its ZIP"
    )
    args = p.parse_args(argv)
    if not args.verify and (
        not all((args.app, args.python, args.routers)) or not (args.board or args.no_board)
    ):
        p.error("supply --app --python --routers and either --board or --no-board")
    try:
        result = (
            verify(args.out)
            if args.verify
            else package(args.app, args.python, args.routers, args.board, args.out, args.nuget)
        )
    except (OSError, KeyError, TypeError, ValueError, BadZipFile) as exc:
        p.exit(1, f"FAIL | {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
