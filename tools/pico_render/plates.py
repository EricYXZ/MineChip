"""Publish matched, static PNG comparisons and two editable Blender scenes.

python -m tools.pico_render.plates build/compact-eda/render --channel chrome

The input directory contains before/ and after/, each made by geometry.py
and scene.py. Playwright is only used for offline, temporary print layout.
"""

from __future__ import annotations

import argparse
from hashlib import file_digest
from html import escape
import json
from pathlib import Path
import struct
from string import Template
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZIP_STORED


HERE = Path(__file__).resolve().parent
VIEWS = {
    "01_Axonometric": "核心与存储",
    "06_CPU": "纯 CPU",
    "02_Plan": "俯视",
    "03_Profile": "侧视",
    "09_Storage": "时钟与回传",
    "05_Returns": "寄存器与回传",
    "10_Memory": "RAM 与 ROM",
}
DETAILS = {
    "04_Assembly": "整体透视",
    "07_Register": "寄存器堆",
    "08_Clock": "时钟分配",
}
PLATES = ("01_Axonometric", "06_CPU", "09_Storage")
PAIRS = {"01_Axonometric": "PicoRV32-pair.png", "06_CPU": "PicoRV32-CPU-pair.png"}


def check(condition, why):
    if not condition:
        raise ValueError(why)


def read(file):
    return json.loads(file.read_bytes())


def sha(file):
    with file.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def metadata(folder):
    board = read(folder / "board.json")
    check(board["snapshot_sha256"], "a placement preview is not a Java snapshot")
    check(board["registers"] == 1721, "unexpected state count")
    check(board["cpu"]["blocks"] == board["owners"]["CPU"], "CPU count mismatch")
    check(sum(board["owners"].values()) == board["blocks"], "memory count mismatch")
    check(board["selection"]["cpu_input_bits"] == 34, "incomplete CPU interface")
    check(board["selection"]["rom_address_bits"] == 6, "incomplete ROM interface")
    check(set(board["owners"]) == {"CPU", "RAM", "ROM"}, "unexpected component owner")
    check(
        set(board["roles"]) <= {"input", "register", "x", "z", "join", "gate", "clock", "return"},
        "peripheral group included",
    )
    check(not set(board["materials"]) & {"lever", "redstone_lamp"}, "panel component included")
    scenes = read(folder / "scenes.json")
    check(scenes["blend_sha256"] == sha(folder / "PicoRV32.blend"), "stale scene report")
    if (folder / "components.json").exists():
        qa = read(folder / "components.json")
        check({t["state"] for t in qa} == set(board["palette"]), "missing component checks")
        check(all(t["pass"] and not t["skipped"] for t in qa), "asset check failed")
    return board, scenes["shots"]


def inspect(folder, name, board, shots):
    image = folder / "stills" / (name + ".png")
    record = read(image.with_suffix(".json"))
    check(sha(image) == record["image_sha256"], f"stale render {image.name}")
    check(record["layout_sha256"] == board["layout_sha256"], "stale layout")
    check(record["geometry_sha256"] == board["expanded_sha256"], "stale geometry")
    check(all(record[k] == v for k, v in shots[name].items()), "view differs from Blender scene")
    with image.open("rb") as f:
        data = f.read(24)
    check(data[:8] == b"\x89PNG\r\n\x1a\n", "invalid PNG")
    check(list(struct.unpack(">II", data[16:24])) == record["pixels"], "wrong resolution")
    return record


def display(board):
    return {
        **{
            k: board[k]
            for k in ("blocks", "die", "size", "occupied_chunks", "volume", "cpu", "owners")
        },
        "returns": board["roles"]["return"],
        "registerY": board["register_y"],
        "cpu_landings": board["selection"]["cpu_landings"],
        "ram_landings": board["selection"]["ram_landings"],
        "stages": board["stages"],
    }


def publish(folder):
    old, before = metadata(folder / "before")
    new, after = metadata(folder / "after")
    check(old["input_sha256"] == new["input_sha256"], "different input RTL")
    check(old["layout_sha256"] != new["layout_sha256"], "the two layouts must be distinct")
    views, details = [], []
    for name, title in VIEWS.items():
        a = inspect(folder / "before", name, old, before)
        b = inspect(folder / "after", name, new, after)
        for k in (
            "pixels",
            "ortho_scale",
            "rotation",
            "location",
            "max_samples",
            "engine",
            "version",
        ):
            check(a[k] == b[k], f"unmatched before/after {name} {k}")
        check(a["type"] == b["type"] == "ORTHO", "comparison views must be orthographic")
        views.append(
            {
                "name": name,
                "title": title,
                "scale": a["ortho_scale"],
                "px": a["pixels"],
                "counts": [a["cells"], b["cells"]],
            }
        )
    for name, title in DETAILS.items():
        b = inspect(folder / "after", name, new, after)
        details.append({"name": name, "title": title, "px": b["pixels"]})
    return {
        "before": display(old),
        "after": display(new),
        "rtl_sha256": old["input_sha256"],
        "snapshots": [old["snapshot_sha256"], new["snapshot_sha256"]],
        "views": views,
        "details": details,
    }


