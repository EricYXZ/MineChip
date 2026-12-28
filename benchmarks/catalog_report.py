"""Rebuild and cross-check the Chinese index against a complete release kit."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import zipfile

from rededa.studio import gallery, search_summary

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs/catalog.md"


def check(root, item):
    folder = (root / item["folder"]).resolve(strict=True)
    if folder.parent != root / "build/v2":
        raise ValueError("invalid design folder")
    load = lambda name: json.loads((folder / (name+".json")).read_bytes())
    seal = load("closure")
    report = load("report")
    name = seal["top"]
    if not (item["name"] == report["top"] == name and
            seal["status"] == item["closure"] == "CLOSED" and
            seal["formal"]["status"] == item["formal"] == "PROVED" and
            seal["game"] == item["game"] == "PASS"):
        raise ValueError(name+" is not a published project")
    with (folder/(name+".zip")).open("rb") as f:
        digest = hashlib.file_digest(f,"sha256").hexdigest()
    if not digest == seal["archive_sha256"] == item["archive_sha256"]:
        raise ValueError(name+" archive changed")
    with zipfile.ZipFile(folder/(name+".zip")) as world:
        if [p for p in world.namelist() if p.endswith("/level.dat")] != [item["world"]+"/level.dat"]:
            raise ValueError(name+" save name changed")
    for path in ("index.html","input.sv","report.json","closure.json"):
        if not (folder/path).is_file():
            raise ValueError(name+" missing "+path)
    fields = {k:seal[k] for k in ("area","volume","blocks","size","dust","loads")}
    fields.update(registers=report["registers"], contacts=seal["pads"]["contacts"],
                  nc=len(seal["pads"]["nc"]), data_tests=seal["sampled_vectors"],
                  proof_bits=seal["formal"]["checked_bits"],
                  macros=(seal["macros"] or {}).get("instances",0),
                  automatic_edges=(seal["clock"] or {}).get("edges",0),
                  period_gt=(seal["clock"] or {}).get("period_gt"),
                  cold_samples=(seal["cold_reload"] or {}).get("vectors",0),
                  retained_words=(seal["retention"] or {}).get("readback",0),
                  photos=len(gallery(folder,"",digest)),
                  comparison_rows=len((search_summary(folder,report) or {}).get("rows",[])))
    for k,value in fields.items():
        if item[k] != value:
            raise ValueError(f"{name} {k} differs from the underlying report")
    return fields


def render(root=ROOT):
    root=Path(root).resolve()
    items=json.loads((root/"build/v2/catalog.json").read_bytes())
    totals=Counter()
    counts=Counter()
    rows=[]
    for item in items:
        fields=check(root,item)
        digits={k:v for k,v in fields.items() if type(v)==int}
        totals.update(digits)
        counts.update(k for k,v in digits.items() if v)
        f="../"+item["folder"]
        name=item["name"]
        clock=f"{item['period_gt']:,} / {item['automatic_edges']:,}" if item["automatic_edges"] else "—"
        x,y,z=item["size"]
        rows.append(
            f"| [{name}]({f}index.html) | [{item['world']}]({f}{name}.zip) | {x} × {y} × {z} | "
            f"{item['blocks']:,} | {item['registers']} | {item['contacts']} | {item['proof_bits']} | "
            f"{clock} | {item['data_tests']:,} | [RTL]({f}input.sv) · [签核]({f}closure.json) |")
    if not rows or len(set(r["name"] for r in items))!=len(rows):
        raise ValueError("empty catalog or duplicate tops")
    return f"""# MineChip 工程索引

[打开离线工程库](../index.html) · [本地设计台](studio.md) · [复核方法](verify.md) · [机器可读清单](../build/v2/catalog.json) · [逐项检查结果](../build/v2/validation.json)

完整工程包中有 **{len(items)} 份 CLOSED 工程**。点击工程名查看三维版图，点击存档名下载对应的 Java 26.4 世界。归档保留了实测时的世界名，因此旧项目在游戏内仍显示 RedstoneEDA II。新建工程使用 MineChip。进入游戏后按顶层模块名查找即可。

- 电路合计 {totals['blocks']:,} 个非空气方块、{totals['dust']:,} 个红石粉、{totals['registers']:,} 位状态。{counts['macros']} 个工程包含 {totals['macros']} 个硬宏实例。{totals['contacts']} 个实体触点中有 {totals['nc']} 个显式 NC，集中在开放外设总线的 serv_top。
- 从 RTL 与方块图核对了 {totals['proof_bits']:,} 个输出或下一状态端点。{totals['loads']} 轮独立加载合计 {totals['data_tests']:,} 个手动输入采样。{counts['automatic_edges']} 个带板钟的工程另测了 {totals['automatic_edges']:,} 个上升沿。
- {counts['cold_samples']} 片含非零状态冷读测试，共 {totals['cold_samples']} 个样本。{counts['retained_words']} 个独立 SRAM 工程另测 {totals['retained_words']} 个字的读回。
- 可查看 {totals['photos']} 张游戏实拍。{counts['comparison_rows']} 个工程保留 {totals['comparison_rows']} 个可比较的合法布局点。每份工程仅对发布版图报告签核通过。

## 选哪一片

| 目标 | 推荐工程 | 看什么 |
| --- | --- | --- |
| 先看灯亮 | [shift_lights](../build/v2/shift_lights/index.html) | 关闭 reset 和手动 clk，打开 RUN，低位开始逐灯循环 |
| 体验存储自检 | [march_bist](bist.md) | 比较整行数据、注入一位错误、观察错误保持 |
| 理解双读口 | [digit_history](studio.md) | 实时数字、三拍与八拍回看、暂停和熄屏 |
| 看行为 RTL 自动推断三块宏 | [behavioral_cpu](behavioral-check.md) | 扫描程序、采样写回两相时钟、非零状态重载 |
| 跑 32 位处理器 | [serv_hybrid](wallgrid.md) | 片上程序与时钟、37 条墙柱回送、8 次数据写灯 |

## 全部世界

尺寸顺序为 X × Y × Z。IO 含手动时钟和 RUN。板钟列为实测周期 GT / 自动上升沿数。空白横线表示组合、电平读取或外部时钟设计。手测列包括所有加载轮次，单独的非零状态冷读数据另见相应工程签核。

| 工程 | 世界 ZIP | 尺寸 | 方块 | 状态位 | IO | 证明位 | 板钟 | 手测 | 文件 |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
"""+"\n".join(rows)+"\n"


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--write",action="store_true")
    args=cli.parse_args()
    text=render()
    if args.write:
        OUT.write_text(text,encoding="utf8",newline="\n")
    elif OUT.read_text(encoding="utf8")!=text:
        raise SystemExit("catalog guide mismatch")
    print("PASS",OUT)
