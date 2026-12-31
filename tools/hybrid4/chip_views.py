"""Orthographic plates using every signed block in three archived worlds.

Use a constant 3.125 output pixels per block. Fit the camera frame once per
view. The table of ordered world states permits an independent render without
a launcher, network connection, saved world, camera file or device labels.
"""

from __future__ import annotations

import argparse
import gzip
from hashlib import sha256
import html
from pathlib import Path

import numpy as np

from tools.pico_render import die_pair as raster
from tools.pico_render.geometry import load_world
from tools.weave3_micro.meter import digest, require
from . import lab_io as io

VIEWS = ("plan", "elevation", "side", "oblique")
RIGHT = ((0, 25, 0), (0, 0, -25), (25, 0, 0))
TITLES = ("Weave 3", "Weave 4 · 裸片", "Weave 4 · 开放封装")
NAMES = ("俯视", "正视", "右视", "斜向正交")


def _capture(folder, projects):
    seals = []
    for i, source in enumerate(projects):
        source = Path(source)
        seal = io.read(source / "closure.json")
        signed = io.read(source / "signoff.json")
        require(digest(source / "signoff.json") == seal["signoff_sha256"]
                and all(seal[k] == v for k, v in signed.items() if k != "bindings")
                and seal["game"] == "PASS" and seal["status"] == "CLOSED"
                and ("io_package" in seal) == (i == 2), "unverified or misordered world")
        if i:
            require(seal["formal"]["rtl_sha256"] == seals[0]["formal"]["rtl_sha256"]
                    and seal["top"] == seals[0]["top"], "different RTL")
        if i == 2:
            require(seal["io_package"]["parent_signoff_sha256"] == seals[1]["signoff_sha256"],
                    "wrong package parent")
        blocks = load_world(source, seal)
        folder.mkdir(parents=True, exist_ok=True)
        raw = folder / f"world-{i}.txt.gz"
        with raw.open("xb") as out, gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as sink:
            for x, y, z in sorted(blocks):
                sink.write(f"{x},{y},{z} {blocks[x, y, z]}\n".encode())
        for key in ("closure.json", "signoff.json"):
            with (folder / f"{i}-{key}").open("xb") as out:
                out.write((source / key).read_bytes())
        seals.append(seal)
        del blocks


def _read(folder, i):
    seal = io.read(folder / f"{i}-closure.json")
    sign = folder / f"{i}-signoff.json"
    require(digest(sign) == seal["signoff_sha256"] and
            all(seal[k] == v for k, v in io.read(sign).items() if k != "bindings") and
            seal["status"] == "CLOSED" and seal["game"] == "PASS", "detached world")
    points, h, previous = {}, sha256(), None
    with gzip.open(folder / f"world-{i}.txt.gz", "rb") as source:
        for line in source:
            h.update(line)
            xyz, state = line.decode("utf8").rstrip("\n").split(" ", 1)
            q = tuple(map(int, xyz.split(",")))
            require(len(q) == 3 and (previous is None or previous < q)
                    and len(points) < seal["blocks"], "unordered or unbounded snapshot")
            points[q], previous = state, q
    require(len(points) == seal["blocks"] and h.hexdigest() == seal["snapshot_sha256"],
            "snapshot lost a block or changed a state")
    return seal, points