def metric(title, before, after):
    ratio = (after - before) * 100 / before
    percentage = "持平" if not ratio else f"{ratio:+.1f}%".replace("-", "−")
    style = "down" if ratio < 0 else ""
    return (
        f'<div class="item"><div class="metric-head">{title}'
        f'<span class="change {style}">{percentage}</span></div>'
        f'<div class="values"><span class="old">{before:,}</span>'
        f'<span class="arrow">→</span><span>{after:,}</span></div></div>'
    )


def layout(sources, data, view):
    """Typeset CPU-only, CPU + memory, and isolated clock/return metrics."""
    name = view["name"]
    cpu_only = name == "06_CPU"
    first, second = [data[k]["cpu"] if cpu_only else data[k] for k in ("before", "after")]
    if name == "09_Storage":
        scope = "寄存器、时钟与回传"
        note = "隐藏组合逻辑层，保留 1,721 个状态位的时钟与回传结构。"
        scale_note = "同尺度正交投影"
        dimensions = [f"{len(item['registerY'])} 层锁存器" for item in (first, second)]
        highest = [
            max(int(y) for y in item["registerY"]) - item["die"]["low"][1]
            for item in (first, second)
        ]
        rows = [
            metric("回传方块", first["returns"], second["returns"]),
            metric("图中方块总数", *view["counts"]),
            metric("最高锁存层距基底（格）", *highest),
        ]
    else:
        if cpu_only:
            scope = "CPU 核心"
            note = "仅保留内核、寄存器堆与内部时钟。"
        else:
            scope = "CPU 核心、RAM 与 ROM"
            note = "包含 8 × 32 位 RAM 和 64 × 32 位组合 ROM，已移除板卡外设。"
        scale_note = "同尺度正交投影　·　尺寸按 X × Y × Z 排列"
        dimensions = [" × ".join(map(str, item["size"])) + " 格" for item in (first, second)]
        rows = [
            metric("电路方块", first["blocks"], second["blocks"]),
            metric("包围盒体积（格³）", first["volume"], second["volume"]),
            metric("覆盖区块", first["occupied_chunks"], second["occupied_chunks"]),
        ]
    return Template((HERE / "plate.tpl").read_text(encoding="utf8")).substitute(
        scope=scope,
        note=note,
        scale_note=scale_note,
        metrics="".join(rows),
        before_src=escape(sources[0].as_uri()),
        after_src=escape(sources[1].as_uri()),
        before_dims=dimensions[0],
        after_dims=dimensions[1],
        ruler=f"{736 * 128 / view['scale']:.5f}px",
    )


def pair_layout(sources):
    # Each source is 4160 × 2640. Exact multiples of 52 : 33 avoid cropping.
    return (
        '<!doctype html><meta charset="utf-8"><style>'
        "html,body{margin:0;width:1976px;height:627px;background:#0b121a}"
        "body{display:flex}img{display:block;width:988px;height:627px;flex:none}</style>"
        + "".join(f'<img src="{escape(p.as_uri())}" alt="">' for p in sources)
    )


def print_png(browser, markup, target, width, height, multiplier):
    """Render a private print template, with scripts and network access disabled."""
    check("<script" not in markup.lower(), "print layouts must be static")
    with TemporaryDirectory(prefix=".typeset-", dir=target.parent) as temp:
        file = Path(temp) / "print.html"
        file.write_text(markup, encoding="utf8")
        page = browser.new_page(
            viewport={"width": width, "height": height},
            device_scale_factor=multiplier,
            java_script_enabled=False,
            offline=True,
        )
        try:
            page.goto(file.as_uri(), wait_until="load")
            check(page.locator("img").count() == 2, "need two images")
            page.evaluate("document.fonts.ready")
            page.evaluate("Promise.all(Array.from(document.images, image => image.decode()))")
            check(
                page.evaluate("Array.from(document.images,i=>[i.naturalWidth,i.naturalHeight])")
                == [[4160, 2640]] * 2,
                "unexpected source dimensions",
            )
            check(
                page.evaluate(
                    "[document.documentElement.scrollWidth,document.documentElement.scrollHeight]"
                )
                == [width, height],
                "print content is clipped",
            )
            page.screenshot(path=str(target))
        finally:
            page.close()
    with target.open("rb") as rendered:
        dims = struct.unpack(">II", rendered.read(24)[16:24])
    check(dims == (width * multiplier, height * multiplier), "incorrect output dimensions")


