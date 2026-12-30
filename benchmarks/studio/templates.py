"""Replay Studio's template defaults in a new directory, without installing saves.

python -m benchmarks.studio.templates --build build/template-run
python -m benchmarks.studio.templates --build build/template-run-game --game
python -m benchmarks.studio.templates --check build/template-run-game --game --rtl
"""

from __future__ import annotations

import argparse
from contextlib import closing
import csv
from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import zipfile

from rededa import closure, studio, qualify
from minechip import verify as verify_v2


@dataclass
class Queue:
    workspace: studio.Workspace

    def finish(self, task):
        self.workspace.worker.join()
        job = self.workspace.job(task["id"])
        if job["status"] != "succeeded":
            raise ValueError(
                f"{job['action']} failed: {job['error']}\n{job['log'][-1000:]}"
            )
        return job["projectId"]

    def submit(self, entry, target, game=False):
        work = self.workspace
        pid = self.finish(work.compile({k: v for k, v in entry.items() if k != "id"}))
        if not work.project(pid)["canRelease"]:
            raise ValueError("offline proof failed to authorize a release")
        if game:
            self.finish(work.release(pid, dict(install=False, runs=2)))
        save_job(work.locate(pid), target)


def save_job(source, target):
    """Only export public build products, never the workspace heartbeat or request logs."""
    source, target = Path(source).resolve(), Path(target).resolve()
    if target.exists() or target.is_relative_to(source):
        raise ValueError("choose a fresh result directory")

    def omit(path, entries):
        if Path(path) == source:
            return {
                name
                for name in entries
                if name == "studio.json"
                or name.startswith("studio-")
                and name.endswith(".log")
            }
        return set()

    for f in source.rglob("*"):
        if f.is_symlink() or f.resolve() != f:
            raise ValueError("unexpected link in template output")
    shutil.copytree(source, target, ignore=omit)


def need(condition, why):
    if not condition:
        raise ValueError(why)


def check_one(entry, out, game=False, rtl=False):
    """Re-check inputs, independent extraction, proof and the entire observation chain."""
    top, source, opt = studio.validate({k: v for k, v in entry.items() if k != "id"})
    read = qualify.read
    original = (out / "source.sv").read_text(encoding="utf8")
    need(source == original, "source differs from Studio template")
    recipe = read(out / "recipe.json")
    r = read(out / "report.json")
    c = read(out / "closure.json")
    need(r["top"] == c["top"] == recipe["top"] == top, "unexpected template name")
    need(recipe["display"] == opt["display"], "display setting")
    need(
        recipe["files"][0] == "source.sv"
        and (out / "input.sv").read_bytes().startswith(source.encode()),
        "original compilation unit missing",
    )
    manifest = read(out / "formal/rtl/manifest.json")
    need(manifest["format"] == "rededa/rtl-1", "source archive")
    roots = manifest["roots"]
    units = {row["id"]: row for row in manifest["units"]}
    need(
        roots[0] == "gold.sv"
        and units[roots[0]]["name"] == "source.sv"
        and units[roots[0]]["sha256"] == hashlib.sha256(source.encode()).hexdigest()
        and (out / "formal/rtl/gold.sv").read_bytes() == source.encode(),
        "template was not the signed input file",
    )
    settings = recipe["physical"]
    if settings.get("macro") not in ("sram", "rom"):
        for key, arg in (
            ("objective", "objective"),
            ("mapper", "mapper"),
            ("effort", "effort"),
            ("clockSource", "clock_source"),
            ("returnPath", "return_path"),
            ("wallBudget", "wall_budget"),
        ):
            need(opt[key] == settings.get(arg, studio.DEFAULTS[key]), f"changed {key}")
        need(
            opt["cycles"] == recipe.get("cycles")
            and recipe["auto_edges"] == opt["autoEdges"],
            "changed test length",
        )
        need(
            opt["banksPerTier"] == settings.get("bank_limit"),
            "changed macro bank limit",
        )
    else:
        need(opt["macro"] in ("auto", settings["macro"]), "dedicated memory mode")
    need(
        c["drc"] == c["lvs"] == c["pads"]["status"] == c["timing"]["status"] == "PASS",
        "die failed extraction",
    )
    need(c["formal"]["status"] == "PROVED" and c["dust"] == 0, "formal or dust")
    pinmap = read(out / "pin-map.json")
    need(
        c["pads"] == r["pads"] == {k: v for k, v in pinmap.items() if k != "pins"}
        and not c["pads"]["nc"],
        "stock template has unmatched contacts",
    )
    need(len(pinmap["pins"]) == c["pads"]["contacts"], "pin count")
    if game:
        result = verify_v2.verify(out, rtl=rtl)
        need(
            c["status"] == "CLOSED" and result["status"] == "PASS" and c["loads"] == 2,
            "incomplete game campaign",
        )
        need(not r["game"].get("save"), "expected an isolated, uninstalled game test")
        with zipfile.ZipFile(out / (top + ".zip")) as world:
            name = world.namelist()[0].split("/")[0]
            need(name.startswith("MineChip-" + top), "unexpected world name")
    else:
        need(not rtl, "--rtl requires --game")
        signed = closure.gate(out)
        need(
            c["status"] == "LAYOUT_PROVED"
            and c["game"] == "NOT_RUN"
            and all(c.get(k) == v for k, v in signed.items() if k != "bindings"),
            "offline proof",
        )
        name = None
    clock = c.get("clock") or {}
    if clock:
        need(clock["edges"] == opt["autoEdges"], "clock edge count")
    return dict(
        top=top,
        status=c["status"],
        world=name,
        source_sha256=hashlib.sha256(original.encode()).hexdigest(),
        options_sha256=hashlib.sha256(
            json.dumps(opt, sort_keys=True).encode()
        ).hexdigest(),
        size="x".join(map(str, c["size"])),
        area=c["area"],
        volume=c["volume"],
        blocks=c["blocks"],
        dust=c["dust"],
        contacts=c["pads"]["contacts"],
        state_bits=r["registers"],
        proof_bits=c["formal"]["checked_bits"],
        macros=(c.get("macros") or {}).get("instances", 0),
        period_gt=clock.get("period_gt"),
        edges=clock.get("edges", 0),
        samples=c.get("sampled_vectors", 0),
        cold_samples=(c.get("cold_reload") or {}).get("vectors", 0),
        retained_words=(c.get("retention") or {}).get("readback", 0),
        physical_graph_sha256=c["physical_graph_sha256"],
        archive_sha256=c.get("archive_sha256"),
    )


