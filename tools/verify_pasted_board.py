"""Run a strict vanilla NBT paste with a blind observer and compare to the source CPU."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from minechip import flash, flash_trial
from rededa import program_readback


def check(project, paste, out, *, analog=None, burn=None):
    project, paste, out = map(lambda p: Path(p).resolve(), (project, paste, out))
    hardware = flash.hardware(project)
    receipt = flash.read(paste / "paste.json")
    world = paste / "pasted.zip"
    if burn:
        burn = Path(burn).resolve()
        flash.verify_burn(project, burn)
    if analog:
        analog = Path(analog).resolve()
        origin = flash.read(analog / "assembly.json")
        flash.require(
            origin["hardware"]["cpu_sha256"] == hardware["cpu_sha256"]
            and origin["hardware"]["route_sha256"] == hardware["route_sha256"],
            "different socket CPU",
        )
        file = analog / "exports" / (origin["top"] + ".nbt")
    else:
        file = (Path(burn).resolve() if burn else project) / "exports" / (hardware["top"] + ".nbt")
    flash.require(
        receipt["status"] == "PASS"
        and receipt["format"] == "minechip/strict-paste-1"
        and flash.digest(file) == receipt["template_sha256"] == flash.digest(paste / "chip.nbt")
        and flash.digest(world) == receipt["archive_sha256"],
        "paste is not bound to the board",
    )
    flash.require(not out.exists(), "choose a fresh output directory")
    if analog:
        from rededa import anvil, composter_socket

        info = flash.read(analog / "composter-port.json")
        points = [p for group in info["cells"] for p in group]
        lo, hi = tuple(map(min, zip(*points))), tuple(map(max, zip(*points)))
        digits = anvil.read_blocks(world, lo, hi, margin=0)
        image = composter_socket.recover(digits, info)
        firmware = (burn or project) / "firmware"
        expected = flash.load_image(
            firmware / flash.source_name(hardware["top"]), top=hardware["top"]
        )[0]
        program = flash.digest(firmware / "program.hex")
        flash.require(
            image == expected.words
            and info["program_sha256"] == program
            and origin.get("program_sha256", program) == program
            and flash.digest(analog / "firmware/program.hex") == program
            and flash.digest(analog / "exports" / (origin["top"] + ".nbt"))
            == origin["template_sha256"],
            "stored composter digits differ from the assembled program",
        )
        saved = dict(
            status="PASS",
            assembly="PASS",
            words=list(image),
            hex_sha256=info["program_sha256"],
            medium="composter",
            digits=len(points),
        )
    else:
        saved = program_readback.readback(Path(burn) if burn else project, archive=world)
    flash.require(
        saved["assembly"] == "PASS" and saved["status"] == "PASS", "wrong ROM in pasted structure"
    )
    out.mkdir(parents=True)
    shutil.copyfile(paste / "paste.json", out / "paste.json")
    flash.write(out / "readback.json", saved)
    edges = flash.read(project / "closure.json")["clock"]["edges"]
    if burn:
        fallback = 98 if hardware["top"] == flash.TOP else edges
        edges = flash.read(Path(burn) / "flash.json").get("game", {}).get("edges", fallback)
    plan = flash_trial.plan(project, receipt["archive_sha256"], edges)
    if analog:
        period = origin["timing"]["period_gt"]
        plan.update(
            data=info["data_probes"],
            period=period,
            delay=period - 8,
            wait=origin["timing"]["manual_gt"],
        )
    game = flash_trial.observe(project, out, world, plan)
    result = dict(
        format="minechip/nbt-run-1",
        status="PASS",
        hardware=hardware,
        template_sha256=receipt["template_sha256"],
        archive_sha256=receipt["archive_sha256"],
        program_sha256=saved["hex_sha256"],
        game=game,
    )
    flash.write(out / "verify.json", result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("paste", type=Path)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--analog", type=Path, help="assembled composter board")
    p.add_argument("--burn", type=Path, help="another burned program on the same CPU")
    args = p.parse_args()
    print(check(**vars(args)))
