"""Stage a newly regenerated 26.4 structure pack in a fresh isolated lab world."""

from __future__ import annotations

import argparse
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import nbtlib as nbt

from minechip.paths import ROOT
from rededa import closure, delivery, qualify
from rededa.export import xyz

from . import new_world

PACK = "minechip.zip"


def require(ok, reason):
    if not ok:
        raise ValueError(f"assembly: {reason}")


def inspect(project):
    """Read-only signoff and export checks. Never trust commands from a ZIP."""
    layout = qualify.read(project / "layout.json")
    require(
        layout.get("format") in ("weave/2", "weave/3")
        and not any(
            layout.get(k) for k in ("sram", "memories", "instances", "macro", "program_rom")
        )
        and re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", layout["top"]),
        "expected an ordinary Weave logic project",
    )
    record = delivery.audit(project, target_version="26.4", rotate=0, replace=(), at=layout["low"])
    require(
        record["state"] == "parked-layout"
        and "datapack" in record["files"]
        and record["construction"]["overworld_height_ok"]
        and record["construction"]["chunks"] <= 4096,
        "expected a parked 26.4 export exceeding 48 blocks on at least one axis",
    )
    signature = qualify.read(project / "signoff.json")
    require(closure.preflight(project) == signature, "changed physical signoff")
    return layout, record, signature


def take_path(take):
    require(re.fullmatch(r"[A-Za-z0-9_-]+", take), "invalid take name")
    folder = ROOT / "build/lab" / take
    require((folder / "saves").resolve(strict=True) == folder / "saves", "redirected lab directory")
    return folder


def stage(project, take):
    """Never copy a supplied executable data pack or touch an existing save."""
    folder = take_path(take)
    world = folder / "saves/chip"
    require(
        not world.exists()
        and (folder / "build-only.txt").is_file()
        and not any(
            (folder / s).exists() for s in ("reload.txt", "place.mcfunction", "inspect.mcfunction")
        ),
        "expected a fresh build-only take",
    )
    layout, record, _ = inspect(project)
    cells, entities, low, high = delivery._snapshot(dict(layout))
    with TemporaryDirectory(dir=folder) as temp:
        target = Path(temp) / PACK
        files = delivery._parts(
            Path(temp) / "parts.zip",
            target,
            layout["top"],
            low,
            high,
            cells,
            entities,
            delivery.DEFAULT,
        )
        require(
            files["datapack"]["sha256"] == record["files"]["datapack"]["sha256"],
            "data pack differs from a fresh export",
        )
        new_world.create(world, project)
        (world / "datapacks").mkdir()
        target.rename(world / "datapacks" / PACK)
    metadata = nbt.load(world / "level.dat")
    metadata["Data"]["DataPacks"] = nbt.Compound(
        Enabled=nbt.List[nbt.String](map(nbt.String, ["vanilla", "file/" + PACK])),
        Disabled=nbt.List[nbt.String](),
    )
    metadata.save()
    with (folder / "assembly.txt").open("x", encoding="ascii", newline="\n") as output:
        print(layout["top"].lower(), file=output)
        for p in cells:
            print(xyz(p), file=output)
    if layout.get("oscillator"):
        with (folder / "test.txt").open("a", encoding="ascii") as tests:
            print("\nwatch", xyz(layout["oscillator"]["run"]), file=tests)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--stage", required=True)
    options = parser.parse_args()
    stage(options.project, options.stage)
