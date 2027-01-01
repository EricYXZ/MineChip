"""Portable summary of the published CPU evidence for a source checkout.

Read all clean and rejected groups, the original host logs, activity
segments and the blind ROM traces. A summary preserves the hashes of the
GT streams. It cannot replace a full replay of those streams, world
snapshots, or independent RedProof traces in the portable evidence set.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import re
from zipfile import ZipFile

from minechip.paths import ROOT
from tools.quiet_host import clean_record
from tools.weave3_micro.meter import digest, require
from . import chip_lab_board as boards, chip_views, evidence_kit as kit, generation_table
from . import joint_receipt as joint, lab_io as io, physical_delta, published_tables, review_book, rom_review

DEFAULT = boards.PUBLISHED.parent / "weave4"
REPORT = ROOT / "docs" / f"weave4-{DEFAULT.parent.name}-comparison.md"
FORMAT = "minechip/measured-cpu-summary-1"
ART = ("views/index.html", "guide/index.html", "guide/contacts.json", "views/views.json",
       *("views/" + v + ".png" for v in chip_views.VIEWS))
VOLUMES = ("take-0.zip", "take-1.zip", "take-2.zip", "take-3.zip")


def _volume(key):
    prefix = key.partition("/")[0]
    modes = physical_delta.COMPARISONS
    return VOLUMES[1 + modes.index(prefix) if prefix in modes else 0]


class Reader:
    """Use the exact same selection and checks when publishing and reading."""

    def __init__(self, fetch):
        self.fetch = fetch
        self.seen = {}

    def get(self, key, expected=None):
        raw = self.fetch(kit._safe(key))
        stamp = sha256(raw).hexdigest()
        require(self.seen.setdefault(key, stamp) == stamp and
                (expected is None or expected == stamp), "changed CPU evidence " + key)
        return raw

    def read(self, key, expected=None):
        return json.loads(self.get(key, expected))


def _activity(src, path, row):
    host, launch, raw = (src.read(path+k, row["files"][k]) for k in
                         ("host.json", "launch.json", "raw.json"))
    require(all(launch[k] == row[k] for k in ("take", "board", "source_sha256"))
            and all(row[k] == host[k] for k in ("take", "start_utc", "end_utc"))
            and clean_record(host) == row["clean"] and row["segments"] == 2
            and raw["files"]["wallclock.csv"] == row["sha256"]
            and raw["files"]["activity.csv"] == row["activity_sha256"],
            "relabelled take, changed host classification or missing activity")
    trace = src.get(path+"raw/activity.csv", row["activity_sha256"])
    segments = list(csv.DictReader(StringIO(trace.decode("utf-8-sig")), strict=True))
    require([s["vector"] for s in segments] == ["0", "1"]
            and all(row[key] == sum(int(s[key]) for s in segments)
                    for key in ("changes", "neighbor_calls"))
            and row["peak"] == max(int(s["max_changes_per_gt"]) for s in segments),
            "activity differs from both original RUN segments")


def _timings(src):
    heads, results = {}, {}
    for name in physical_delta.COMPARISONS:
        prefix = name + "/"
        report = results[name] = src.read(prefix+"result.json")
        header = heads[name] = src.read(prefix+"header.json", report["header_sha256"])
        require(header["game"] == "Java 26.4" and header["base"] == io.BASE
                and header["edges"] == 240 and header["split"] == 120,
                "substituted exposure or baseline")
        review_book._timing(header, report)
        for group in report["groups"]:
            folder = prefix+group["id"]+"/"
            require(src.read(folder+"result.json") == group, "altered or missing group")
            for i, row in enumerate(group["runs"]):
                _activity(src, folder+str(i)+row["board"]+"/", row)
    joint._independent_runs(heads, results, full=True)
    base, before = (heads["reference"]["boards"][k] for k in "AB")
    after = heads["packaging"]["boards"]["B"]
    require(heads["packaging"]["boards"]["A"] == before
            and heads["finished"]["boards"] == {"A": base, "B": after}
            and boards.BASELINES[base["closure_sha256"]] == (240, heads["reference"]["denominator_calls"])
            and heads["finished"]["denominator_calls"] == heads["reference"]["denominator_calls"],
            "incompatible signed hardware in the three comparisons")
    return (base, before, after), results


def _contract(src):
    from .whole_trial import FIRMWARE, STAGES

    plan = src.read("contract.json")
    require(plan["format"] == "minechip/hybrid-whole-1" and plan["base"] == io.BASE
            and plan["sha256"] == digest(ROOT / FIRMWARE) and plan["firmware"] == FIRMWARE
            and plan["stages"] == list(STAGES) and plan["orders"] == ["ABBA", "BAAB"],
            "different cold experiment protocol")
    fixed = dict(compile="compile/compile.json", release="java/releases.json",
                 blind="blind.json", plates="plates.json", join="trials.json",
                 **{name: name + "/result.json" for name in physical_delta.COMPARISONS})
    runs = {}
    for stage in STAGES:
        step = src.read(f"steps/{stage}-complete.json")
        key = step["receipt"]
        require(step["stage"] == stage and step["target"] == src.seen["contract.json"],
                "step belongs to a different experiment")
        if stage in ("hash", "rename"):
            match = re.fullmatch(stage + r"-(\d{2})/identity\.json", key)
            require(match and int(match[1]) > 0, "invalid identity attempt number")
            for i in range(1, int(match[1])):
                require(not clean_record(src.read(f"{stage}-{i:02}/host.json")),
                        "omitted a clean identity attempt")
            runs[stage] = key.partition("/")[0]
        else:
            require(key == fixed[stage], "unexpected receipt location")
        src.get(key, step["sha256"])
    return plan, runs


def _cold(src, before, after, attempts):
    cold = src.read("compile/compile.json")
    selected = src.read("compile/selection.json", cold["selection"])
    for i, expected in enumerate(cold["hosts"], 1):
        host = src.read(f"compile/candidate-{i:03}/host.json", expected)
        require(clean_record(host) == (i == len(cold["hosts"])), "wrong cold attempt")
    require(cold["hosts"] and cold["accepted"] == f"candidate-{len(cold['hosts']):03}",
            "missing selected cold directory")
    ids = []
    for key, count in ((attempts["rename"], 247), (attempts["hash"], 0)):
        row = src.read(key+"/identity.json")
        joint.bind_identity(row, before, after, count=count)
        require(clean_record(src.read(key+"/host.json", row["host_sha256"])),
                "unclean identity compile")
        ids.append(row)
    require(len({cold["hosts"][-1], *(x["host_sha256"] for x in ids)}) == 3
            and ids[0]["hash_seed"] == ids[1]["hash_seed"] != selected["hash_seed"]
            and ids[0]["geometric"] == ids[1]["geometric"]
            and ids[0]["packaged"]["physical"] == ids[1]["packaged"]["physical"],
            "different repeat or reused host")
    return cold, selected, ids


def _products(src, cold, chips):
    releases, flashes, views = src.read("java/releases.json"), [], []
    for key, board in zip(("bare", "packaged"), chips, strict=True):
        rows = releases[key]
        require(rows and [r["status"] for r in rows] ==
                ["INVALID"]*(len(rows)-1) + ["CLOSED"], "a completed release cannot be discarded")
        for i, step in enumerate(rows, 1):
            require(step["name"] == f"{key}-{i:03}", "discontinuous release series")
            prefix = "java/" + step["name"] + "/"
            release = src.read(prefix+"result.json", step["digest"])
            host = src.read(prefix+"host.json", release["host_sha256"])
            require(step["status"] == release["status"]
                    and release["clean"] == clean_record(host) == (i == len(rows))
                    and release["board"]["signoff_sha256"] == cold[key]["signoff"],
                    "unreported or misclassified release")
        require(joint.bind_board(cold[key], release, packaged=key == "packaged") == board,
                "measured world differs from selected release")
        prefix = "blind-" + key + "/"
        flash = src.read(prefix+"result.json")
        head = src.read(prefix+"header.json", flash["header_sha256"])
        require(head["board"] == board and head["board_files_sha256"] == release["board_files_sha256"],
                "blind trial uses another world")
        for row in flash["attempts"]:
            host = src.read(prefix + row["attempt"] + "/host.json")
            require(clean_record(host) == (row["status"] == "PASS")
                    and all(row[k] == host[k] for k in ("start_utc", "end_utc")), "wrong blind host")
        joint.bind_flash(flashes[0] if flashes else flash, board, flash)
        flashes.append(flash)
        views.append(rom_review.inspect(lambda sub: src.get(prefix+sub), flash, board))
    joint._blind_pair(*flashes)
    rom_review.pair(*views)
    return flashes


def calculate(src, report):
    plan, attempts = _contract(src)
    chips, results = _timings(src)
    base, bare, package = chips
    cold, selection, ids = _cold(src, bare, package, attempts)
    require(plan["reference"] == base["closure_sha256"] and plan["design"] == selection["design"]
            and plan["hash_seeds"] == [selection["hash_seed"], ids[1]["hash_seed"]],
            "different reference world, source or seed")
    flashes = _products(src, cold, (bare, package))
    joint.full_contract(*chips, selection, *ids, flashes)
    for file in selection["design"]["rtl"]:
        require(digest(boards.safe(ROOT, file["path"])) == file["sha256"], "different source RTL")
    plate = src.read("views/views.json")
    for index, board in zip(plate["boards"], chips, strict=True):
        require(all(index[k] == board[k] for k in
                    ("signoff_sha256", "snapshot_sha256", "archive_sha256", "blocks", "size", "volume")),
                "different photographed world")
    require(plate["scale"] == 3.125 and set(plate["views"]) == set(chip_views.VIEWS),
            "invalid views or inconsistent scale")
    src.get("views/index.html", plate["viewer_sha256"])
    for name, row in plate["views"].items():
        src.get("views/" + name + ".png", row["sha256"])
    guide = src.read("guide/contacts.json")
    src.get("guide/index.html", guide["html_sha256"])
    require(guide["signoff"] == package["signoff_sha256"] and [guide["y"]] == package["pin_y"]
            and len(guide["contacts"]) == package["io_contacts"], "wrong terminal drawing")
    require(src.read("plates.json") == [src.seen["views/views.json"], src.seen["guide/contacts.json"]]
            and src.read("blind.json") == [src.seen[f"blind-{k}/result.json"]
                                            for k in ("bare", "packaged")],
            "blind or picture receipt belongs to another measurement")
    geometry = cold["packaged"]["package"]
    published_tables.check(report, chips, geometry, results)
    generation_table.read(report, dict(role="full", trials=results, devices={"bare": bare},
                          geometry={"bare": geometry["bare"]}), final=True)
    include = {name: dict(status=r["status"], metrics=r["metrics"], gates=r["gates"],
                          attempts=[g["id"] for g in r["groups"]],
                          scored=[g["id"] for g in r["groups"] if g["valid"]])
               for name, r in results.items()}
    return dict(format=FORMAT, base=io.BASE, contract=src.seen["contract.json"],
                clock_edges=240, boards=[b["signoff_sha256"] for b in chips],
                blind=[r["edges"] for r in flashes], identifiers=ids[0]["mapping_size"],
                hash_seeds=[selection["hash_seed"], ids[1]["hash_seed"]], comparisons=include,
                loaded=[b["chunks"] for b in chips], closure=[b["status"] for b in chips])


def publish(source, dest):
    source, dest = Path(source), Path(dest)
    files = {}

    def fetch(key):
        if key not in files:
            files[key] = boards.safe(source, key).read_bytes()
        return files[key]

    row = calculate(Reader(fetch), REPORT.read_bytes())
    dest.mkdir(parents=True, exist_ok=False)
    with ExitStack() as stack:
        volumes = {name: stack.enter_context(ZipFile(dest / name, "x")) for name in VOLUMES}
        for path, contents in sorted(files.items()):
            if path in ART:
                out = dest / path
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(contents)
            else:
                volumes[_volume(path)].writestr(kit._entry(path), contents)
    io.freeze(dest / "summary.json", dict(result=row, receipts={v: digest(dest / v) for v in VOLUMES},
              art={name: digest(dest / name) for name in ART}), False)
    return verify(dest)


def verify(dest):
    dest = Path(dest)
    expected = io.read(dest / "summary.json")
    require({v: digest(dest / v) for v in VOLUMES} == expected["receipts"] and
            {name: digest(dest / name) for name in ART} == expected["art"],
            "different publication, pin guide or receipt archive")
    with ExitStack() as stack:
        volumes = {name: stack.enter_context(ZipFile(dest / name)) for name in VOLUMES}
        data = Reader(lambda key: (dest / key).read_bytes() if key in ART
                      else volumes[_volume(key)].read(key))
        result = calculate(data, REPORT.read_bytes())
        require(result == expected["result"], "changed publication summary")
        for name, bundle in volumes.items():
            keys = {k for k in data.seen.keys() - set(ART) if _volume(k) == name}
            require(len(bundle.namelist()) == len(keys) and keys == set(bundle.namelist()),
                    "omitted or unreferenced receipt")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--publish", type=Path)
    parser.add_argument("--dir", type=Path, default=DEFAULT)
    args = parser.parse_args(argv)
    result = publish(args.publish, args.dir) if args.publish else verify(args.dir)
    print("VERIFIED", result["closure"], result["blind"], result["hash_seeds"])
    for name, row in result["comparisons"].items():
        print(name, row["status"], row["scored"], row["metrics"]["B"]["hz"], "Hz")


if __name__ == "__main__":
    main()
