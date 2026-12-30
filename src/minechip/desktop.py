"""Start the Windows desktop workbench or prepare local data for its native views."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from .paths import ROOT, checkout


def _built_at(app):
    """Apphosts are copied from the SDK and can keep its old timestamp."""
    return max(
        (
            f.stat().st_mtime_ns
            for f in (app.with_suffix(".dll"), app.with_name("MineChip.package.json"))
            if f.is_file()
        ),
        default=app.stat().st_mtime_ns,
    )


def _source_stamp(root):
    desktop = root / "desktop/MineChip.Desktop"
    # No recursive walk through bin, obj or generated workspace files.
    return max(
        (
            p.stat().st_mtime_ns
            for folder in (desktop, desktop / "Views", desktop / "Services", desktop / "Fonts")
            for p in folder.glob("*")
            if p.suffix in (".cs", ".xaml", ".csproj", ".ttf")
        ),
        default=0,
    )


def locate(*, build=False):
    # An explicitly launched portable distribution owns its interpreter.
    interpreter = Path(sys.executable)
    if interpreter.parent.parent.name == "runtime":
        embedded = interpreter.parents[2] / "MineChip.exe"
        if embedded.is_file():
            return embedded
    base = checkout()
    locations = [base, ROOT] if base and base != ROOT else [ROOT]
    for root in locations:
        project = root / "desktop/MineChip.Desktop/MineChip.Desktop.csproj"
        release = project.parent / "bin/Release/net8.0-windows"
        candidates = [
            root / "dist/MineChip/MineChip.exe",
            root / "MineChip.exe",
            release / "win-x64/MineChip.exe",
            release / "MineChip.exe",
        ]
        best = max((app for app in candidates if app.is_file()), key=_built_at, default=None)
        if (
            build
            and root == base
            and project.is_file()
            and (not best or _built_at(best) < _source_stamp(root))
        ):
            from shutil import which

            sdk = which("dotnet")
            if sdk:
                subprocess.run(
                    [
                        sdk,
                        "build",
                        str(project),
                        "-c",
                        "Release",
                        "--disable-build-servers",
                        "-m:1",
                    ],
                    cwd=root,
                    check=True,
                    env={**os.environ, "DOTNET_CLI_TELEMETRY_OPTOUT": "1"},
                )
                best = release / "MineChip.exe"
        if best and best.is_file():
            return best
    raise ValueError(
        "未找到 MineChip 桌面程序。请运行 MineChip.cmd 构建桌面端，或完整解压 Windows 桌面包。"
    )


def launch(argv=None):
    parser = argparse.ArgumentParser(
        prog="minechip desktop", description="打开本机 MineChip 桌面工作台"
    )
    parser.add_argument("path", type=Path, nargs="?", help="工程目录、RTL、固件、投影或结构 NBT")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--print-path", action="store_true", help="显示将要启动的桌面程序")
    args = parser.parse_args(argv)
    if args.print_path:
        print(locate())
        return 0
    if os.name != "nt":
        raise ValueError("桌面应用需要 Windows x64。其他平台可直接使用 minechip RTL 命令。")
    command = [str(locate(build=True))]
    if args.workspace:
        command.extend(["--workspace", str(args.workspace.resolve())])
    if args.path:
        command.extend(["--open", str(args.path.resolve())])
    return _start(command)


def _start(command):
    env = os.environ.copy()
    env["MINECHIP_PYTHON"] = sys.executable
    if "--self-test" in command:
        return subprocess.run(command, env=env, check=False).returncode
    subprocess.Popen(
        command,
        env=env,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return 0


def preview(source, out):
    """Decode local exchange files into an unsigned read-only viewport snapshot."""
    from rededa import litematic, structure_nbt

    path = Path(source).resolve()
    out = Path(out).absolute()
    if out.exists() or out.is_symlink():
        raise ValueError("请选择新的导入目录。")
    reader = {".nbt": structure_nbt, ".litematic": litematic}.get(path.suffix.lower())
    if reader is None:
        raise ValueError("仅支持 Litematica 投影和 Java 结构 NBT。")
    document = reader.read(path)
    blocks = document["blocks"]
    empty = {"air", "cave_air", "void_air"}
    if not any(block not in empty for block in blocks.values()):
        raise ValueError("导入文件内没有可显示的方块。")
    low = [min(q[k] for q, b in blocks.items() if b not in empty) for k in range(3)]
    high = [max(q[k] for q, b in blocks.items() if b not in empty) for k in range(3)]
    name = re.sub("[^A-Za-z0-9_]", "_", path.stem)[:55]
    if (
        not name
        or name[0].isdigit()
        or re.fullmatch(r"(?i:com[1-9]|lpt[1-9]|con|prn|aux|nul)", name)
    ):
        name = "view_" + name
    meta = dict(
        format="minechip/import-1",
        top=name,
        low=low,
        high=high,
        size=[b - a + 1 for a, b in zip(low, high, strict=True)],
        source=path.name,
        block_entities=len(document["block_entities"]),
        data_version=document["data_version"],
    )
    out.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(prefix=".preview-", dir=out.parent) as temp:
        stage = Path(temp) / "import"
        stage.mkdir()
        count = 0
        with (stage / "layout.json").open("x", encoding="utf8", newline="\n") as stream:
            stream.write(json.dumps(meta, ensure_ascii=False)[:-1] + ', "blocks":[\n')
            for q, block in blocks.items():
                if block in empty:
                    continue
                if count:
                    stream.write(",\n")
                stream.write(json.dumps([*q, block], separators=(",", ":")))
                count += 1
            stream.write("\n]}\n")
        meta["blocks"] = count
        (stage / "import.json").write_bytes(json.dumps(meta, ensure_ascii=False, indent=2).encode())
        stage.rename(out)
    return meta


def assemble(source, profile="raw"):
    from .flash import load_image

    image, text, count = load_image(source, target=profile)
    return dict(
        source=text,
        words=[f"{w:08x}" for w in image.words],
        listing=image.listing(),
        binary=image.binary().hex(),
        supplied=count,
        occupied=sum(w.bit_count() for w in image.words),
    )


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "start":
        # Used by both repository launchers. Preserve native flags and paths,
        # including spaces and Unicode, without passing them through a shell.
        try:
            if raw[1:] == ["--print-path"]:
                print(locate())
                return 0
            return _start([str(locate(build=True)), *raw[1:]])
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            print(f"MineChip · {exc}", file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser(prog="python -m minechip.desktop")
    ops = parser.add_subparsers(dest="action", required=True)
    for action in ("preview", "assemble"):
        p = ops.add_parser(action)
        p.add_argument("file", type=Path)
        if action == "preview":
            p.add_argument("--out", type=Path, required=True)
        else:
            p.add_argument("--profile", choices=("raw", "rv32-store", "rv32-load-store"), default="raw")
    args = parser.parse_args(argv)
    try:
        result = (
            preview(args.file, args.out)
            if args.action == "preview"
            else assemble(args.file, args.profile)
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"MineChip · {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
