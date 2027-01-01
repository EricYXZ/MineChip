"""Read back and collect the two sealed Java products, separate from the replay kit."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from rededa.export import delivery
from tools.weave3_micro.meter import digest, require
from . import evidence_kit as kit, lab_io as io, pad_guide


def _product(folder, release, packaged):
    seal = io.read(folder / "closure.json")
    signed = io.read(folder / "signoff.json")
    row = io.read(release / "result.json")
    board = row["board"]
    require(seal["status"] == row["status"] == board["status"] == "CLOSED"
            and board["loads"] == seal["loads"] == 2 and row["clean"]
            and board["closure_sha256"] == digest(folder / "closure.json")
            and board["signoff_sha256"] == seal["signoff_sha256"] == digest(folder / "signoff.json")
            and board["layout_sha256"] == signed["bindings"]["layout.json"]
            == digest(folder / "layout.json") and ("io_package" in seal) == packaged
            and seal["game"] == "PASS", "unverified or unrelated world release")
    require(digest(folder / "pin-map.json") == signed["bindings"]["pin-map.json"],
            "construction pin map differs from signed contacts")
    files = {}
    world = folder / (board["top"] + ".zip")
    require(world.parent == folder and not world.is_symlink() and
            digest(world) == board["archive_sha256"] == seal["archive_sha256"], "wrong world")
    files["world/" + world.name] = world
    audit = delivery.audit(folder, target_version="26.4", rotate=0, replace={})
    need = {"litematic", "nbt"}
    if max(board["size"]) > 48:
        need.update(("parts", "datapack"))
    require(audit["status"] == "PASS" and audit["source_layout_sha256"] == board["layout_sha256"]
            and audit["blocks"] == board["blocks"] and audit["size"] == board["size"]
            and set(audit["files"]) == need, "implementation was not re-read from the selected die")
    for item in [*audit["files"].values(), audit["guide"]]:
        file = folder / "exports" / item["name"]
        require(file.parent == folder / "exports" and digest(file) == item["sha256"]
                and file.stat().st_size == item["bytes"], "bad construction asset")
        files["exports/" + file.name] = file
    files["exports/implementation.json"] = folder / "exports/implementation.json"
    for name in ("closure.json", "signoff.json", "pin-map.json"):
        files["receipts/" + name] = folder / name
    files["receipts/release.json"] = release / "result.json"
    for name in ("firmware/program.hex", "firmware/boot.S", "firmware/boot.lst"):
        if name in signed["bindings"]:
            require(digest(folder / name) == signed["bindings"][name], "unbound firmware")
            files[name] = folder / name
    print("READ BACK", board["top"], "packaged" if packaged else "bare", board["blocks"],
          "blocks,", board["chunks"], "loaded chunks", flush=True)
    return files, board, signed, audit


def collect(dest, *, bare, bare_release, package, package_release, guide, views=None):
    dest = Path(dest)
    require(dest.suffix == ".zip" and not dest.exists(), "use a fresh ZIP path")
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw, a, pa, left = _product(Path(bare), Path(bare_release), False)
    complete, b, pb, right = _product(Path(package), Path(package_release), True)
    sign = pb["io_package"]
    require(a["rtl_sha256"] == b["rtl_sha256"] and a["top"] == b["top"]
            and sign["parent_layout_sha256"] == a["layout_sha256"] == pa["bindings"]["layout.json"]
            and sign["parent_signoff_sha256"] == a["signoff_sha256"]
            and b["chunks"] <= a["chunks"] and sign["audit"]["status"] == "PASS",
            "finished product differs from bare parent or loads an extra chunk")
    pins = pad_guide.make(Path(guide))
    require(pins["signoff"] == b["signoff_sha256"] and b["pin_y"] == [pins["y"]]
            and b["io_contacts"] == len(pins["contacts"]), "wrong package map")
    files = {"bare/" + k: v for k, v in raw.items()} | {"packaged/" + k: v for k, v in complete.items()}
    for key in ("index.html", "contacts.json"):
        files["pads/" + key] = Path(guide) / key
    if views:
        views = Path(views)
        report = io.read(views / "views.json")
        require([r["signoff_sha256"] for r in report["boards"][1:]]
                == [a["signoff_sha256"], b["signoff_sha256"]]
                and digest(views / "index.html") == report["viewer_sha256"], "wrong photo set")
        for kind, data in report["views"].items():
            photo = views / (kind + ".png")
            require(photo.parent == views and digest(photo) == data["sha256"], "changed projection")
            files["views/" + photo.name] = photo
        for key in ("index.html", "views.json"):
            files["views/" + key] = views / key
    meta = dict(format="minechip/two-worlds-1", top=a["top"], java="26.4", base=io.BASE,
                status="CLOSED", performance="see independent ABBA and BAAB receipts",
                pins=len(pins["contacts"]), y=pins["y"], frame=sign["frame_blocks"],
                boards={label: dict(blocks=board["blocks"], size=board["size"], volume=board["volume"],
                                    loaded=board["chunks"], placement=record["construction"]["chunks"],
                                    period_gt=board.get("period_gt"), signoff=board["signoff_sha256"],
                                    archive=board["archive_sha256"])
                        for label, board, record in (("bare", a, left), ("packaged", b, right))})
    readme = [
        f"MineChip · {a['top']} · Java 26.4", "",
        "完整解压本包，打开 pads/index.html 查看接点和引线延迟。",
        f"成品有 {meta['pins']} 个接点，统一位于 Y={meta['y']}，被动框架共 {meta['frame']} 块。",
        "打开 views/index.html 比较同尺度的三个实物。" if views else "",
        "", "bare 是功能裸片。packaged 是带引线和镂空框架的成品。",
        "每种版本的 world 目录包含独立验收的世界 ZIP，请将目标世界解压到新的保存目录。",
        "exports 目录含投影和结构文件。施工前请先查看同目录的 construction.txt。",
        "两版顶层名称相同，请分开使用，避免覆盖已有存档或交叉使用数据包。",
        "", "双轮 CLOSED 只说明功能与重载通过。性能裁决请另查同一签核摘要的对照报告。",
        "manifest.json 中的 loaded 为 Java 验证加载数，placement 为施工命令的矩形范围。",
    ]
    issued = {k: dict(bytes=p.stat().st_size, sha256=digest(p)) for k, p in files.items()}
    meta["files"] = issued
    with ZipFile(dest, "x", allowZip64=True) as z:
        z.writestr(kit._entry("README.txt"), ("\r\n".join(readme)+"\r\n").encode("utf-8-sig"))
        z.writestr(kit._entry("manifest.json"), kit._text(meta))
        for key, path in sorted(files.items()):
            require(not path.is_symlink(), "redirected product member")
            z.writestr(kit._entry(key), path.read_bytes())
    with ZipFile(dest) as z:
        require(z.testzip() is None and len(z.infolist()) == len(issued)+2 and
                json.loads(z.read("manifest.json")) == meta
                and all(z.getinfo(k).file_size == info["bytes"]
                        and sha256(z.read(k)).hexdigest() == info["sha256"]
                        for k, info in issued.items()), "changed product archive")
    return io.freeze(dest.with_suffix(".sha256.json"),
                     dict(bytes=dest.stat().st_size, sha256=digest(dest), boards=meta["boards"]), False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=Path)
    for role in ("bare", "bare-release", "package", "package-release", "guide", "views"):
        parser.add_argument("--" + role, type=Path, required=role != "views")
    print(collect(**vars(parser.parse_args(argv))))


if __name__ == "__main__":
    main()
