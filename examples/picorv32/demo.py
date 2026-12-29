"""Create a second, stopped world with the RAM program already active.

Only operations on real input levers advance the board. No circuit blocks
or stored bits are edited. A second launch from the actual demo ZIP must
retain every state bit and continue counting before returning to ROM.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import tempfile
import uuid
import zipfile

import nbtlib as nbt

from rededa import anvil, qualify as lab
from rededa.export import dump

from .build import manual
from .firmware import TOP, bits
from .qualify import require
from .replay import dataset, digest, read_csv
from .simulate import graph, run


def unpack(archive, target):
    """Accept one vanilla world folder, without local path references."""
    with zipfile.ZipFile(archive) as package:
        names = set()
        for entry in package.infolist():
            parts = entry.filename.split("/")
            require(
                len(parts) > 1
                and all(x not in ("", ".", "..") and "\\" not in x and ":" not in x for x in parts),
                "invalid world path",
            )
            names.add(parts[0])
        require(len(names) == 1 and package.testzip() is None, "invalid world archive")
        world = target / names.pop()
        package.extractall(target)
        require((world / "level.dat").is_file(), "missing level.dat")
    return world


def continue_cases(initial, rows):
    out, q = initial.lamps, initial.state
    yield "0" * 9, out, q
    for row in rows:
        switches = bits(row.switches)
        yield switches + "0", out, q
        out, q = row.lamps, row.state
        yield switches + "1", out, q
        yield switches + "0", out, q


def trial(stage, evidence, script, world, count, initial, label):
    evidence.mkdir()
    (stage / "test.txt").write_bytes(script.encode("ascii"))
    source = lab.run_lab(stage, f"pico_{label}_{uuid.uuid4().hex[:10]}", reload=world)
    for name in ("test.txt", "lab.json"):
        shutil.copyfile(stage / name, evidence / name)
    for name in ("states.csv", "timing.csv", "status.json", "initial.csv", "samples.csv"):
        target = label + ".csv" if name == "samples.csv" else label + "_" + name
        shutil.copyfile(source / name, evidence / target)
    status = lab.read(source / "status.json")
    require(
        status["reload"]
        and not status["build_only"]
        and status["status"] == "PASS"
        and status["commands_placed"] == status["errors"] == 0
        and status["total_vectors"] == count,
        f"{label}: incomplete or non-reload run",
    )
    (first,) = read_csv(source / "initial.csv")
    require(
        first["status"] == "PASS"
        and first["inputs"] == "0" * 9
        and first["clock"] == "0"
        and first["pending_ticks"] == "0"
        and (first["observed"], first["observed_q"]) == initial,
        f"{label}: saved lamps or registers differ before touching any lever",
    )
    require(lab.verify_trace(evidence, label) == count, f"{label}: unexpected vector count")
    return source


def audit(project, world, edge, target):
    """The demo has a declared, nonzero idle state. The signed layout stays unchanged."""
    net = lab.read(project / "netlist.json")
    q = dict(zip(net["state"], map(int, edge.state), strict=True))
    lamps = dict(zip(net["outputs"], map(int, edge.lamps), strict=True))
    layout = lab.read(project / "layout.json")
    result = anvil.audit(world, {**layout, "idle_state": q, "idle_outputs": lamps})
    dump(target, result)
    require(result["status"] == "PASS", f"demo material or state differs, see {target}")
    idle = result["idle"]
    require(
        idle["registers"] == q
        and idle["outputs"] == lamps
        and not any(idle["inputs"].values())
        and not idle["run"]
        and not idle["pending_ticks"],
        "world was not parked in the requested state",
    )
    return result


def build(project, out):
    project = Path(project).resolve()
    out = Path(out).resolve()
    source = project / f"{TOP}.zip"
    payload = dataset(project, game=True)
    signed = lab.read(project / "signoff.json")
    for name in ("place.mcfunction", "lab.json", "layout.json"):
        require(digest(project / name) == signed["bindings"][name], f"changed project file {name}")
    pins = manual()
    rows = run(pins + [0] * 12 + [1] + [0] * 12, graph())
    parked = rows[len(pins) - 1]
    follow = rows[len(pins) :]
    require(
        (parked.led, follow[11].led, follow[12].led, follow[-1].led) == (0x322, 0x323, 0, 0xA5)
        and all(not r.trap for r in rows),
        "unexpected demo program",
    )
    # This extra input setup returns BOOT to zero without a clock edge.
    # The latched boot selection and every state bit must be preserved.
    park = "test " + "0" * 9 + " " + parked.lamps + " " + parked.state
    text = (project / "test.txt").read_text(encoding="ascii")
    start = text.rstrip() + "\n" + park + "\n"
    header = [line for line in text.splitlines() if not line.startswith(("test ", "init "))]
    cycles = list(continue_cases(parked, follow))
    restart = (
        "\n".join([*header, "init " + parked.state, *("test " + " ".join(c) for c in cycles)])
        + "\n"
    )
    out.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="demo-", dir=out) as tmp:
        stage = Path(tmp)
        for name in ("place.mcfunction", "lab.json"):
            shutil.copyfile(project / name, stage / name)
        original = unpack(source, stage / "original")
        loaded = trial(
            stage,
            out / "program",
            start,
            original,
            3 * len(pins) + 2,
            ("0" * 24, "0" * payload["q"]),
            "program",
        )
        clean = lab.clean_save(loaded)
        level = nbt.load(clean / "level.dat")
        level["Data"]["LevelName"] = nbt.String("MineChip  ·  PicoRV32  |  RAM 计数器 0322")
        level.save()
        archive = out / "PicoRV32-RAM.zip"
        with zipfile.ZipFile(archive, "x", zipfile.ZIP_DEFLATED, compresslevel=6) as package:
            for path in sorted(clean.rglob("*")):
                if path.is_file():
                    package.write(
                        path, "MineChip-PicoRV32-RAM/" + path.relative_to(clean).as_posix()
                    )
        copy = unpack(archive, stage / "extracted")
        result = audit(project, copy, parked, out / "audit.json")
        require(result["blocks_checked"] == signed["blocks"], "wrong demo block count")
        resumed = trial(
            stage,
            out / "resume",
            restart,
            copy,
            len(cycles),
            (parked.lamps, parked.state),
            "resume",
        )
        summary = dict(
            status="PASS",
            scope="retained RAM demo",
            original_sha256=digest(source),
            demo_sha256=digest(archive),
            snapshot_sha256=result["snapshot_sha256"],
            programmed=loaded.name,
            resumed=resumed.name,
            blocks=result["blocks_checked"],
            startup_q_bits=payload["q"],
            startup_led=parked.led,
            after_12_edges=follow[11].led,
            after_reset=follow[12].led,
            after_12_rom_edges=follow[-1].led,
            program_samples=3 * len(pins) + 2,
            resume_samples=len(cycles),
        )
        dump(out / "demo.json", summary)
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="CLOSED PicoRV32 project")
    parser.add_argument("--out", type=Path, required=True, help="new demo directory")
    print(json.dumps(build(**vars(parser.parse_args())), indent=2))
