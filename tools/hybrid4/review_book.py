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
import re
from zipfile import ZipFile

from minechip.paths import ROOT, WEB
from tools.weave3_micro.meter import digest, require
from . import chip_lab, evidence_kit as kit, family_meter, generation_table, lab_io as io


def _uri(data, mime):
    return "data:" + mime + ";base64," + b64encode(data).decode("ascii")


def _body(archive, name, checksum):
    raw = archive.read(kit._safe(name))
    require(sha256(raw).hexdigest() == checksum, "substituted review data")
    return raw


def _world_key(boards):
    """The two signed projects and the two actual Java archives, in order."""
    require(isinstance(boards, dict) and all(isinstance(boards.get(k), dict)
            for k in ("bare", "packaged")), "missing world pair")
    values = tuple(boards[side].get(field) for side in ("bare", "packaged")
                   for field in ("signoff", "archive"))
    require(all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v) for v in values),
            "invalid world or signoff digest")
    return values


def _worlds(row):
    return {side: dict(signoff=row["devices"][role]["signoff_sha256"],
                       archive=row["devices"][role]["archive_sha256"])
            for side, role in (("bare", "bare"), ("packaged", "package"))}


def _observation(row):
    """Keep each decision addressable even when it shares a construction ZIP."""
    return dict(kit=row["kit"], name=row["name"], aliases=row["aliases"], role=row["role"],
                family=row["family"], top=row["top"],
                default=row["default"], grade=row["grade"],
                trials={mode: dict(status=trial["status"], header_sha256=trial["header"],
                                   receipt_sha256=trial["receipt_sha256"])
                        for mode, trial in row["trials"].items()})


def _check_meter_worlds(mode, boards, releases):
    expected = {"B": "bare" if mode == "reference" else "package"}
    if mode in ("packaging", "meter"):
        expected["A"] = "bare"
    require(all(boards[side][field] == releases[role][field]
                for side, role in expected.items() for field in ("signoff_sha256", "archive_sha256")),
            "wrong board or world for measured throughput")


def _timing(header, value):
    """Recompute exact totals rather than averaging four rounded rates."""
    family = header["mode"] == "family-packaging"
    meter = family_meter if family else chip_lab
    require(header["orders"] == ["ABBA", "BAAB"] and header["max_jitter"] == "1/10"
            and type(header["max_attempts"]) is int and 1 <= header["max_attempts"] <= 999,
            "different measurement protocol")
    groups = []
    position, attempt = 0, 1
    for saved in value["groups"]:
        require(position < len(header["orders"]) and attempt <= header["max_attempts"],
                "surplus measurement after the first valid group")
        order = header["orders"][position]
        item = dict(id=f"{order}-{attempt:03d}", **meter.group(order, saved["runs"]))
        require(io.sha(item) == io.sha(saved) and all(type(r["clean"]) is bool for r in item["runs"]),
                "changed order, group classification or jitter")
        groups.append(item)
        if item["valid"]:
            position += 1
            attempt = 1
        else:
            attempt += 1
    require(position == 2, "missing first valid measurement")
    rebuilt = meter.aggregate(header, groups)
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


def _count_row(board):
    """Keep the reference's old Boolean metric alongside the common site metric."""
    from .physical_delta import _census

    census = _census(board)
    result = {}
    for field in ("electrical", "proof"):
        row = census[field]
        result[field] = {k: row[k] for k in ("nodes", "forwarding", "fraction")}
    result["split"] = [
        census[lane]["classes"].get(op, 0)
        for lane, op in (("binary", "BUF"), ("binary", "NOT"), ("strength", "BUF4"))
    ]
    result["remove"] = census["unary_only"][0]["remove_at_least"]
    return result


