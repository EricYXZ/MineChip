"""Create an offline HTML review of the issued evidence, using real observations only.

This is a viewer, not a second adjudicator. Read the content-addressed ZIPs
and re-aggregate each measured crossover, including all invalid attempts.
No path in a board input becomes an unescaped HTML or script fragment.
"""

from __future__ import annotations

import argparse
from base64 import b64encode
from hashlib import sha256
import json
from pathlib import Path
from zipfile import ZipFile

from minechip.paths import WEB
from tools.weave3_micro.meter import digest, require
from . import chip_lab, evidence_kit as kit, family_meter, lab_io as io


def _uri(data, mime):
    return "data:" + mime + ";base64," + b64encode(data).decode("ascii")


def _body(archive, name, checksum):
    raw = archive.read(kit._safe(name))
    require(sha256(raw).hexdigest() == checksum, "substituted review data")
    return raw


def _timing(header, value):
    """Recompute exact totals rather than averaging four rounded rates."""
    family = header["mode"] == "family-packaging"
    groups = value["groups"]
    function = family_meter.aggregate if family else chip_lab.aggregate
    rebuilt = function(header, groups)
    require(all(value[k] == v for k, v in rebuilt.items()), "unsubstantiated measurement summary")
    attempts, clean = [], []
    for g in groups:
        rows = []
        for r in g["runs"]:
            rows.append({key: r[key] for key in (
                "board", "ticks", "elapsed_ns", "changes", "neighbor_calls", "clean",
                "start_utc", "end_utc", "take", "peak", "units" if family else "edges",
            )})
        attempts.append(dict(id=g["id"], valid=g["valid"], jitter=g["jitter"], rows=rows))
        if g["valid"]:
            clean.extend(rows)
    require(len(clean) == 8 and "".join(r["board"] for r in clean) == "ABBABAAB"
            and all(row["clean"] for row in clean), "unpaired experiment")
    return dict(status=value["status"], mode=header["mode"], metrics=value["metrics"],
                gates=value["gates"], attempts=attempts, recorded=value["last_utc"],
                header=value["header_sha256"])


def _board(archive, ledger, spec, alias, key):
    binds = spec["bindings"]
    summary = spec["report"]

    def path(kind):
        return ledger["trials"][binds[kind]]

    def part(kind, filename, checksum):
        return _body(archive, path(kind)["path"] + "/" + filename, checksum)

    def read(kind):
        rec = path(kind)
        return json.loads(part(kind, kit.RECEIPTS[rec["protocol"]], rec["sha256"]))

    releases = {}
    for label in ("bare", "package"):
        data = read(label)
        board = data["board"]
        require(data["clean"] and data["status"] == board["status"] == "CLOSED"
                and board["loads"] == 2, "board is not a released snapshot")
        fields = ("top", "status", "blocks", "volume", "size", "loads", "delay_rt", "pin_y",
                  "io_contacts", "samples_per_load", "state_bits", "output_bits", "checked_bits",
                  "socket_bits", "skew_gt", "period_gt", "chunks", "forwarding_fraction",
                  "formal_fraction", "signoff_sha256", "layout_sha256", "archive_sha256")
        releases[label] = {k: board[k] for k in fields if k in board}
        if board.get("census", {}).get("physical"):
            physical = board["census"]["physical"]
            releases[label]["physical"] = {
                k: {field: physical[k][field] for field in ("nodes", "forwarding", "classes")}
                for k in ("binary", "strength")}
    actual = releases["package"]
    require(actual["pin_y"] == [summary["y"]] and actual["top"] == summary["top"]
            and actual["blocks"] == summary["geometry"]["finished"]["blocks"]
            and actual["io_contacts"] == summary["terminals"], "product labels are stale")
    row = dict(name=alias, kit=key, role=binds["role"], top=summary["top"], grade=summary["status"],
               devices=releases, geometry=summary["geometry"], identifiers=summary["identifiers"],
               contacts=summary["terminals"], y=summary["y"], trials={}, views={},
               default="public_match" in binds or "postroute" not in binds)
    if "blind_package" in binds:
        blind = read("blind_package")
        require(blind["signoff_sha256"] == actual["signoff_sha256"], "wrong blind release")
        row["blind"] = dict(status=blind["status"], edges=blind["edges"])
    if "hash_seed" in binds:
        row["repeat"] = read("hash_seed")["hash_seed"]
    for mode in ("finished", "reference", "packaging", "meter"):
        if mode not in binds:
            continue
        value = read(mode)
        header = json.loads(part(mode, "header.json", value["header_sha256"]))
        selected = "bare" if mode == "reference" else "package"
        require(header["boards"]["B"]["signoff_sha256"] == releases[selected]["signoff_sha256"],
                "wrong board for measured throughput")
        row["trials"][mode] = _timing(header, value)
    if binds["role"] == "full":
        row["shapes"] = summary["shape_gate"]
    if "views" in binds:
        index = read("views")
        require([b["signoff_sha256"] for b in index["boards"][1:]]
                == [b["signoff_sha256"] for b in releases.values()], "renders of different boards")
        for tag, meta in index["views"].items():
            row["views"][tag] = _uri(part("views", tag + ".png", meta["sha256"]), "image/png")
        row["scale"] = index["scale"]
        row["plates"] = [{k: board[k] for k in ("size", "blocks")} for board in index["boards"]]
    if "pins" in binds:
        data = read("pins")
        require(data["signoff"] == actual["signoff_sha256"] and len(data["contacts"]) == row["contacts"],
                "wrong pad guide")
        row["pins"] = data["contacts"]
    return row


