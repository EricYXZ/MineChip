"""Read a stopped, automatically verified trial from disk. Optionally take a passive photo.

The original gameplay trial, its screenshot reload, and the delivered world
are distinct. Only the public joystick trials in build/lab are accepted.
The camera has no input descriptions, clock schedule or display values.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid

from examples.snake import console as snake_play
from minechip.paths import ROOT
from rededa import anvil, program_readback, program_rom, runtime


def read(path):
    return json.loads(path.read_bytes())


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def bits(world, positions, kind, attribute):
    """Read an actual bounded bus from the region files in low-bit-first order."""
    low = tuple(map(min, zip(*positions, strict=True)))
    high = tuple(map(max, zip(*positions, strict=True)))
    blocks = anvil.read_blocks(world, low, high, margin=0)
    result = []
    for pos in positions:
        name, props = anvil._parse(blocks.get(tuple(pos), "air"))
        _require(
            name == kind and props.get(attribute) in ("true", "false"),
            f"missing {kind} terminal at {pos}",
        )
        result.append("1" if props[attribute] == "true" else "0")
    return "".join(result)


def _last(path):
    with path.open(encoding="ascii", newline="") as f:
        rows = list(csv.DictReader(f))
        _require(bool(rows), "empty recording")
        return rows[-1]


def snapshot(world, source, trial):
    """Verify the parked state against the last observed edge and ROM image.

    Fabric can register its own tags when it saves a laboratory copy. This
    check compares block states only. The original delivered ZIP separately
    passes the vanilla-only readback contract in snake_play.play.
    """
    cfg = read(trial / "well.json")
    row = _last(trial / "raw-trace.csv")
    rom = _last(trial / "rom-reads.csv")
    lamps = bits(world, cfg["lamps"], "redstone_lamp", "lit")
    state = bits(world, cfg["states"], "waxed_copper_bulb", "lit")
    address = int(bits(world, cfg["address"], "repeater", "powered")[::-1], 2)
    data = int(bits(world, cfg["data"], "repeater", "powered")[::-1], 2)
    _require(
        bits(world, [cfg["run"], cfg["switches"][-1]], "lever", "powered") == "00"
        and bits(world, [cfg["root"]], "repeater", "powered") == "0",
        "RUN, STEP or clock high on disk",
    )
    _require(
        len(lamps) == 256
        and lamps == row["observed"]
        and state == row["observed_q"]
        and address == int(rom["address"])
        and data == int(rom["word"], 16),
        "saved lamps, registers or address/data bus differ from the parked sample",
    )
    pins, low, high = program_readback._pins((source / "program-rom.json").read_bytes())
    words = program_rom.decode(anvil.read_blocks(world, low, high), **pins)
    digest = hashlib.sha256("".join(f"{w:08x}\n" for w in words).encode("ascii")).hexdigest()
    _require(
        digest == read(trial / "snake-audit.json")["program_sha256"] and data == words[address],
        "saved physical ROM changed",
    )
    return dict(
        status="PASS",
        archive_sha256=cfg["archive"],
        program_sha256=digest,
        edges=int(row["edge"]) + 1,
        q_count=len(state),
        q_sha256=hashlib.sha256(state.encode("ascii")).hexdigest(),
        address=address,
        word=f"{data:08x}",
        lamps_hex=f"{int(lamps[::-1], 2):064x}",
        lit=lamps.count("1"),
    )


def views(scene, spec):
    framing = snake_play.snake_plan(scene, spec)
    return dict(
        clocked=False,
        width=1080,
        height=1080,
        heapMB=1280,
        renderDistance=4,
        settleTicks=50,
        renderReadyTicks=6,
        maxRenderTicks=3600,
        timeoutSeconds=900,
        gamma=0.5,
        time=5500,
        nightVision=True,
        views=[
            dict(name="square", pose=framing["views"][1]["pose"], fov=65, settleTicks=120),
            dict(name="console", pose=framing["views"][0]["pose"], fov=72),
        ],
    )


def capture(project, source, trial, before, out):
    cfg = views(read(project / "showcase.json"), read(project / "osc.json"))
    take = "still_" + uuid.uuid4().hex[:10]
    world = trial / "saves/chip"
    with tempfile.TemporaryDirectory(prefix="minechip-lens-") as tmp:
        job = Path(tmp)
        # Use an empty switch list with no placement, monitor or stimulus program.
        (job / "lab.json").write_text('{"lowImpact":true}', encoding="ascii")
        (job / "test.txt").write_bytes(b"")
        settings = job / "still.json"
        settings.write_text(json.dumps(cfg), encoding="ascii")
        subprocess.run(
            [
                *runtime.lab_command(),
                "-Take",
                take,
                "-Build",
                str(job),
                "-Reload",
                str(world),
                "-Shots",
                str(settings),
                "-WaitForExit",
            ],
            check=True,
            cwd=ROOT,
        )
    copy = ROOT / "build/lab" / take
    check = read(copy / "shot-status.json")
    _require(check["status"] == "PASS", "camera did not finish")
    _require(snapshot(copy / "saves/chip", source, trial) == before, "reload changed board")
    images = {}
    for view, entry in zip(cfg["views"], check["saved"], strict=True):
        name = view["name"] + ".png"
        data = (copy / "screenshots" / name).read_bytes()
        _require(
            entry["file"].replace("\\", "/") == "screenshots/" + name
            and entry["width"] == entry["height"] == 1080
            and entry["bytes"] == len(data)
            and data.startswith(b"\x89PNG\r\n\x1a\n"),
            "bad square screenshot receipt",
        )
        images[name] = data
    out.mkdir(parents=True)
    for name, data in images.items():
        (out / name).write_bytes(data)
    receipt = dict(
        take=take,
        trial=trial.name,
        status=check,
        view=cfg,
        parked=before,
        reload="PASS",
        images={name: hashlib.sha256(data).hexdigest() for name, data in images.items()},
    )
    (out / "photo-capture.json").write_bytes((json.dumps(receipt, indent=2) + "\n").encode("ascii"))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("--take", required=True, help="completed snake_<id> in this workspace's lab")
    p.add_argument("--burn", type=Path)
    p.add_argument("--photo", type=Path, help="capture a fresh copy into a new output directory")
    args = p.parse_args(argv)
    if not re.fullmatch("snake_[0-9a-f]{10}", args.take):
        p.error("expected the name of a private Snake trial")
    trial = ROOT / "build/lab" / args.take
    if trial.is_symlink() or (trial / "saves/chip").resolve() != trial / "saves/chip":
        p.error("game folder must be a local lab copy")
    if args.photo and (
        args.photo.exists()
        or args.photo.is_symlink()
        or any(
            args.photo.resolve().is_relative_to(root.resolve())
            for root in (trial, args.project, args.burn)
            if root
        )
    ):
        p.error("use a new camera output directory outside the source and game folders")
    snake_play.play(args.project, verify=trial, burn=args.burn)
    source = args.burn or args.project
    result = snapshot(trial / "saves/chip", source, trial)
    if args.photo:
        capture(args.project, source, trial, result, args.photo)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