def _board(archive, ledger, spec, alias, key, files):
    binds = spec["bindings"]
    summary = spec["report"]

    def path(kind):
        return ledger["trials"][binds[kind]]

    def part(kind, filename, checksum):
        return _body(archive, path(kind)["path"] + "/" + filename, checksum)

    def read(kind):
        rec = path(kind)
        return json.loads(part(kind, kit.RECEIPTS[rec["protocol"]], rec["sha256"]))

    releases, closed = {}, {}
    for label in ("bare", "package"):
        data = read(label)
        board = closed[label] = data["board"]
        require(data["clean"] and data["status"] == board["status"] == "CLOSED"
                and board["loads"] == 2, "board is not a released snapshot")
        fields = ("top", "status", "blocks", "volume", "size", "loads", "delay_rt", "pin_y",
                  "io_contacts", "samples_per_load", "state_bits", "output_bits", "checked_bits",
                  "socket_bits", "skew_gt", "period_gt", "chunks", "forwarding_fraction",
                  "formal_fraction", "signoff_sha256", "layout_sha256", "archive_sha256",
                  "closure_sha256", "snapshot_sha256", "physical_graph_sha256")
        releases[label] = {k: board[k] for k in fields if k in board}
        releases[label]["release_sha256"] = path(label)["sha256"]
        if board.get("census", {}).get("physical"):
            physical = board["census"]["physical"]
            releases[label]["physical"] = {
                k: {field: physical[k][field] for field in ("nodes", "forwarding", "classes")}
                for k in ("binary", "strength")}
    actual = releases["package"]
    require(actual["pin_y"] == [summary["y"]] and actual["top"] == summary["top"]
            and actual["blocks"] == summary["geometry"]["finished"]["blocks"]
            and actual["io_contacts"] == summary["terminals"], "product labels are stale")
    row = dict(name=alias, kit=key, role=binds["role"], family=summary["family"],
               top=summary["top"], grade=summary["status"],
               devices=releases, geometry=summary["geometry"], identifiers=summary["identifiers"],
               contacts=summary["terminals"], y=summary["y"], trials={}, views={},
               default="public_match" in binds or binds["role"] != "medium")
    if "blind_package" in binds:
        from . import rom_review

        def rom(label):
            kind = "blind_" + label

            def get(relative):
                name = kit._safe(path(kind)["path"] + "/" + relative)
                return _body(archive, name, files[name]["sha256"])

            return rom_review.inspect(get, read(kind), releases[label])

        blind = read("blind_package")
        require(blind["signoff_sha256"] == actual["signoff_sha256"]
                and blind["master_sha256"] == actual["archive_sha256"], "wrong blind release")
        row["blind"] = dict(status=blind["status"], edges=blind["edges"])
        row["rom"] = rom_review.pair(rom("bare"), rom("package"))
    if "hash_seed" in binds:
        row["repeat"] = read("hash_seed")["hash_seed"]
    heads, results = {}, {}
    for mode in ("finished", "reference", "packaging", "meter"):
        if mode not in binds:
            continue
        value = read(mode)
        header = json.loads(part(mode, "header.json", value["header_sha256"]))
        _check_meter_worlds(mode, header["boards"], releases)
        if binds["role"] == "full":
            require(header["mode"] == ("packaging" if mode == "packaging" else "baseline")
                    and header["game"] == "Java 26.4" and header["base"] == io.BASE
                    and header["edges"] == 240 and header["split"] == 120, "wrong CPU experiment")
        heads[mode], results[mode] = header["boards"], value
        if mode == "reference" and all("census" in x for x in header["boards"].values()):
            row["census"] = [_count_row(header["boards"][side]) for side in "AB"]
            row["census"].append(_count_row(read("package")["board"]))
        row["trials"][mode] = dict(_timing(header, value), receipt_sha256=path(mode)["sha256"])
        for group in value["groups"]:
            filename = kit._safe(path(mode)["path"] + "/" + group["id"] + "/result.json")
            require(io.sha(json.loads(archive.read(filename))) == io.sha(group),
                    "group differs from its own original receipt")
    if binds["role"] == "full":
        row["shapes"] = summary["shape_gate"]
        require(set(heads) == {"finished", "reference", "packaging"}, "missing CPU comparison")
        base = heads["reference"]["A"]
        bare, package = closed["bare"], closed["package"]
        expected = dict(reference={"A": base, "B": bare}, packaging={"A": bare, "B": package},
                        finished={"A": base, "B": package})
        require(io.sha(heads) == io.sha(expected), "different signed CPU worlds")
        row["baseline_signoff_sha256"] = base["signoff_sha256"]
        # Only the digests and checked display data belong in the exported JSON.
        row["_evidence"] = (base, bare, package), results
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


