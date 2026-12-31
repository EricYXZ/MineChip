"""Issue a single locally verifiable ZIP64 set of products, reports and offline evidence.

The root page embeds the observed measurements. The actual construction
worlds stay in separate, checksum-bound product ZIPs. The reader beside
the raw evidence includes its own Python runtime. No installed world or
game distribution is copied into the evidence directories.
"""

from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import shutil
from zipfile import ZipFile, ZIP_DEFLATED, ZIP_STORED

from minechip.paths import ROOT
from tools.check_repository import staged
from tools.weave3_micro.meter import digest, require
from . import evidence_kit as kit, lab_io as io, review_book


FORMAT = "minechip/portable-set-1"
INDEX = "inventory.json"
REPORT = "docs/weave4-picorv32-comparison.md"


def _item(name):
    dest = kit._entry(name)
    dest.compress_type = ZIP_STORED if name.endswith((".zip", ".png", ".gz", ".woff2")) else ZIP_DEFLATED
    return dest


def _hash_member(z, name):
    with z.open(name) as stream:
        return file_digest(stream, "sha256").hexdigest()


def _copy(z, entries, name, src, expected=None):
    info = _item(name)
    require(name != INDEX and name.casefold() not in entries, "duplicate release path")
    if isinstance(src, bytes):
        value = sha256(src).hexdigest()
        info.file_size = len(src)
        z.writestr(info, src)
    else:
        require(src.is_file() and not src.is_symlink(), "missing or redirected release input")
        info.file_size = src.stat().st_size
        value = expected if expected is not None else digest(src)
        with z.open(info, "w", force_zip64=info.file_size >= 2**31) as output, src.open("rb") as raw:
            shutil.copyfileobj(raw, output, 2**20)
    require(expected is None or expected == value, "different release input")
    entries[name.casefold()] = dict(name=name, bytes=info.file_size, sha256=value)


def _product(path, pair):
    signed = io.read(path.with_suffix(".sha256.json"))
    require(path.stat().st_size == signed["bytes"] and digest(path) == signed["sha256"]
            == pair["product"]["sha256"], "changed product archive")
    with ZipFile(path) as z:
        header = json.loads(z.read("manifest.json"))
        require(header["format"] == "minechip/two-worlds-1" and header["base"] == io.BASE
                and header["status"] == "CLOSED" and header["boards"] == signed["boards"]
                and header["top"] == pair["top"] and header["y"] == pair["y"]
                and header["pins"] == pair["contacts"], "wrong construction pairing")
        require(len(z.namelist()) == len(header["files"]) + 2 and
                set(z.namelist()) == {"README.txt", "manifest.json", *header["files"]},
                "extra or duplicate construction file")
        for key, item in header["files"].items():
            require(z.getinfo(kit._safe(key)).file_size == item["bytes"]
                    and _hash_member(z, key) == item["sha256"], "bad product member")
        for label, role in (("bare", "bare"), ("packaged", "package")):
            board = pair["devices"][role]
            world = label + "/world/" + header["top"] + ".zip"
            proof = label + "/receipts/signoff.json"
            require(header["boards"][label]["signoff"] == board["signoff_sha256"]
                    and header["boards"][label]["archive"] == board["archive_sha256"]
                    and header["files"].get(world, {}).get("sha256") == board["archive_sha256"]
                    and header["files"].get(proof, {}).get("sha256") == board["signoff_sha256"],
                    "measured and packaged worlds differ")
        needed = {"pads/index.html", "pads/contacts.json"}
        if pair["views"]:
            needed.update(("views/index.html", "views/views.json"))
            needed.update("views/" + tag + ".png" for tag in pair["views"])
        require(needed <= header["files"].keys(), "incomplete product guide or projection")
        pins = json.loads(z.read("pads/contacts.json"))
        require(pins["signoff"] == pair["devices"]["package"]["signoff_sha256"]
                and pins["contacts"] == pair.get("pins"), "unbound product pin guide")
        if pair["views"]:
            from base64 import b64decode

            require(all(z.read("views/" + tag + ".png") == b64decode(uri.split(",", 1)[1], validate=True)
                        for tag, uri in pair["views"].items()), "projection differs from the review")
        return {k: z.read(k) for k in header["files"] if k.startswith(("views/", "pads/"))
                and k.endswith((".png", "/index.html", "contacts.json", "views.json"))}


def _readme(db, head):
    rows = [
        "MineChip · Weave 4 实物与证据", "",
        "请把整包解压到较短的新目录。打开 index.html 离线查看结果，选择设计和比较对象。",
        "开发快照 " + head,
        "已签核基线 " + db["baseline"], "",
        "完整五代对比在 source/" + REPORT + "。",
        "构件记录在 source/docs/weave4-hybrid-qualification.md。",
        "每个产品包都分别包含裸片和成品。解压产品后，请先看 README.txt 和接点图。",
        "CLOSED 表示通过两轮功能验收。性能裁决另列，未净赢的试验没有晋升。",
        "Java 26.4 为原始测量环境，查看报告和重放证据无需安装游戏。",
        "", "有施工包的实物", "",
    ]
    for b in db["boards"]:
        if b.get("product"):
            rows.append(f"{b['top']} · {b['grade']} · {b['contacts']} 个接点 · Y={b['y']} · "
                        f"products/{b['product']['file']}")
    rows.extend(["", "Windows x64 离线复核", "",
                 "先运行 replay/Check.cmd 核对各证据卷，再运行 replay/Replay.cmd 重新计算原裁决。",
                 "逐卷命令见 replay/README.txt。重放成功表示原裁决可复核，淘汰项仍为淘汰。",
                 "原始试验含拒绝和无效记录。没有把不洁净的尝试计入汇总。",
                 "inventory.json 列出本包其他每个文件的长度和 SHA-256。",
                 "对外层 ZIP 使用同名的 .sha256.json 核对文件总长度和摘要。", ""])
    return "\r\n".join(rows).encode("utf-8-sig")