def _gallery(report):
    cards = []
    for title, row in zip(TITLES, report["boards"], strict=True):
        details = f'{row["blocks"]:,} 块　·　{" × ".join(map(str,row["size"]))}'
        cards.append(f"<div><strong>{title}</strong><span>{details}</span></div>")
    tabs = "".join(f'<button data-key="{k}">{v}</button>'
                   for k, v in zip(VIEWS, NAMES, strict=True))
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(report['top'])} · 实物正交对照</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#0f161e;color:#e7f0f4;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}}
main{{max-width:1920px;margin:auto;padding:3.2vw}}h1{{font-size:clamp(24px,3vw,46px);letter-spacing:-.02em;margin:0 0 18px}}
section,header,nav{{display:flex;gap:10px;justify-content:space-between;align-items:center;flex-wrap:wrap}}
header{{color:#72d5cd;letter-spacing:.1em;font:600 13px monospace;margin-bottom:10px}}
nav{{justify-content:start;gap:5px}}button{{cursor:pointer;color:#9db4c4;border:1px solid #374b5b;border-radius:6px;background:transparent;padding:7px 14px}}
button.on{{background:#a4e9dc;border-color:#a4e9dc;color:#11252c}}figure{{margin:21px 0;overflow:auto}}
.cols{{display:grid;grid-template-columns:repeat(3,1fr);text-align:center;border-top:1px solid #35434f;padding-top:16px;min-width:700px}}
strong{{display:block;font-size:19px}}span,footer{{color:#9db4c4;font-size:14px}}img{{width:100%;min-width:700px;height:auto;display:block}}
footer{{border-top:1px solid #35434f;padding:16px 0 0}}#ruler{{height:7px;width:50px;border:solid #78d9cd;border-width:0 1px 2px;display:inline-block;margin-right:8px;vertical-align:middle}}
</style></head><body><main><header><div>MINECHIP　/　JAVA 26.4</div><div>ORTHOGRAPHIC · 01—04</div></header>
<h1>{html.escape(report["top"])}　实物正交对照</h1><section><nav>{tabs}</nav><button id="zoom">原始尺寸</button></section>
<figure><div id="sheet"><div class="cols">{"".join(cards)}</div>
<img id="plate" alt="同尺度的三款实体板，左为基线，中为裸片，右为开放封装" src="oblique.png"></div></figure>
<footer><section><div><i id="ruler"></i>16 格</div><span>各列等比例，仅平移居中。保留全部方块与外露走线。</span></section></footer>
<script>
const plate=document.getElementById("plate"),sheet=document.getElementById("sheet"),buttons=[...document.querySelectorAll("[data-key]")];
let full=false;
function layout(){{sheet.style.width=full?plate.naturalWidth+"px":"100%";document.getElementById("ruler").style.width=50*plate.clientWidth/plate.naturalWidth+"px"}}
function select(b){{buttons.forEach(t=>{{t.classList.toggle("on",t===b);t.setAttribute("aria-pressed",t===b)}});plate.src=b.dataset.key+".png"}}
buttons.forEach(b=>b.onclick=()=>select(b));plate.onload=layout;window.onresize=layout;
document.getElementById("zoom").onclick=e=>{{full=!full;e.target.textContent=full?"适应窗口":"原始尺寸";layout()}};
select(buttons[3]);</script></main></body></html>"""


def render(folder, projects=None):
    folder = Path(folder)
    replay = projects is None
    if not replay:
        require(len(projects) == 3 and not folder.exists(), "need a fresh triptych destination")
        _capture(folder, projects)
    seals = [io.read(folder / f"{i}-closure.json") for i in range(3)]
    require(all(s["formal"]["rtl_sha256"] == seals[0]["formal"]["rtl_sha256"]
                and s["top"] == seals[0]["top"] for s in seals)
            and seals[2]["io_package"]["parent_signoff_sha256"] == seals[1]["signoff_sha256"]
            and not any("io_package" in s for s in seals[:2]), "different cores")
    raster.VIEWS["side"] = RIGHT
    try:
        sizes = [s["size"] for s in seals]
        dims = {v:raster.frame(sizes, v) for v in VIEWS}
        images = {v:[] for v in VIEWS}
        report = dict(format="minechip/three-worlds-1", top=seals[0]["top"],
                      scale=raster.PITCH/(raster.SSAA*2), samples=raster.SSAA**2,
                      boards=[], views={})
        for i in range(3):
            seal, blocks = _read(folder, i)
            report["boards"].append({k:seal[k] for k in (
                "blocks", "size", "volume", "snapshot_sha256", "signoff_sha256", "archive_sha256")})
            for view in VIEWS:
                images[view].append(raster.project(blocks, seal["die"], view, dims[view]))
                print("Projected", i, view, len(blocks), flush=True)
            del blocks
        for view, panels in images.items():
            spacer = np.full((len(panels[0]), 16, 3), raster.BACKGROUND, dtype=np.uint8)
            spacer[:, 7:9] = (43, 57, 69)
            plate = np.concatenate((panels[0], spacer, panels[1], spacer, panels[2]), axis=1)
            data = raster.png(plate)
            path = folder / (view + ".png")
            if not replay:
                path.write_bytes(data)
            require(path.read_bytes() == data, "changed plate or inconsistent re-render")
            report["views"][view] = dict(camera=raster.VIEWS[view], resolution=list(plate.shape[:2][::-1]),
                                         sha256=digest(path))
    finally:
        del raster.VIEWS["side"]
    raw = _gallery(report).encode("utf8")
    dest = folder / "index.html"
    if not replay:
        dest.write_bytes(raw)
    require(dest.read_bytes() == raw, "modified plate viewer")
    report["viewer_sha256"] = digest(dest)
    return io.freeze(folder / "views.json", report, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("render", "replay"))
    parser.add_argument("out", type=Path)
    parser.add_argument("projects", nargs="*", type=Path)
    args = parser.parse_args(argv)
    require(len(args.projects) == (3 if args.action == "render" else 0), "wrong board count")
    result = render(args.out, args.projects if args.action == "render" else None)
    print("PASS", result["scale"], "pixels per block")


if __name__ == "__main__":
    main()