def _record(matched, row):
    """Coalesce aliases only when every displayed observation is identical."""
    previous = matched.setdefault(_world_key(_worlds(row)), [])
    ignored = {"kit", "name", "default", "aliases", "history"}
    for old in previous:
        if ({k: v for k, v in old.items() if k not in ignored}
                != {k: v for k, v in row.items() if k not in ignored}):
            continue
        if "history" in row:
            # An identical receipt can be reissued with edited explanatory prose.
            # Retain both volume digests without counting the launches twice.
            a, b = old["history"], row["history"]
            require(a["previous"] == b["previous"], "conflicting histories for one CPU observation")
            a["sources"].update(b["sources"])
        if row["default"] and not old["default"]:
            old["aliases"].append(dict(name=old["name"], kit=old["kit"]))
            old.update(row)
        else:
            old["aliases"].append(dict(name=row["name"], kit=row["kit"]))
        return
    previous.append(dict(row, aliases=[]))


def _match_products(matched, products):
    unused = []
    for file in sorted(Path(products).glob("*.zip")):
        meta = io.read(file.with_suffix(".sha256.json"))
        require(meta["sha256"] == digest(file), "modified construction product")
        with ZipFile(file) as z:
            header = json.loads(z.read("manifest.json"))
        require(header["format"] == "minechip/two-worlds-1" and header["status"] == "CLOSED"
                and header["base"] == io.BASE and header["boards"] == meta["boards"],
                "unrecognized construction product")
        rows = matched.get(_world_key(header["boards"]), ())
        if not rows:
            unused.append(file.name)
        for item in rows:
            require("product" not in item, "duplicate product for the same pair of worlds")
            item["product"] = dict(file=file.name, sha256=meta["sha256"])
    return unused


def _publication(final):
    """Read a single repository snapshot across all volumes in this review."""
    report_name, summary_name = generation_table.publication_paths()
    path = ROOT / summary_name
    if not final and not path.is_file():
        return None, None
    require(path.is_file(), "missing published CPU summary")
    report = ROOT / report_name
    require(not final or report.is_file(), "missing repository CPU report")
    return path.read_bytes(), report.read_bytes() if final else None


def _history(archive, files, row, publication):
    name, _ = generation_table.publication_paths()
    entry = files.get(name, {})
    require(isinstance(entry, dict) and entry.get("sha256") and archive.namelist().count(name) == 1,
            "missing or ambiguous archived CPU report")
    source = _body(archive, name, entry["sha256"])
    require(entry.get("bytes") == len(source), "wrong archived CPU report size")
    chips, results = row.pop("_evidence")
    history = row["history"] = generation_table.checked(source, row, chips, results)
    history["sources"] = {row["kit"]: history["report_sha256"]}
    summary, report = publication
    row["current"] = bool(summary and generation_table.matches(json.loads(summary), row, chips))
    if row["current"]:
        history["summary_sha256"] = sha256(summary).hexdigest()
        if report is not None:
            current = generation_table.checked(report, row, chips, results)
            require(history["previous"] == current["previous"], "rewritten historical CPU columns")
            history["repository_report_sha256"] = current["report_sha256"]


def books(catalog, products, *, require_products=False):
    """Preserve every distinct measurement, including older decisions on the same hardware."""
    catalog = Path(catalog)
    source = io.read(catalog)
    issued, ledger_rows, matched, parts = {}, [], {}, {}
    publication = None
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
                row = _board(z, ledger, spec, alias, key, manifest["files"])
                if row["role"] == "full":
                    if publication is None:
                        publication = _publication(require_products)
                    _history(z, manifest["files"], row, publication)
                _record(matched, row)
    unused = _match_products(matched, products)
    boards = sorted((r for rows in matched.values() for r in rows), key=lambda r: (
        not r.get("current"), {"full": 0, "medium": 1, "family": 2}[r["role"]],
        "finished" not in r["trials"], not r["default"], r["top"], r["name"]))
    require(boards and all(row["trials"] for row in boards), "at least one complete comparison required")
    if publication is not None:
        current = [r for r in boards if r.get("current") and r["default"]]
        require(len(current) <= 1, "ambiguous published CPU measurement")
        require(current or not require_products, "missing published CPU measurement")
    missing = [dict(boards=_worlds(row), **_observation(row)) for row in boards if "product" not in row]
    if require_products:
        required = [r["kit"] + "/" + r["name"] for r in missing if r["default"]]
        require(not unused and any(row["default"] for row in boards) and not required,
                f"missing or unmatched default products (trials={required}, files={unused})")
    from . import acceptance_matrix

    result = dict(format="minechip/review-1", baseline=io.BASE, boards=boards, entries=ledger_rows,
                  kits=issued, parts=parts, catalog=digest(catalog), unmatched_products=unused,
                  unmatched_boards=missing)
    result["acceptance"] = acceptance_matrix.summarize(result)
    return result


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
