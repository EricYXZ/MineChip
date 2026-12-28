"""Verify and publish fresh Studio runs alongside the original gallery.

This is a separate, opt-in publisher. It never copies a world into a game
directory. A failed recheck leaves the existing distribution intact.
"""

from __future__ import annotations

import argparse
from contextlib import closing
from pathlib import Path
import tempfile
import os

from benchmarks.studio import compare, replay, templates
from rededa import catalog, studio
from tools import distribute as packing

ROOT = Path(__file__).resolve().parents[2]


def collect(root):
    """Check all fresh templates, preserve a receipt, then render an offline gallery."""
    folder = root / "build/template-validation"
    need = packing.require
    packing._guard(root, folder)
    with closing(studio.Workspace(root)) as w:
        entries = w.templates()
    need(len(entries) == len(studio.TEMPLATES) > 0, "incomplete template library")
    names = [e["top"] for e in entries]
    need(len(set(names)) == len(names), "duplicate template top")
    records = []
    jobs = []
    for i, e in enumerate(entries, 1):
        dest = packing._guard(root, folder / e["top"])
        print(f"Checking current template {i}/{len(entries)}  {e['top']}", flush=True)
        job = packing._project(dest)
        row = templates.check_one(e, dest, game=True, rtl=True)
        need(
            job.world == row["world"] and job.top == row["top"],
            "template archive mismatch",
        )
        need(
            job.evidence_sha256 == packing._project(dest).evidence_sha256,
            "evidence changed during verification",
        )
        jobs.append(job)
        records.append(row)
    result = templates.summarize(records)
    templates.save_summary(folder, result)
    rendered = catalog.package(root, templates=True)
    lookup = {r["name"]: r for r in rendered}
    need(len(lookup) == len(rendered) == len(jobs), "incomplete preview")
    for job in jobs:
        item = lookup[job.top]
        need(
            item["archive_sha256"] == job.receipt["archive_sha256"]
            and item["world"] == job.world
            and item["folder"] == "build/template-validation/" + job.top + "/",
            "template catalog differs from the verified world",
        )
    files = packing._entries(
        root,
        [
            root / "templates.html",
            folder / "templates.csv",
            folder / "templates.json",
            folder / "catalog.json",
        ],
    )
    replay_file = folder / "rtl-replay.json"
    if replay_file.exists():
        # Treat a published simulation report as live evidence. Rebuild and
        # compare it from the original compilation units before redistribution.
        packing._guard(root, replay_file)
        need(packing.read(replay_file) == replay.suite(root), "RTL replay has changed")
        files.update(packing._entries(root, [replay_file]))
    for job in jobs:
        files.update(
            {
                "build/template-validation/" + job.top + "/" + k: v
                for k, v in job.files.items()
            }
        )
    return jobs, files


def save_world_bundle(out, jobs):
    """Use a distinct name and checksum file. The classic 45 worlds remain separate."""
    out.mkdir(exist_ok=True, parents=True)
    packing.require(not packing._link(out), "linked template distribution")
    name = "MineChip-template-worlds.zip"
    checksum = "SHA256SUMS.txt"
    for target in (out / name, out / checksum):
        packing.require(
            not packing._link(target) and (not target.exists() or target.is_file()),
            "bad destination",
        )
    with tempfile.TemporaryDirectory(dir=out, prefix=".checked-") as tmp:
        path = Path(tmp) / name
        bundle = packing.Bundle(path)
        with bundle.archive:
            bundle.worlds(jobs)
        digest = bundle.verify()
        receipt = path.parent / checksum
        receipt.write_text(digest + "  " + name + "\n", encoding="ascii")
        os.replace(path, out / name)
        os.replace(receipt, out / checksum)
    print(digest, name, flush=True)


def publish(root, *, extend=False):
    root = Path(root).resolve(strict=True)
    projects, files = collect(root)
    dist = root / "dist"
    packing.require(not packing._link(dist), "linked distribution")
    save_world_bundle(dist / "templates", projects)
    if extend:
        released, skip = packing.projects(root)
        receipt = packing._validation(root, released, skip, installed=False, reuse=True)
        catalog.package(root, paired=True)
        kit = packing._kit(root, released, receipt)
        comparison = compare.compare(root)
        folder = root / "build/template-validation"
        compare.save_summary(folder, comparison)
        files.update(
            packing._entries(
                root,
                [
                    folder / "comparison.json",
                    folder / "comparison.csv",
                    folder / "comparison.md",
                ],
            )
        )
        source = packing.source_files(root)
        packing.require(
            not (files.keys() & (kit.keys() | source.keys())), "overlapping galleries"
        )
        kit.update(files)
        result = packing._publish(dist, packing.PACKAGES, source, kit, released)
        for name, h in sorted(result.items()):
            print(h, name, flush=True)
    print("PASS", len(projects), "Studio templates", flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--extend-kit",
        action="store_true",
        help="also regenerate all three distribution files, including both galleries in the main kit",
    )
    args = cli.parse_args()
    publish(ROOT, extend=args.extend_kit)