def _source(z, entries, commit):
    require(kit._git("rev-parse", "HEAD") == commit and
            not kit._git("status", "--porcelain", "--untracked-files=normal"), "dirty delivery source")
    for name, content in staged(ROOT):
        _copy(z, entries, "source/" + kit._safe(name), content)
    require(("source/" + REPORT).casefold() in entries, "missing comparison report")
    require(kit._git("rev-parse", "HEAD") == commit and
            not kit._git("status", "--porcelain", "--untracked-files=normal"), "source changed during issue")


def _gates(home, catalog):
    found = []
    for key, value in catalog["archives"].items():
        source = home.parent / kit._safe(value["file"])
        with ZipFile(source) as z:
            ledger = json.loads(z.read("trials.json"))
            for trial in ledger["trials"].values():
                if trial["protocol"] != "repository-gates":
                    continue
                row = json.loads(review_book._body(z, trial["path"] + "/result.json", trial["sha256"]))
                require(row["commit"] == value["commit"] and row["base"] == io.BASE
                        and row["status"] == trial["status"] == "PASS", "unverified check snapshot")
                found.append(dict(kit=key, commit=row["commit"], pytest=row["pytest"], sha256=trial["sha256"]))
    require(len(found) == 1, "a single final repository receipt is required")
    return found[0]


def verify(dest, expected):
    require(digest(dest) == expected, "different delivery SHA-256")
    with ZipFile(dest) as z:
        manifest = json.loads(z.read(INDEX))
        listing = manifest["files"]
        require(manifest["format"] == FORMAT and manifest["baseline"] == io.BASE
                and set(listing).isdisjoint({INDEX.casefold()})
                and len(listing) + 1 == len(z.infolist()), "wrong release or duplicate files")
        names = {INDEX}
        for key, item in listing.items():
            name = kit._safe(item["name"])
            require(name.casefold() == key and z.getinfo(name).file_size == item["bytes"]
                    and _hash_member(z, name) == item["sha256"], "altered release member")
            names.add(name)
        require(names == set(z.namelist()), "missing or unlisted member")
    return manifest


def issue(player, products, dest):
    home, products, dest = (Path(p).resolve() for p in (player, products, dest))
    catalog_file = home / "catalog.json"
    catalog = io.read(catalog_file)
    db = review_book.books(catalog_file, products, require_products=True)
    holder = io.read(home.with_suffix(".sha256.json"))
    full = home.with_suffix(".zip")
    require(digest(full) == holder["sha256"] and holder["catalog"] == digest(catalog_file),
            "unrecognized portable runtime")
    gate = _gates(home, catalog)
    page = review_book.render(dict(db, shipped=True, checks=gate))
    require(not dest.exists() and not dest.with_suffix(".sha256.json").exists()
            and dest.suffix == ".zip", "new ZIP destination required")
    dest.parent.mkdir(parents=True, exist_ok=True)
    entries = {}
    with ZipFile(dest, "x", allowZip64=True, compresslevel=5) as z:
        _copy(z, entries, "index.html", page)
        _copy(z, entries, "README.txt", _readme(db, gate["commit"]))
        with ZipFile(full) as pack:
            require(len(pack.infolist()) == holder["files"], "incorrect runtime inventory")
            for key in pack.namelist():
                prefix = home.name + "/"
                require(key.startswith(prefix), "wrong launcher root")
                name = kit._safe(key[len(prefix):])
                _copy(z, entries, "replay/" + name, pack.read(key), digest(home / name))
        for label, data in catalog["archives"].items():
            source = home.parent / kit._safe(data["file"])
            require(source.name == data["file"] and data["draft"] is False, "draft or misplaced kit")
            _copy(z, entries, "replay/evidence/" + source.name, source, data["sha256"])
            print("EVIDENCE", label, data["bytes"], flush=True)
        issued, copied = [], set()
        for row in db["boards"]:
            if "product" not in row:
                continue
            file = products / kit._safe(row["product"]["file"])
            if file.name in copied:
                continue
            copied.add(file.name)
            for member, body in _product(file, row).items():
                _copy(z, entries, f"guides/{file.stem}/{member}", body)
            _copy(z, entries, "products/" + file.name, file, row["product"]["sha256"])
            issued.append(dict(name=file.name, signoff=row["devices"]["package"]["signoff_sha256"],
                               grade=row["grade"], top=row["top"]))
        _source(z, entries, gate["commit"])
        meta = dict(format=FORMAT, baseline=io.BASE, gates=gate, products=issued, files=entries)
        z.writestr(_item(INDEX), kit._text(meta))
    stamp = digest(dest)
    require(verify(dest, stamp) == meta, "delivery inventory did not round-trip")
    return io.freeze(dest.with_suffix(".sha256.json"),
                     dict(format=FORMAT, commit=gate["commit"], bytes=dest.stat().st_size, sha256=stamp,
                          kits=len(catalog["archives"]), products=issued, members=len(entries)+1), False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("player", type=Path)
    parser.add_argument("products", type=Path)
    parser.add_argument("dest", type=Path)
    print(issue(**vars(parser.parse_args(argv))))


if __name__ == "__main__":
    main()
