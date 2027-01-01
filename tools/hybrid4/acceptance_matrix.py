"""Summarize reviewed evidence across designs without electing the best take.

The input is the review database after per-kit, per-trial and per-crossover
verification. Design names appear only in this published acceptance checklist.
This module is deliberately independent of the mapping and routing code.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import csv
from io import StringIO
import re

from tools.weave3_micro.meter import require

from . import lab_io as io

COMPONENTS = ("alu-8", "alu-32", "ram", "rf", "rom", "bridge")
FAMILIES = ("combinational", "controller", "array", "generated-banks",
            "microcontroller", "bit-serial", "pipelined", "rv32")
PROCESSORS = {"microcontroller": "medium", "rv32": "full"}
ORDERS = ("ABBA", "BAAB")
FORMAT = "minechip/acceptance-matrix-1"
MEASURED = {"meter": ("bare", "package"), "packaging": ("bare", "package"),
            "reference": ("bare",), "finished": ("package",)}


def _fingerprint(value):
    require(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value),
            "missing or malformed acceptance fingerprint")
    return value


def _counts(record):
    selected = []
    used = set()
    for group in record["attempts"]:
        sequence = "".join(r["board"] for r in group["rows"])
        require(sequence in ORDERS and group["id"].startswith(sequence + "-")
                and type(group["valid"]) is bool, "missing crossed order or invalid label")
        for row in group["rows"]:
            require(row["take"] and row["take"] not in used, "same launch credited more than once")
            used.add(row["take"])
        if group["valid"]:
            require(all(r["clean"] is True for r in group["rows"])
                    and set(group["jitter"]) == {"A", "B"}
                    and all(0 <= v <= .1 for v in group["jitter"].values()),
                    "unsupported clean timing claim")
            selected.append(sequence)
    require(tuple(selected) == ORDERS and record["gates"]
            and all(type(v) is bool for v in record["gates"].values())
            and record["status"] == ("PASS" if all(record["gates"].values()) else "REDESIGN"),
            "missing valid order or gate disagrees with disposition")
    return used


def _hardware(board, samples, owners):
    family, role = board["family"], board["role"]
    require(family in FAMILIES and role == PROCESSORS.get(family, "family"),
            "design is listed in the wrong qualification tier")
    a, b = (board["devices"][k] for k in ("bare", "package"))
    worlds = {}
    for side, device in (("bare", a), ("package", b)):
        identity = tuple(_fingerprint(device.get(k)) for k in ("signoff_sha256", "archive_sha256"))
        require(owners.setdefault(identity, (family, side)) == (family, side),
                "a measured world was credited to another family or physical role")
        worlds[side] = identity
    geometry = board["geometry"]
    require(all(d["status"] == "CLOSED" and d["loads"] == 2 and
                d["checked_bits"] == d["state_bits"] + d["output_bits"] > 0 for d in (a, b))
            and a["checked_bits"] == b["checked_bits"] and board["identifiers"] > 0,
            "incomplete default compile, proof or reload")
    require(a["io_contacts"] == b["io_contacts"] == board["contacts"] == len(board["pins"])
            and b["pin_y"] == [board["y"]] and board["contacts"] > 0
            and b["chunks"] <= a["chunks"]
            and a["blocks"] == geometry["bare"]["blocks"]
            and b["blocks"] == geometry["finished"]["blocks"]
            == geometry["wired"]["blocks"] + geometry["frame"]
            and geometry["frame"] > 0
            and geometry["finished"]["loaded_chunks"] == geometry["wired"]["loaded_chunks"]
            <= geometry["bare"]["loaded_chunks"], "unaccounted material, pins or chunk")
    if role in ("full", "medium"):
        require(board["blind"] == {"status": "PASS", "edges": 40}
                and a["skew_gt"] == b["skew_gt"] == 0 and a["socket_bits"] == b["socket_bits"] > 0
                and set(board["views"]) >= {"plan", "side", "elevation"} and board["scale"] > 0,
                "missing paired flash, timing or projection")
    if role == "full":
        require(board["identifiers"] == 247 and type(board["repeat"]) is int
                and (a["checked_bits"], a["socket_bits"]) == (1803, 1809)
                and type(board["shapes"]) is bool, "incomplete CPU repeat or proof")
    modes = ["meter"] if role == "family" else ["reference", "packaging", "finished"]
    require(set(board["trials"]) == set(modes), "missing comparison on a default board")
    attempts = {}
    for mode in modes:
        t = board["trials"][mode]
        launches = _counts(t)
        header = _fingerprint(t.get("header"))
        receipt = _fingerprint(t.get("receipt_sha256"))
        # A package revision may reuse its exact original bare reference. Bind
        # only the sides that actually ran in the corresponding comparison.
        scope = dict(family=family, mode=mode, receipt=receipt, launches=launches,
                     worlds=[worlds[k] for k in MEASURED[mode]], observation=io.sha(t))
        require(samples.setdefault(header, scope) == scope,
                "a single measurement header has conflicting observations")
        attempts[mode] = dict(status=t["status"], header_sha256=header, receipt_sha256=receipt,
                              launches=len(launches), retained=8,
                              failed_gates=[key for key, passed in t["gates"].items() if not passed])
    outcome = all(m["status"] == "PASS" for m in attempts.values()) and board.get("shapes", True)
    require(board["grade"] == ("PASS" if outcome else "REDESIGN"), "inconsistent whole-board grade")
    return dict(family=family, top=board["top"], kit=board["kit"], name=board["name"],
                bare=a["blocks"], package=b["blocks"], frame=geometry["frame"],
                bare_loads=a["loads"], package_loads=b["loads"], checked=b["checked_bits"],
                socket=b.get("socket_bits"), terminals=board["contacts"], y=board["y"],
                identifiers=board["identifiers"], comparisons=attempts,
                bare_world=a["archive_sha256"], package_world=b["archive_sha256"],
                product=board.get("product"), verdict=board["grade"])


def summarize(db):
    """Report partial coverage explicitly. Independent losses always remain visible."""
    require(db["baseline"] == io.BASE, "different acceptance baseline")
    samples, owners, rows = {}, {}, []
    for item in db["boards"]:
        if item["default"]:
            rows.append(_hardware(item, samples, owners))
    unique, receipts = set(), set()
    for scope in samples.values():
        ids = scope["launches"]
        require(scope["receipt"] not in receipts, "one timing receipt has two measurement headers")
        receipts.add(scope["receipt"])
        require(not unique.intersection(ids), "a launch was counted under two comparisons")
        unique.update(ids)
    seen = {row["family"] for row in rows}
    missed = [k for k in FAMILIES if k not in seen]
    components = {k: db["parts"].get(k, {}).get("status", "MISSING") for k in COMPONENTS}
    shipped = [row["name"] for row in rows if not row["product"]]
    complete = not (missed or shipped) and all(v == "PASS" for v in components.values())
    grade = "REDESIGN" if any(r["verdict"] == "REDESIGN" for r in rows) else (
        "PASS" if complete else "DEFER")
    return dict(format=FORMAT, baseline=io.BASE, catalog=db["catalog"], components=components,
                hardware=rows, trial_statuses=dict(sorted(Counter(t["status"] for t in db["entries"]).items())),
                distinct_families=len(seen), missing_families=missed, missing_products=shipped,
                complete_evidence=complete, disposition=grade, default_comparisons=len(samples),
                default_launches=len(unique), scored_launches=8*len(samples),
                invalid_launches=len(unique)-8*len(samples))


def sheet(summary):
    """One row per observation with hashes of the two exact deliverable saves."""
    require(summary["format"] == FORMAT, "unrecognized matrix")
    output = StringIO(newline="")
    writer = csv.writer(output)
    fields = ("family", "top", "kit", "name", "bare", "package", "frame", "bare_loads",
              "package_loads", "checked", "socket", "terminals", "y", "identifiers", "verdict")
    writer.writerow((*fields, "comparison", "status", "launches", "retained", "failed_gates",
                     "bare_world_sha256", "package_world_sha256", "product_sha256"))
    for row in summary["hardware"]:
        for key, record in row["comparisons"].items():
            values = [row[k] for k in fields] + [
                key, record["status"], record["launches"], record["retained"],
                " ".join(record["failed_gates"]), row["bare_world"], row["package_world"],
                (row["product"] or {}).get("sha256", ""),
            ]
            writer.writerow(["'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "-", "+", "@"))
                             else v for v in values])
    return output.getvalue().encode("utf-8-sig")


def main(argv=None):
    import argparse

    from . import review_book
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("catalog", "products", "dest"):
        p.add_argument(arg, type=Path)
    opts = p.parse_args(argv)
    result = summarize(review_book.books(opts.catalog, opts.products))
    opts.dest.mkdir(parents=True, exist_ok=False)
    io.freeze(opts.dest / "acceptance.json", result, False)
    (opts.dest / "acceptance.csv").write_bytes(sheet(result))
    print(result["disposition"], result["distinct_families"], result["default_launches"])


if __name__ == "__main__":
    main()
