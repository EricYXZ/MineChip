"""Assemble a small, local, account-free handoff of the measured Vex board."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from minechip.play import check_release
from . import prepare, replay

ROOT = Path(__file__).resolve().parents[2]


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _note(board, clock, report, chunks):
    wait = board["timing"]["sample_gt"]
    period = clock["period_gt"]
    edges = clock["edges"]
    first = (11 * period + clock["sample_delay_gt"]) / 20
    elapsed = ((edges - 1) * period + clock["sample_delay_gt"]) / 20
    coords = report["board"]["positions"]
    return f"""# 余烬双井 · 8×16 红石 RISC-V

先解压本包。双击 replay.html 可在本机离线看灯阵、逐拍查取指和写回、编辑拼块或下载拨杆表。点“放大灯屏”或按 F 切换大屏。movie.mp4 由实际游戏截图加速拼接，视频里的速度已压缩。

## 在 Minecraft 里打开

1. 使用 Minecraft Java 版 26.4。将 world/vex_well8.zip 解压到一个临时目录，把含 level.dat 的整个 MineChip-vex_well8 目录放入自己的 saves。若同名存档已存在，先给新副本换个目录名。请保留原存档。
2. 进入单人模式，选“MineChip · 余烬井 8×16 | VexRiscv”。初始时钟关闭。保持其他拉杆关闭，只开绿色 RUN。版图有 {board["blocks"]:,} 个电路方块，含 {chunks} 个加载区块。关闭 RUN 可保持灯图，退出世界释放加载资源。
3. 面朝灯阵，左上角是 {coords["led[0]"]}，右下角是 {coords["led[127]"]}。绿色 RUN 在 {coords["RUN"]}，手动 STEP 在 {coords["clk"]}。板钟每拍 {period} GT，按每秒 20 GT，从第一次上升沿到首次稳定写屏约 {first / 60:.1f} 分钟。完整 {edges} 拍约 {elapsed / 60:.1f} 分钟。停钟、掉速或暂停会延长实际用时。

## 用实体拉杆改写程序

关 RUN 和 STEP 后待稳。打开 RESET 和 WRITE，依次输入下表。每一行先设置选择位和数据位，等稳，打开 STEP，等稳，关闭 STEP，等稳。每次等待 {wait} GT，按正常速度约 {wait / 20:g} 秒。1 表示开，0 表示关。

| 位置 | S0、S1 | D0、D1、D2、D3 |
| --- | --- | --- |
| A 上行 | 00 | 0011 |
| A 下行 | 10 | 1111 |
| B 上行 | 01 | 1100 |
| B 下行 | 11 | 1111 |

关 WRITE、S0、S1 和所有数据位，保留 RESET。再给一次完整手动脉冲，关闭 RESET 并待稳后再开 RUN。FC F3 会在消行后留下中间四灯。出厂 F3 FC 会留下两侧四灯。两条 ADDI 指令的立即数共 16 位可写，其余固件固定。

原版世界仅使用实体开关。网页上的 /well 命令需要在 MineChip 源码工程中通过 examples/falling/Play-Ember.cmd 启动独立试玩副本。此包不包含启动器、运行时、游戏客户端、模组或账号数据。

## 证据

evidence/ 中有源端与版图的证明摘要、保留状态对应表、实机逐拍记录、改写程序灯值和录像校验结果。rtl/ 中有源 CPU、两态适配版、板级桥接与许可证。固件绑定的物理实现要求全零初态。上游来源是 https://github.com/SpinalHDL/VexRiscv 和 LiteX 提交 {prepare.REVISION}。
"""


def create(project, console, video, out):
    project, console, video, out = map(Path, (project, console, video, out))
    signed = check_release(project)
    if signed["top"] != prepare.TOP:
        raise ValueError("expected the VexRiscv board")
    data, report = replay._data(project=project, game=True, console=console)
    board = replay.read(project / "closure.json")
    film = replay.read(video.with_suffix(".film.json"))
    packets = {
        "world/vex_well8.zip": (project / "vex_well8.zip").read_bytes(),
        "movie.mp4": video.read_bytes(),
        "replay.html": "".join(replay._parts(data)).encode(),
    }
    world_hash = _hash(packets["world/vex_well8.zip"])
    if (
        signed["archive"]["sha256"] != world_hash
        or film["world_sha256"] != world_hash
        or film["mp4_sha256"] != _hash(packets["movie.mp4"])
        or film["status"] != "PASS"
        or film["verified_lamp_pixels"]["samples"] != 4096
    ):
        raise ValueError("film and board do not match")
    packets["evidence/audit.json"] = (
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    ).encode()
    packets["evidence/film.json"] = video.with_suffix(".film.json").read_bytes()
    chunks = replay.read(project / "fab_status.json")["chunks"]
    if chunks != replay.read(project / "report.json")["core"]["chunk_fit"]["after"]:
        raise ValueError("world chunk coverage differs")
    packets["README-zh.md"] = _note(board, board["clock"], report, chunks).encode()
    for name in (
        "closure.json",
        "phase/state-map.json",
        "phase/binding.json",
        "formal/equivalence.json",
        "run-trace.csv",
        "pin-map.json",
    ):
        packets["evidence/" + name] = (project / name).read_bytes()
    for name in ("play-status.json", "player-lamps.csv"):
        packets["evidence/programmed/" + name] = (console / name).read_bytes()
    for unit in [
        *prepare.sources(),
        prepare.ORIGINAL,
        *(prepare.UPSTREAM / k for k in prepare.LICENSES),
    ]:
        packets["rtl/" + unit.name] = unit.read_bytes()
    packets["LICENSE"] = (ROOT / "LICENSE").read_bytes()
    packets["SHA256SUMS.txt"] = "".join(
        f"{_hash(b)}  {n}\n" for n, b in sorted(packets.items())
    ).encode()
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, "x", ZIP_DEFLATED, compresslevel=5) as archive:
        for name, payload in packets.items():
            archive.writestr(name, payload)
    with ZipFile(out) as archive:
        if len(archive.infolist()) != len(packets) or any(
            archive.read(k) != v for k, v in packets.items()
        ):
            raise ValueError("handoff readback failed")
    return len(packets)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("project", "console", "video", "out"):
        parser.add_argument("--" + key, type=Path, required=True)
    print("PASS | verified kit entries", create(**vars(parser.parse_args())))
