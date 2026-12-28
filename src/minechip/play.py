"""Run an optional, rate-limited local console on a disposable Ember Well copy.

The new single-player world receives physical lever operations only. There is
no mod or datapack dependency in the released save and no access to the user's
worlds. No RTL, expected state, expected lamp words or firmware is sent to
the console. It sees the verified IO coordinates and public timing contract.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import uuid
import zipfile

from .paths import ROOT

BOARD_EDGES = {"vex_snake": 96, "serv_well8": 667, "vex_well8": 94, "vex_rom8": 94, "vex_flash8": 94}


def _read(path):
    return json.loads(path.read_bytes())


def _world_identity(path):
    """The exporter puts the two world identifiers before the voxel array."""
    fields = {}
    with path.open("rb") as stream:
        for line in stream:
            if line.startswith(b'  "blocks": ['):
                break
            if line.startswith((b'  "brand": ', b'  "world_name": ')):
                fields.update(json.loads(b"{" + line.rstrip().rstrip(b",") + b"}"))
            if fields.keys() == {"brand", "world_name"}:
                return fields
    raise ValueError("missing MineChip world or brand metadata")


def check_release(project):
    """Stream-check an already closed local board before interactive play.

    Startup validates the receipts and their files without building a second
    in-memory graph of half a million voxels. Qualification, full acceptance
    tests and `minechip verify` still perform physical extraction independently.
    """
    from rededa import closure
    from . import verify

    project = Path(project)
    frozen = _read(project / "signoff.json")
    signed = _read(project / "closure.json")
    report = _read(project / "report.json")
    top = signed["top"]
    game = report["game"]
    if (
        top not in BOARD_EDGES
        or top != report["top"]
        or signed.get("status") != "CLOSED"
        or signed.get("game") != "PASS"
        or signed["signoff_sha256"] != closure.digest(project / "signoff.json")
        or any(signed.get(k) != v for k, v in frozen.items() if k != "bindings")
        or frozen["top"] != top
        or frozen["formal"]["status"] != "PROVED"
        or frozen["drc"] != "PASS"
        or frozen["lvs"] != "PASS"
        or not {"input.sv", "layout.json", "physical.json", "pin-map.json", "osc.json", "lab.json"}
        <= frozen["bindings"].keys()
        or (top in ("vex_well8", "vex_rom8", "vex_flash8", "vex_snake") and frozen.get("phase", {}).get("status") != "PROVED")
        or (top in ("vex_rom8", "vex_flash8", "vex_snake") and (
            frozen.get("program_rom", {}).get("assembly") != "PASS"
            or signed.get("program_readback", {}).get("status") != "PASS"
            or signed.get("clock", {}).get("program_rom", {}).get("samples") != BOARD_EDGES[top]
        ))
        or game["status"] != "PASS"
        or game["game"] != "Java 26.4"
        or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", game["lab"])
        or signed["clock"] != game["autonomous"]
        or signed["clock"]["status"] != "PASS"
        or signed["clock"]["edges"] != BOARD_EDGES[top]
        or frozen["bindings"] != closure._bindings(project)
    ):
        raise ValueError("inconsistent or altered board release")
    if closure.digest(project / (top + ".zip")) != signed["archive_sha256"]:
        raise ValueError("world differs from the closed archive")
    archive = verify._archive(project, top, game, _world_identity(project / "layout.json"), False)
    if archive["sha256"] != signed["archive_sha256"]:
        raise ValueError("archive changed while preparing the game")
    return dict(top=top, archive=archive)


def console_plan(project, *, rate=600, check=False):
    """Read only the signed interface and viewing coordinates, never the test trace."""
    closure = _read(project / "closure.json")
    width = 16 if closure.get("top") == "vex_snake" else 8
    if (
        closure.get("status") != "CLOSED"
        or closure.get("top") not in BOARD_EDGES
        or closure.get("lamp_panel", {}).get("size") != [width, 16]
        or closure["clock"]["status"] != "PASS"
        or closure["clock"]["edges"] != BOARD_EDGES[closure["top"]]
    ):
        raise ValueError("play requires an approved 8x16 or 16x16 board")
    if type(rate) is not int or not 200 <= rate <= 3000:
        raise ValueError("choose a maximum of 200..3000 GT/s")
    clock = _read(project / "osc.json")
    pads = _read(project / "pin-map.json")["pins"]
    names = ["reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4)), "clk"]
    if closure["top"] == "vex_snake":
        names = ["reset", "pause", "up", "right", "down", "left", "wrap", "seed", "clk"]
    switches = {p["name"]: p["contact"] for p in pads if p["kind"] in ("input", "clock")}
    lights = {p["name"]: p["contact"] for p in pads if p["kind"] == "output"}
    if (
        set(switches) != set(names)
        or switches["clk"] != clock["clock"]
        or [p["contact"] for p in pads if p["kind"] == "run"] != [clock["run"]]
        or set(lights) != {f"led[{i}]" for i in range(16 * width)}
    ):
        raise ValueError("wrong keyboard, RUN or lamp interface")
    views = _read(project / "showcase.json")["views"]
    return dict(
        format="minechip/well-console-1",
        edges=closure["clock"]["edges"],
        rate=rate,
        check=check,
        switches=[switches[k] for k in names],
        run=clock["run"],
        root=clock["root"],
        lamps=[lights[f"led[{i}]"] for i in range(16 * width)],
        wait=closure["timing"]["sample_gt"],
        period=closure["clock"]["period_gt"],
        delay=closure["clock"]["sample_delay_gt"],
        screen=views["outputs"],
        desk=views["spawn"],
    )


def validate_loop(project, dest, record):
    """The patched wells mirror each four-pixel row of the factory run.

    Check this metamorphic relation on *observed* lamps, independently of
    the firmware model. The first board edge (boot reset) was replaced by
    four write pulses and a normal reset from the physical panel.
    """
    closure = _read(project / "closure.json")
    total = closure["clock"]["edges"]
    if total not in BOARD_EDGES.values() or (
        "top" in closure and BOARD_EDGES.get(closure["top"]) != total
    ):
        raise ValueError("unknown board clock contract")
    if (
        record.get("program_inputs") != [0xC3, 0xF7, 0x3B, 0xFF, 0x01]
        or record.get("samples") != total - 1
        or record.get("world_sha256") != closure["archive_sha256"]
    ):
        raise ValueError("program inputs or world mismatch")
    with (dest / "player-lamps.csv").open(encoding="ascii", newline="") as f:
        observed = list(csv.DictReader(f))
    with (project / "run-trace.csv").open(encoding="utf-8-sig", newline="") as f:
        reference = list(csv.DictReader(f))
    if len(observed) != total - 1 or len(reference) != total:
        raise ValueError("incomplete lamp record")
    changes = 0
    previous = 0
    first = int(observed[0]["rise_gt"])
    for edge, (row, original) in enumerate(zip(observed, reference[1:], strict=True), 1):
        bits = original["observed"]
        expected = "".join(bits[i : i + 4][::-1] for i in range(0, 128, 4))
        rise = first + (edge - 1) * closure["clock"]["period_gt"]
        value = int(row["led_hex"], 16)
        if (
            original["status"] != "PASS"
            or int(original["edge"]) != edge
            or len(bits) != 128
            or set(bits) - set("01")
            or int(row["edge"]) != edge
            or int(row["rise_gt"]) != rise
            or int(row["sample_gt"]) != rise + closure["clock"]["sample_delay_gt"]
            or value != int(expected[::-1], 2)
        ):
            raise ValueError(f"programmed board differs at running edge {edge}")
        changes += int(value != previous)
        previous = value
    if changes != 32:
        raise ValueError("missing display changes")
    return changes


def play(project, *, rate=600, check=False, check_loop=False):
    from rededa import runtime
    from . import verify

    project = Path(project).resolve()
    if _read(project / "closure.json").get("top")=="vex_snake":
        from . import snake_play
        return snake_play.play(project,rate=rate,check=check or check_loop)
    check = check or check_loop
    config = console_plan(project, rate=rate, check=check)
    config["loop"] = check_loop
    print("Checking the released world and physical interface...", flush=True)
    signed = verify.verify(project) if check else check_release(project)
    config["archive"] = signed["archive"]["sha256"]
    raw = (project / (signed["top"] + ".zip")).read_bytes()
    if hashlib.sha256(raw).hexdigest() != signed["archive"]["sha256"]:
        raise ValueError("archive changed after verification")
    take = "play_" + uuid.uuid4().hex[:10]
    with tempfile.TemporaryDirectory(prefix="minechip-play-") as d:
        folder = Path(d)
        world = folder / "clean"
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            archive.extractall(world)
        (copy,) = world.iterdir()
        if not (copy / "level.dat").is_file():
            raise ValueError("invalid game copy")
        settings = folder / "well.json"
        settings.write_text(json.dumps(config), encoding="utf8")
        args = [
            *runtime.lab_command(),
            "-Take",
            take,
            "-Build",
            str(project),
            "-Reload",
            str(copy),
            "-Play",
            str(settings),
        ]
        if check:
            args += ["-WaitForExit"]
        print(f"Ember Well | isolated copy {take} | limit {rate} GT/s", flush=True)
        subprocess.run(args, cwd=ROOT, check=True)
    dest = ROOT / "build/lab" / take
    if check:
        record = _read(dest / "play-status.json")
        if (
            record.get("status") != "PASS"
            or record["checks"] != (1 if check_loop else 3)
            or record["switches_written"] < 1
            or record["peak_rate_limit"] != rate
            or record["outputs"] != (["f0c"] if check_loop else ["f0c", "f0c00", "f03"])
            or record["running"]
            or record["clock"]
        ):
            raise ValueError(f"incomplete console smoke test in {dest}")
        if check_loop:
            changes = validate_loop(project, dest, record)
            print(
                f"PASS | {record['samples']} clock samples after 5 manual pulses | {changes} updates | {dest}",
                flush=True,
            )
        else:
            print(
                "PASS | two new programs, first display change, step, pause and shutdown",
                flush=True,
            )
    else:
        print("在游戏中输入 /well play FC F3。 /well pause 停钟，/well help 查看命令。")
    return dest


def main(argv=None):
    p = argparse.ArgumentParser(prog="minechip play", description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("--rate", type=int, default=600, help="GT/s cap during bounded fast-forward")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--check-loop",
        action="store_true",
        help="test a complete programmed run on an isolated copy",
    )
    mode.add_argument(
        "--check", action="store_true", help="run a hidden lever and display acceptance test"
    )
    play(**vars(p.parse_args(argv)))
    return 0
