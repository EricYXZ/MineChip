"""Re-create or check the real camera decks for the current template gallery.

Runs never attach to an installed world. A photograph is accepted only after its
nonzero lamp pattern and complete Q vector are seen again in an isolated replay.
The final capture manifest is published last, without replacing existing files.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import itertools
from pathlib import Path
import shutil
import tempfile

from rededa import photo, qualify, studio
from benchmarks.studio.templates import need

ROOT = Path(__file__).resolve().parents[2]
# Recognisable points in the bundled manual traces. A newly built variant
# without that value uses the same generic selection rule as other boards.
PREFERRED_LAMPS = {
    "behavioral_cpu": 1,
    "micro8": 8,
    "digit_history": 0x6D,
    "march_bist": 0x92,
    "alu": 3,
}


def digest(path):
    need(studio.safe(path), "unexpected link or missing file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def choose(rows, clock_index, preferred=None):
    """Select a stable, lit display. Balance on and off pixels and prefer short replays."""
    candidates = []
    for index, (pins, lamps) in enumerate(rows, 1):
        if "1" not in lamps or (clock_index is not None and pins[clock_index] != "0"):
            continue
        if preferred is not None and int(lamps[::-1], 2) == preferred:
            return index
        crossings = sum(a != b for a, b in itertools.pairwise(lamps))
        score = abs(len(lamps) - 2 * lamps.count("1"))
        candidates.append((score, -crossings, index))
    need(candidates, "no lit, clock-low manual sample")
    return min(candidates)[2]


def inputs(folder):
    read = qualify.read
    layout = read(folder / "layout.json")
    clock = layout.get("clock")
    index = list(layout["inputs"]).index(clock) if clock else None
    rows = read(folder / "vectors.json")
    sample = choose(rows, index, PREFERRED_LAMPS.get(folder.name))
    text = studio.read_text(folder / "test.txt")
    _, vector = photo.prefix(text, sample)
    pins, lamps = rows[sample - 1]
    need(len(vector) in (3, 4) and vector[1:3] == [pins, lamps], "stale test vector")
    expected = dict(
        sample=sample,
        inputs=pins,
        observed=lamps,
        observed_q=vector[3] if len(vector) == 4 else "",
    )
    for name, signal, target in (
        ("reloaded", "observed", lamps),
        ("reloaded_states", "observed_q", expected["observed_q"]),
    ):
        file = folder / (name + ".csv")
        need(studio.safe(file), "unavailable measurement")
        with file.open(encoding="utf-8-sig", newline="") as f:
            row = next(itertools.islice(csv.DictReader(f), sample - 1, sample), None)
        need(
            row
            and row["status"] == "PASS"
            and row["inputs"] == pins
            and row[signal] == target,
            "measurement disagrees with requested frame",
        )
    views = photo.plan(layout, read(folder / "showcase.json"), full=True)
    return expected, views


def check(folder, sha, expected, views):
    record = qualify.read(folder / "photo-capture.json")
    images = record["images"]
    need(qualify.read(folder / "photo-views.json") == views, "camera plan changed")
    names = [s["name"] for s in views["views"]]
    need(
        len(set(names)) == len(names) and set(names) <= set(studio.PHOTO_NAMES),
        "camera keys",
    )
    need(
        record["archive_sha256"] == sha
        and record["status"]["status"] == "PASS"
        and record["status"]["total_views"] == len(names)
        and set(images) == {n + ".png" for n in names},
        "incomplete photo receipt",
    )
    need(
        all(record["replay"].get(k) == v for k, v in expected.items()),
        "wrong replay sample",
    )
    need(all(digest(folder / k) == v for k, v in images.items()), "wrong PNG hash")
    need(len(studio.gallery(folder, "", sha)) == len(names), "incomplete camera deck")
    return len(names)


def publish(source, folder, views):
    """Publish only the planned filenames. The capture receipt commits the deck."""
    files = [v["name"] + ".png" for v in views["views"]]
    files += ["photo-views.json", "photo-capture.json"]
    for name in files:
        target = folder / name
        if target.exists():
            need(
                digest(target) == digest(source / name),
                "a different camera file already exists",
            )
    created = []
    try:
        for name in files:
            target = folder / name
            if target.exists():
                need(
                    digest(target) == digest(source / name),
                    "camera changed during publication",
                )
                continue
            with (source / name).open("rb") as incoming, target.open("xb") as out:
                created.append(target)
                shutil.copyfileobj(incoming, out)
            need(digest(target) == digest(source / name), "could not copy camera file")
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        raise


def process(folder, mode):
    need(studio.safe(folder, directory=True), "unexpected project path")
    c = qualify.read(folder / "closure.json")
    sha = c["archive_sha256"]
    need(
        c["top"] == folder.name
        and studio.closed(c, folder.name)
        and digest(folder / (folder.name + ".zip")) == sha,
        "expected a released world matching its receipt",
    )
    frame, views = inputs(folder)
    print(
        "FRAME",
        folder.name,
        frame["sample"],
        frame["observed"],
        len(views["views"]),
        flush=True,
    )
    if mode == "plan":
        return len(views["views"])
    if mode == "capture" and not (folder / "photo-capture.json").exists():
        with tempfile.TemporaryDirectory(prefix="minechip-deck-") as tmp:
            shot = photo.shoot(
                folder, sample=frame["sample"], full=True, out=Path(tmp) / "shots"
            )
            check(shot, sha, frame, views)
            need(
                digest(folder / (folder.name + ".zip")) == sha,
                "world changed during photography",
            )
            publish(shot, folder, views)
    count = check(folder, sha, frame, views)
    need(
        studio.photo_frame(folder, sha)
        == dict(sample=frame["sample"], bits=frame["observed"], inputs=frame["inputs"]),
        "frame metadata disagrees with manual trace",
    )
    return count


def main(args=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "capture", "check"))
    parser.add_argument(
        "--only", nargs="+", help="template tops, processed in the specified order"
    )
    config = parser.parse_args(args)
    all_tops = [Path(name).stem for name in studio.TEMPLATES]
    tops = config.only or sorted(all_tops, key=lambda name: name not in PREFERRED_LAMPS)
    need(
        set(tops) <= set(all_tops) and len(tops) == len(set(tops)),
        "unknown or repeated template",
    )
    total, failures = 0, []
    for i, name in enumerate(tops, 1):
        print(f"BEGIN {i}/{len(tops)} {name}", flush=True)
        try:
            count = process(ROOT / "build/template-validation" / name, config.mode)
            total += count
            print("OK", name, count, "views", flush=True)
        except Exception as exc:
            print("FAILED", name, str(exc), flush=True)
            failures.append(name)
    print("TOTAL", total, "views", len(tops) - len(failures), "worlds", flush=True)
    if failures:
        raise SystemExit("failed projects: " + ", ".join(failures))


if __name__ == "__main__":
    main()
