"""Check the MineChip HTTP responses against raw game logs and exported worlds.

Only GET requests to a loopback workbench are made. With no --origin we open
a temporary, read-only test session using the same code as the local launcher.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import nullcontext
import csv
import hashlib
import json
from pathlib import Path
import re
import urllib.request

from benchmarks.studio.check import workbench
from benchmarks.studio.templates import need
from rededa import studio

ROOT = Path(__file__).resolve().parents[2]


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Reader:
    def __init__(self, origin):
        self.origin = origin.rstrip("/")
        need(
            re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", self.origin),
            "use a loopback origin",
        )
        self.session = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect
        )

    def get(self, url, expected=None):
        need(
            url.startswith("/") and ".." not in url and "//" not in url,
            "invalid project URL",
        )
        with self.session.open(self.origin + url, timeout=90) as response:
            need(
                response.status == 200 and response.geturl() == self.origin + url,
                "unexpected response",
            )
            if expected is None:
                return json.load(response)
            need(
                expected.resolve().is_relative_to(ROOT) and studio.safe(expected),
                "untrusted path",
            )
            with expected.open("rb") as stream:
                need(
                    hashlib.file_digest(response, "sha256").digest()
                    == hashlib.file_digest(stream, "sha256").digest(),
                    "download differs from " + str(expected.relative_to(ROOT)),
                )


def check_trace(folder, data, is_clock, pins):
    """Match the physical pin sequence, not a sorted list of RTL labels."""
    name = folder.name
    prefix = (folder / "test.txt").read_text(encoding="utf8").splitlines()
    for key, kinds, keyword in (
        ("inputs", ("input", "clock"), "in"),
        ("outputs", ("output",), "out"),
    ):
        contacts = {p["name"]: p["contact"] for p in pins if p["kind"] in kinds}
        order = data[key]
        need(
            len(order) == len(contacts) and set(order) == contacts.keys(),
            f"{name} {key}: pin names",
        )
        driven = [
            list(map(int, r.split()[1:4]))
            for r in prefix
            if r.startswith(keyword + " ")
        ]
        need([contacts[k] for k in order] == driven, f"{name} {key}: pin-drive order")

    kind = "clock" if is_clock else "manual"
    need(data["kind"] == kind, name + ": wrong trace selection")
    points = data["points"]
    file = "run-trace.csv" if is_clock else "reloaded.csv"
    tick = "sample_gt" if is_clock else "tick"
    with (folder / file).open(encoding="utf-8-sig", newline="") as stream:
        for index, (row, point) in enumerate(
            zip(csv.DictReader(stream), points, strict=True)
        ):
            need(
                row["status"] == "PASS"
                and row["observed"] == row["expected"] == point["bits"]
                and row["inputs"] == point["drive"]
                and int(row[tick]) == point["tick"]
                and point["sample"] == index + 1
                and point["index"] == index,
                f"{name} {kind}: data row {index + 1}",
            )
            if is_clock:
                need(
                    row["segment"] == point["phase"] and row["run"] == point["run"],
                    f"{name} {kind}: run controls at {index + 1}",
                )
    return len(points)


def audit(reader, template=False):
    prefix = "tpl_" if template else "v2_"
    folder = ROOT / "build" / ("template-validation" if template else "v2")
    api = "/api/template-projects" if template else "/api/projects"
    items = {p["id"]: p for p in reader.get(api)["projects"] if p["origin"] == "v2"}
    catalog = json.loads((folder / "catalog.json").read_bytes())
    counts = Counter()
    for row in catalog:
        top = row["name"]
        directory = ROOT / row["folder"]
        need(directory.parent == folder, "mismatched catalog entry")
        pid = prefix + directory.name
        base = "/api/projects/" + pid
        item = items[pid]
        detail = reader.get(base)
        receipt = detail["signoff"]
        need(
            item["top"] == top
            and item["closure"] == "CLOSED"
            and item["status"] == "verified",
            top,
        )
        need(
            receipt["archive_sha256"] == row["archive_sha256"]
            and receipt["formal"]["checked_bits"] == row["proof_bits"]
            and item == detail["project"],
            top + ": detail/list mismatch",
        )
        reader.get(item["zipUrl"], directory / (top + ".zip"))
        reader.get(item["viewerUrl"], directory / "index.html")
        for field, filename in (
            ("libraryUrl", "exports/macros.zip"),
            ("macroUrl", "macro.html"),
        ):
            if item.get(field):
                reader.get(item[field], directory / filename)
                counts[field] += 1
        pins = reader.get(base + "/pads")["pads"]
        need(
            len(pins) == row["contacts"] and sum(p["nc"] for p in pins) == row["nc"],
            top + ": pin count",
        )
        counts["pins"] += len(pins)
        default = reader.get(base + "/trace")
        clock = bool(row["automatic_edges"])
        if clock:
            need(item["hasManualTrace"], top + ": no manual selector")
            n = check_trace(directory, default, True, pins)
            need(
                n == default["total"] == row["automatic_edges"],
                top + ": missing clock edges",
            )
            counts["clock"] += n
        manual = reader.get(base + "/manual") if clock else default
        n = check_trace(directory, manual, False, pins)
        need(
            n == manual["total"] == row["data_tests"] // row["loads"],
            top + ": missing vectors",
        )
        counts["manual"] += n
        need(len(detail["photos"]) == row["photos"], top + ": missing shots")
        for shot in detail["photos"]:
            reader.get(shot["url"], directory / (shot["id"] + ".png"))
            counts["images"] += 1
        if detail.get("photoFrame"):
            frame = detail["photoFrame"]
            point = manual["points"][frame["sample"] - 1]
            need(
                point["drive"] == frame["inputs"] and point["bits"] == frame["bits"],
                top + ": photo does not match the manual replay",
            )
            counts["frames"] += 1
        if detail["search"]:
            need(
                len(detail["search"]["rows"]) == row["comparison_rows"],
                top + ": missing candidates",
            )
            counts["candidates"] += row["comparison_rows"]
        counts["worlds"] += 1
        if not counts["worlds"] % 5:
            print(folder.name, dict(counts), flush=True)
    return counts


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--origin", help="check a running instance, e.g. http://127.0.0.1:8765"
    )
    parser.add_argument(
        "--templates", action="store_true", help="include the current template library"
    )
    options = parser.parse_args(args)
    with nullcontext(options.origin) if options.origin else workbench() as url:
        reader = Reader(url)
        need(
            len(reader.get("/api/templates")["templates"]) == len(studio.TEMPLATES),
            "template catalog",
        )
        reader.get(
            "/memory/exports/macros.zip", ROOT / "build/memory-pdk/exports/macros.zip"
        )
        print("PASS projects", dict(audit(reader)), flush=True)
        if options.templates:
            print("PASS templates", dict(audit(reader, True)), flush=True)


if __name__ == "__main__":
    main()