def capture(folder, data, channel):
    """Use the same whole-frame crop on both sides of each comparison."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as api:
        browser = api.chromium.launch(headless=True, channel=channel)
        try:
            for view in data["views"]:
                name = view["name"]
                if name not in PLATES:
                    continue
                sources = [
                    folder / side / "stills" / (name + ".png") for side in ("before", "after")
                ]
                if name in PAIRS:
                    print_png(browser, pair_layout(sources), folder / PAIRS[name], 1976, 627, 1)
                print_png(
                    browser,
                    layout(sources, data, view),
                    folder / f"compare-{name}.png",
                    1600,
                    900,
                    2,
                )
        finally:
            browser.close()


def report(folder, data):
    (folder / "comparison.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf8"
    )
    before, after = (data[k] for k in ("before", "after"))

    def planes(board):
        cpu, ram = board["cpu_landings"], board["ram_landings"]
        description = []
        for layer in sorted(cpu.keys() | ram.keys(), key=int):
            parts = [
                f"{count:,} 个 {kind}"
                for kind, count in (("CPU 状态位", cpu.get(layer)), ("RAM 存储位", ram.get(layer)))
                if count
            ]
            description.append("和 ".join(parts) + f"在第 {layer} 层锁存")
        return "，".join(description)

    (folder / "说明.txt").write_text(
        "MineChip · PicoRV32 红石版图\n\n"
        "PicoRV32-pair.png 为内核与存储，PicoRV32-CPU-pair.png 仅显示内核。"
        "左为优化前，右为优化后。compare 开头的三张图列出对应指标。\n"
        f"内核与存储共 {before['blocks']:,} → {after['blocks']:,} 个方块。"
        f"仅内核为 {before['cpu']['blocks']:,} → {after['cpu']['blocks']:,} 个方块。\n\n"
        "before 和 after 各含一份 Blender 场景与静态原片。Blender 5.3.1 的场景列表中，"
        "01 显示内核、8 × 32 位 RAM 和 64 × 32 位组合 ROM，"
        "06 只显示 CPU，09 单独显示寄存器、时钟与回传。按 F12 渲染详细器件。\n"
        "七组正交视图的相机位置、方向、像素尺寸和视场相同。04、07、08 为新版独立透视图。\n\n"
        f"图 09 展示了寄存器的位置。旧版中，{planes(before)}。新版中，{planes(after)}。"
        f"两版分别有 {before['returns']:,} 和 {after['returns']:,} 个回传方块。\n\n"
        "模型按停钟 Java 存档中各方块的坐标和状态重建。"
        "CPU 沿 34 个输入位截断，RAM 和 ROM 按实际数据通路提取，共享部分优先计入 CPU。"
        "模型移除了板卡外设与外部振荡器，不能单独运行。倒角、材质和灯光用于显示内部结构。\n"
        "尺寸按 X、Y、Z 排列，包围盒包含内部空气。覆盖区块只统计模型实际触及的 16 × 16 区块，"
        "不等于游戏加载整板时的区块数。JSON 附有体素及相机数据，SHA256SUMS.txt 可核对文件。\n",
        encoding="utf8",
    )


def package(folder):
    """Only ship two native scenes, PNG stills, checksums, metadata and notes."""
    files = [folder / name for name in ("comparison.json", "说明.txt", *PAIRS.values())]
    files.extend(folder / f"compare-{name}.png" for name in PLATES)
    for variant in ("before", "after"):
        sub = folder / variant
        files += [sub / k for k in ("PicoRV32.blend", "board.json", "scenes.json")]
        if (sub / "components.json").is_file():
            files.append(sub / "components.json")
        views = {**VIEWS, **DETAILS} if variant == "after" else VIEWS
        for view in views:
            files += [sub / "stills" / (view + suffix) for suffix in (".png", ".json")]
    hashes = {f.relative_to(folder).as_posix(): sha(f) for f in files}
    manifest = folder / "SHA256SUMS.txt"
    manifest.write_text("".join(f"{v}  {k}\n" for k, v in hashes.items()), encoding="utf8")
    archive = folder / "PicoRV32-Compact-3D.zip"
    with ZipFile(archive, "w", compression=ZIP_STORED) as z:
        for f in [*files, manifest]:
            z.write(f, "PicoRV32/" + f.relative_to(folder).as_posix())
    with ZipFile(archive) as z:
        suffixes = [Path(p).suffix for p in z.namelist()]
        check(set(suffixes) <= {".png", ".blend", ".json", ".txt"}, "unexpected archive member")
        check(suffixes.count(".blend") == 2 and suffixes.count(".png") == 22, "archive scope")
        check(z.testzip() is None, "ZIP CRC failure")
        for name, expected in hashes.items():
            with z.open("PicoRV32/" + name) as stream:
                check(file_digest(stream, "sha256").hexdigest() == expected, f"corrupt {name}")
    print(f"PASS {len(hashes)} files audited, {archive.name} {archive.stat().st_size:,} bytes")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--channel", help="optional installed browser, e.g. chrome or msedge")
    parser.add_argument("--no-zip", action="store_true", help="only produce static comparisons")
    args = parser.parse_args(argv)
    folder = args.folder.resolve()
    data = publish(folder)
    capture(folder, data, args.channel)
    report(folder, data)
    if not args.no_zip:
        package(folder)


if __name__ == "__main__":
    main()
