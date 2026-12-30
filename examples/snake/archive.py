"""Keep a small, replayable record of a physical Snake trial without any world data.

A fixture contains exactly the eight public observation files. Opening one
runs the same verification as the original folder, using the supplied board
and the actual program read from its physical archive. It never launches Java.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from examples.snake import victory
from examples.snake import console as snake_play

FILES = (*snake_play.FILES, "snake.csv", "snake-audit.json")
LIMIT = 4096 * 5000


def pack(folder):
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        for name in FILES:
            path = folder / name
            if path.is_symlink() or not path.is_file() or path.stat().st_size > LIMIT:
                raise ValueError("invalid observation " + name)
            info = ZipInfo(name)
            info.compress_type = ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, path.read_bytes(), compresslevel=9)
    return buf.getvalue()


def unpack(data, folder):
    """Copy only fixed filenames into a new private directory."""
    if len(data) > LIMIT:
        raise ValueError("oversized trace archive")
    with ZipFile(io.BytesIO(data)) as z:
        if z.namelist() != list(FILES) or sum(i.file_size for i in z.infolist()) > LIMIT:
            raise ValueError("unexpected Snake trace members or size")
        for name in FILES:
            with (folder / name).open("xb") as out:
                out.write(z.read(name))


def activity(folder, stop):
    """Stable bit changes through an inclusive rising edge, starting at the parked board."""
    with (
        (folder / "initial-rom.csv").open(encoding="ascii", newline="") as initial,
        (folder / "raw-trace.csv").open(encoding="ascii", newline="") as raw,
        (folder / "rom-reads.csv").open(encoding="ascii", newline="") as port,
    ):
        init = next(csv.DictReader(initial))
        old = (0, 0, int(init["address"]), int(init["word"], 16))
        counts = [0] * 4
        seen = 0
        for q, rom in zip(csv.DictReader(raw), csv.DictReader(port), strict=True):
            if seen == stop:
                break
            now = (
                int(q["observed_q"], 2),
                int(q["observed"], 2),
                int(rom["address"]),
                int(rom["word"], 16),
            )
            for i, (v, prior) in enumerate(zip(now, old, strict=True)):
                counts[i] += (v ^ prior).bit_count()
            old = now
            seen += 1
        if seen != stop:
            raise ValueError("incomplete observation interval")
    return dict(edges=stop, q=counts[0], lamps=counts[1], address=counts[2], word=counts[3])


def verify(project, path, burn=None):
    snake_play.play(project, verify=path, burn=burn)
    audit = json.loads((path / "snake-audit.json").read_bytes())
    keys = json.loads((path / "well.json").read_bytes())["format"] == snake_play.KEY_FORMAT
    controls = snake_play.KEY_SEGMENTS if keys else snake_play.DEFAULT
    is_short = audit["segments"] == snake_play.sequence(controls)
    if is_short and burn is not None:
        raise ValueError("control trials need the factory world")
    if not is_short:
        victory.check_win(path, cached=burn is not None)
        victory.check_source(project, path, cached=burn is not None)
    events = audit["events"]
    end = events["win"][0] if events["win"] else audit["edges"]
    return dict(
        status=audit["status"],
        edges=audit["edges"],
        moves=len(events["move"]),
        fruit=len(events["growth"]),
        victory=events["win"],
        collision=events["collision"],
        reset=events["reset"],
        addresses=len(audit["addresses"]),
        changes=activity(path, end),
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("--burn", type=Path, help="cached.S burn for a fast win")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--pack", type=Path, help="verified trial evidence directory")
    source.add_argument("--verify", type=Path, help="recorded trial ZIP")
    p.add_argument("--out", type=Path, help="write a new ZIP, only with --pack")
    args = p.parse_args(argv)
    if bool(args.out) != bool(args.pack):
        p.error("use --out exactly with --pack")
    if args.out and args.out.exists():
        p.error("use a new output file")
    if args.verify and args.verify.stat().st_size > LIMIT:
        p.error("oversized trace archive")
    data = pack(args.pack) if args.pack else args.verify.read_bytes()
    with TemporaryDirectory(prefix="minechip-physical-") as name:
        evidence = Path(name)
        unpack(data, evidence)
        result = verify(args.project, evidence, args.burn)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("xb") as out:
            out.write(data)
    print(json.dumps(dict(result, sha256=hashlib.sha256(data).hexdigest())))


if __name__ == "__main__":
    main()