def summarize(rows):
    cols = (
        "blocks",
        "contacts",
        "dust",
        "state_bits",
        "proof_bits",
        "macros",
        "edges",
        "samples",
        "cold_samples",
        "retained_words",
    )
    return dict(
        format="minechip/studio-suite-1",
        count=len(rows),
        totals={k: sum(row[k] for row in rows) for k in cols},
        oscillators=sum(bool(row["edges"]) for row in rows),
        projects=rows,
    )


def save_summary(out, summary):
    data = io.StringIO()
    writer = csv.DictWriter(data, fieldnames=list(summary["projects"][0]))
    writer.writeheader()
    writer.writerows(summary["projects"])
    (out / "templates.csv").write_bytes(data.getvalue().encode("utf8"))
    (out / "templates.json").write_text(
        json.dumps(summary, indent=2) + "\n", encoding="utf8", newline="\n"
    )


def run(out, *, build, game=False, rtl=False, only=()):
    out = Path(out).resolve()
    if build:
        out.mkdir(parents=True, exist_ok=False)
    need(
        out.is_dir() and (not rtl or game),
        "select an existing result directory and a valid verification mode",
    )
    rows = []
    with (
        tempfile.TemporaryDirectory(prefix="minechip-template-") as tmp,
        closing(studio.Workspace()) as work,
    ):
        work.studio = Path(tmp).resolve()
        selected = [r for r in work.templates() if not only or r["top"] in only]
        need(
            selected
            and (
                len(selected) == len(set(only))
                if only
                else len(selected) == len(studio.TEMPLATES)
            ),
            "missing or unknown template",
        )
        for i, entry in enumerate(selected, 1):
            folder = out / entry["top"]
            print(f"{i}/{len(selected)} {entry['top']}", flush=True)
            if build:
                Queue(work).submit(entry, folder, game)
            row = check_one(entry, folder, game=game, rtl=rtl)
            rows.append(row)
            print(f"PASS {row['status']} {row['proof_bits']} endpoints", flush=True)
    summary = summarize(rows)
    if build:
        save_summary(out, summary)
    elif (out / "templates.json").is_file() and not only:
        need(
            summary == qualify.read(out / "templates.json"), "template summary mismatch"
        )
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--build", type=Path, help="new destination for template builds"
    )
    action.add_argument(
        "--check", type=Path, help="read-only verification of earlier builds"
    )
    cli.add_argument(
        "--game",
        action="store_true",
        help="require two isolated Java loads, never install",
    )
    cli.add_argument(
        "--rtl",
        action="store_true",
        help="also rebuild the original RTL miter for each game project",
    )
    cli.add_argument("--only", nargs="+", default=[])
    opt = cli.parse_args()
    summary = run(
        opt.build or opt.check,
        build=bool(opt.build),
        game=opt.game,
        rtl=opt.rtl,
        only=opt.only,
    )
    print("PASS", summary["count"], summary["totals"])