def books(catalog, products):
    """One entry per distinct measured package. Keep all linked earlier decisions."""
    catalog = Path(catalog)
    source = io.read(catalog)
    issued, ledger_rows, matched, parts = {}, [], {}, {}
    for key, volume in source["archives"].items():
        file = catalog.parent.parent / kit._safe(volume["file"])
        require(digest(file) == volume["sha256"] and not volume["draft"]
                and volume["baseline"] == io.BASE, "draft or changed input")
        with ZipFile(file) as z:
            manifest = json.loads(_body(z, "manifest.json", volume["manifest_sha256"]))
            ledger = json.loads(_body(z, "trials.json", manifest["files"]["trials.json"]["sha256"]))
            require(ledger["base"] == io.BASE == manifest["baseline"]
                    and manifest["commit"] == volume["commit"], "wrong review baseline")
            issued[key] = {name: volume[name] for name in ("file", "sha256", "commit", "bytes", "members")}
            for alias, t in ledger["trials"].items():
                ledger_rows.append(dict(kit=key, name=alias, mode=t["protocol"], status=t["status"],
                                        sha=t["sha256"], path=t["path"]))
                if t["protocol"] == "components":
                    result = json.loads(_body(z, t["path"] + "/stage1.json", t["sha256"]))
                    require(result["qualified"] == 6 and result["baseline"]["base"] == io.BASE,
                            "incomplete component campaign")
                    parts = result["components"]
            for alias, spec in ledger.get("links", {}).items():
                row = _board(z, ledger, spec, alias, key)
                fingerprint = row["devices"]["package"]["signoff_sha256"]
                if fingerprint not in matched or "public_match" in spec["bindings"]:
                    matched[fingerprint] = row
    for file in sorted(Path(products).glob("*.zip")):
        meta = io.read(file.with_suffix(".sha256.json"))
        require(meta["sha256"] == digest(file), "modified construction product")
        with ZipFile(file) as z:
            header = json.loads(z.read("manifest.json"))
        if header["format"] != "minechip/two-worlds-1":
            continue
        item = matched.get(header["boards"]["packaged"]["signoff"])
        if item is not None:
            require(header["boards"] == meta["boards"] and
                    header["boards"]["bare"]["signoff"] == item["devices"]["bare"]["signoff_sha256"],
                    "product mismatch")
            item["product"] = dict(file=file.name, sha256=meta["sha256"])
    boards = sorted(matched.values(), key=lambda r: (
        {"full": 0, "medium": 1, "family": 2}[r["role"]], "finished" not in r["trials"],
        not r["default"], r["top"], r["name"]))
    require(boards and all(row["trials"] for row in boards), "at least one complete comparison required")
    return dict(format="minechip/review-1", baseline=io.BASE, boards=boards, entries=ledger_rows,
                kits=issued, parts=parts, catalog=digest(catalog))


def render(data):
    from importlib.resources import files

    assets = files("tools.hybrid4").joinpath("viewer")
    page = assets.joinpath("review.html").read_text(encoding="utf8")
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (page.replace("@@STYLE@@", assets.joinpath("review.css").read_text(encoding="utf8"))
            .replace("@@SCRIPT@@", assets.joinpath("review.js").read_text(encoding="utf8"))
            .replace("@@FONT@@", _uri((WEB / "Geist.woff2").read_bytes(), "font/woff2"))
            .replace("@@LOGO@@", _uri((WEB / "minechip-mark.svg").read_bytes(), "image/svg+xml"))
            .replace("@@DATA@@", text.replace("<", r"\u003c"))).encode("utf8")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("catalog", type=Path)
    p.add_argument("products", type=Path)
    p.add_argument("dest", type=Path)
    args = p.parse_args(argv)
    data = books(args.catalog, args.products)
    page = render(data)
    args.dest.parent.mkdir(parents=True, exist_ok=True)
    with args.dest.open("xb") as f:
        f.write(page)
    print("REVIEW", digest(args.dest), len(data["boards"]), "boards", len(data["entries"]), "trials")


if __name__ == "__main__":
    main()
