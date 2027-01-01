"""Build a relocatable, offline Windows x64 runner for verified evidence ZIPs."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import subprocess
from zipfile import ZipFile, ZIP_DEFLATED

from tools import desktop_runtime
from tools.weave3_micro.meter import digest, require
from . import evidence_kit as kit, lab_io as io, portable_bootstrap as player


def catalogue(files, *, allow_drafts=False):
    result = {}
    for label, file in files:
        file = Path(file)
        require(re.fullmatch("[a-z0-9][a-z0-9-]{0,47}", label) and label not in result,
                "invalid kit label")
        receipt = io.read(file.with_suffix(".sha256.json"))
        require(receipt["bytes"] == file.stat().st_size and receipt["baseline"] == io.BASE,
                "wrong release file")
        with ZipFile(file) as archive:
            data = archive.read("manifest.json")
            manifest = json.loads(data)
            require(manifest["draft"] is False or allow_drafts, "draft archive in release player")
            selection = json.loads(archive.read("trials.json"))
            result[label] = dict(**receipt, file=file.name, manifest_sha256=sha256(data).hexdigest(),
                                 expanded=sum(row.file_size for row in archive.infolist()),
                                 draft=manifest["draft"],
                                 cases=[*selection["trials"], *selection.get("links", {})])
        player.unpack(file, result[label])
    require(result and len(result) == len({r["file"].casefold() for r in result.values()}),
            "empty collection or duplicate archive name")
    return dict(format=player.FORMAT, archives=result)


def command(*, inspect=False):
    options = " --integrity-only" if inspect else ""
    return (
        "@echo off\r\nsetlocal\r\n"
        '"%~dp0python\\python.exe" -I -B -X utf8 -u "%~dp0verify-kits.py"'
        + options + ' %*\r\nset "rc=%errorlevel%"\r\n'
        + 'if "%~1"=="" pause\r\nexit /b %rc%\r\n'
    ).encode("ascii")


def guide(record):
    lines = [
        "MineChip Weave 4  ·  Windows x64 离线重放",
        "",
        "解压播放器。整套交付中的证据 ZIP 已在 evidence 子目录内，不需要挪动。",
        "单独使用播放器时，也可把证据 ZIP 放在播放器目录中，或与该目录并排。",
        "每份 ZIP 只保留一份。无需解压证据、安装 Python 或启动游戏。",
        "若只下载了其中一份证据，请在播放器目录打开终端，按下表的命令执行。",
        "双击 Check.cmd 会检查清单中的全部压缩包和每个成员的摘要。",
        "双击 Replay.cmd 会逐包重新计算原始记录并核对裁决，可能需要较长时间。",
        "程序在临时目录中一次解压一包，结束后回收临时副本。请预留足够空间。",
        "若系统盘空间不足或临时路径过长，可指定另一块磁盘上已有的短目录。",
        r"例如 .\Replay.cmd --work-dir D:\Temp。程序只清理由它创建的临时子目录。",
        "重放成功表示复现原裁决。失败、作废和退回重设计的案例仍保留原状态。",
        "使用 Replay.cmd --list 查看可选项。单项复核可在包名后给出 --case 及项目名称。",
        "选中板级名称时会核查关联的实测与证明。查看整卷历史、早期失败及独立诊断请不带 --case。",
        "",
    ]
    for label, row in record["archives"].items():
        grade = "阶段证据" if row["draft"] else "已封存"
        lines.extend([f"{row['file']}  ·  {grade}",
                      f"  .\\Replay.cmd {label}", f"  .\\Check.cmd {label}",
                      f"  SHA-256  {row['sha256']}", f"  解包大小  {row['expanded'] / 2**30:.2f} GiB", ""])
    lines.extend(["私有 Python 运行环境随附许可和源文件摘要。输入只限 catalog.json 指定的原包。",
                  "核对播放器自身的 SHA-256 后再使用。无网络依赖，不读取个人存档。"])
    return ("\r\n".join(lines) + "\r\n").encode("utf-8-sig")


def assemble(folder, files, *, allow_drafts=False):
    folder = Path(folder).resolve()
    target = folder.with_suffix(".zip")
    require(not target.exists() and not folder.exists(), "player destination already exists")
    catalog = catalogue(files, allow_drafts=allow_drafts)
    folder.mkdir(parents=True, exist_ok=False)
    desktop_runtime.build(folder / "python", offline=True)
    desktop_runtime.verify(folder / "python")
    shutil.copyfile(player.__file__, folder / "verify-kits.py")
    io.freeze(folder / "catalog.json", catalog, False)
    (folder / "Replay.cmd").write_bytes(command())
    (folder / "Check.cmd").write_bytes(command(inspect=True))
    (folder / "README.txt").write_bytes(guide(catalog))
    command_line = [str(folder / "python/python.exe"), "-I", "-B", "-X", "utf8", "-u",
                    str(folder / "verify-kits.py"), "--list"]
    subprocess.run(command_line, cwd=folder, check=True)
    desktop_runtime.verify(folder / "python")
    with ZipFile(target, "x", compression=ZIP_DEFLATED, compresslevel=5) as archive:
        for src in kit._files(folder):
            name = folder.name + "/" + src.relative_to(folder).as_posix()
            archive.writestr(kit._entry(name), src.read_bytes())
    with ZipFile(target) as archive:
        require(not archive.testzip(), "player CRC failure")
        expected = {folder.name + "/" + p.relative_to(folder).as_posix(): digest(p)
                    for p in kit._files(folder)}
        require(len(archive.infolist()) == len(expected) and
                {n: sha256(archive.read(n)).hexdigest() for n in archive.namelist()} == expected,
                "changed runtime or player contents")
    record = dict(sha256=digest(target), bytes=target.stat().st_size,
                  python=desktop_runtime.VERSION, catalog=digest(folder / "catalog.json"),
                  files=len(expected))
    return io.freeze(target.with_suffix(".sha256.json"), record, False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--kit", nargs=2, action="append", metavar=("KEY", "ARCHIVE"), required=True)
    parser.add_argument("--allow-drafts", action="store_true")
    args = parser.parse_args(argv)
    print(assemble(args.folder, args.kit, allow_drafts=args.allow_drafts))


if __name__ == "__main__":
    main()
