"""Run a generated data pack once, read every site, then exercise a pack-free reload."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import uuid

import nbtlib as nbt

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from minechip import verify
from minechip.lab.assembly import PACK, inspect, require, take_path
from minechip.paths import ROOT
from rededa import anvil, closure, delivery, evidence_audit, lvs, qualify, runtime
from rededa.export import dump, xyz
from rededa.verify.device_lab import fresh, same


def controls(layout, events, command):
    """Both the step lever and the optional ring RUN lever must stay low."""
    kinds = [r["kind"] for r in events]
    require(
        kinds[:2] == ["READY", "ASSEMBLE"]
        and kinds[-3:] == ["WAIT", "SETTLED", "COMPLETE"]
        and events[1]["detail"] == command
        and events[-3]["detail"] == "ASSEMBLY"
        and all(r["vector"] == "-1" for r in events)
        and all(r["tick"] == events[1]["tick"] for r in events[:-2])
        and int(events[-2]["tick"]) > int(events[1]["tick"])
        and events[-1]["tick"] == events[-2]["tick"],
        "expected one function invocation and a complete settle window",
    )
    pins = {}
    if layout.get("clock"):
        pins["clock"] = layout["inputs"][layout["clock"]]
    if layout.get("oscillator"):
        pins["W0"] = layout["oscillator"]["run"]
    watched = set(pins) | {f"Q{i}" for i in range(len(layout.get("registers", {})))}
    require(sorted(kinds[2:-3]) == sorted(watched), "unexpected changes during assembly")
    for kind, point in pins.items():
        seen = [r for r in events if r["kind"] == kind]
        prefix = ", ".join(map(str, point)) + " Block{minecraft:lever}["
        require(
            len(seen) == 1
            and seen[0]["detail"].startswith(prefix)
            and "powered=false" in seen[0]["detail"],
            f"{kind} missing or active during assembly",
        )


def audit(project, take):
    layout, record, signoff = inspect(project)
    folder = take_path(take)
    world = folder / "saves/chip"
    item = record["files"]["datapack"]
    archive = world / "datapacks" / PACK
    packs = nbt.load(world / "level.dat")["Data"]["DataPacks"]["Enabled"]
    require(
        [str(v) for v in packs if v.startswith("file/")] == ["file/" + PACK]
        and closure.digest(archive) == item["sha256"],
        "loaded data pack differs from the verified export",
    )
    command = f"execute positioned {xyz(record['low'])} run {item['command'][1:]}"
    chunks = record["construction"]["chunks"]
    status = qualify.read(folder / "status.json")
    verify._match(
        status,
        "data pack",
        status="PASS",
        phase="FINISHED",
        errors=0,
        build_only=True,
        reload=False,
        chunks=chunks,
        added_tickets=chunks,
        keep_chunks=True,
        commands_placed=0,
        assembly=command,
        palette_size=0,
        inspected_positions=record["blocks"],
        vector=-1,
        q_bits=len(layout["registers"]),
        total_vectors=signoff["samples_per_load"],
    )
    require(
        not any(
            (folder / f).exists() for f in ("place.mcfunction", "inspect.mcfunction", "failure.txt")
        ),
        "unexpected ordinary placement files or failed lab run",
    )
    controls(layout, list(verify._rows(folder / "events.csv")), command)
    # The ticket checker consumes geometry in command syntax. This rectangle
    # is never sent to Minecraft. Include the /place far column as in LabPlan.
    tickets = nbt.load(world / "dimensions/minecraft/overworld/data/minecraft/chunk_tickets.dat")
    x, y, z = record["high"]
    box = f"fill {xyz(record['low'])} {x + 1} {y} {z + 1} minecraft:air"
    require(
        evidence_audit.check_tickets([box], tickets["data"]["tickets"]) == chunks,
        "missing or extra loading tickets",
    )
    report = anvil.audit(world, layout)
    require(report["status"] == "PASS", f"saved hardware differs: {report['differences'][:3]}")
    require(
        report["versions"] == {5136: report["chunks"]} and report["idle"]["pending_ticks"] == 0,
        "wrong world version or unsettled circuit",
    )
    delivery.check_parked(layout, world)
    blocks = anvil.read_blocks(world, tuple(record["low"]), tuple(record["high"]), margin=0)
    require(len(blocks) == record["blocks"], "unexpected circuit blocks")
    graph = lvs.extract(layout, blocks).graph
    same(graph, qualify.read(project / "physical.json"), "saved physical graph")
    count = verify._readback(folder / "readback.txt", set(blocks), report["snapshot_sha256"])
    require(count == record["blocks"], "unexpected Java readback count")
    initial = tuple(
        "".join(str(report["idle"][k][name]) for name in layout[k])
        for k in ("inputs", "outputs", "registers")
    )
    verify._initial(folder / "initial.csv", initial, status)
    result = dict(
        format="minechip/assembly-test-1",
        status="PASS",
        java="26.4",
        top=record["top"],
        take=take,
        command="/" + command,
        dimensions=record["size"],
        parts=item["count"],
        chunks=chunks,
        blocks=count,
        ordinary_placements=0,
        idle=report["idle"],
        data_pack_sha256=item["sha256"],
        snapshot_sha256=report["snapshot_sha256"],
        physical_graph_sha256=signoff["physical_graph_sha256"],
    )
    return result, layout, initial, signoff


TRACES = (
    "samples.csv",
    "states.csv",
    "initial.csv",
    "timing.csv",
    "events.csv",
    "activity.csv",
    "status.json",
)


def saved_name(name):
    return "reload.csv" if name == "samples.csv" else "reload_" + name


def trial(project, folder, layout, initial, signature, reload_take):
    """Reuse the independent state, probe, timing, activity and event checker."""
    origin = take_path(reload_take)
    save = origin / "saves/chip"
    enabled = nbt.load(save / "level.dat")["Data"]["DataPacks"]["Enabled"]
    require(
        not any((save / "datapacks").glob("*"))
        and not any(name.startswith("file/") for name in enabled),
        "installer pack still present at reload",
    )
    for name in TRACES:
        require(
            closure.digest(origin / name) == closure.digest(folder / saved_name(name)),
            f"reload trace differs from the lab copy: {name}",
        )
    report = qualify.read(project / "report.json")
    report["game"] = {"vectors_per_run": signature["samples_per_load"]}
    cases = verify._program(project, report, layout)
    prediction = evidence_audit.Circuit(layout).predict(cases, initial)
    chunks = len({(x // 16, z // 16) for x, _, z, *_ in layout["blocks"]})
    for name in ("lab.json", "test.txt"):
        require(closure.digest(folder / name) == signature["bindings"][name], f"changed {name}")
    activity, probes = verify._trial(folder, "reload", cases, initial, prediction, chunks)
    return dict(take=reload_take, samples=len(cases), probe_sha256=probes, activity=activity)


def exercise(project, out, take, layout):
    """Drive a fresh copy of the assembled world without the installer pack."""
    source = take_path(take) / "saves/chip"
    for name in ("lab.json", "test.txt"):
        shutil.copyfile(project / name, out / name)
    # In reload mode the lab uses these coordinates only for observation.
    # The exported hardware has no world-only showcase or decorations.
    with (out / "place.mcfunction").open("x", encoding="utf8") as inspect_list:
        for x, y, z, block, *_ in layout["blocks"]:
            print(f"setblock {x} {y} {z} minecraft:{block}", file=inspect_list)
    with TemporaryDirectory(dir=out) as temp:
        clean = Path(temp) / "chip"
        shutil.copytree(
            source,
            clean,
            ignore=shutil.ignore_patterns("players", "datapacks", "session.lock", "level.dat_old"),
        )
        meta = nbt.load(clean / "level.dat")
        meta["Data"].pop("singleplayer_uuid", None)
        meta["Data"]["DataPacks"]["Enabled"] = nbt.List[nbt.String]([nbt.String("vanilla")])
        meta.save()
        data = qualify.run_lab(out, "recheck_" + uuid.uuid4().hex[:10], reload=clean)
    for name in TRACES:
        shutil.copyfile(data / name, out / saved_name(name))
    return data.name


def run(project, out, *, replay=False):
    if replay:
        expected = qualify.read(out / "assembly.json")
        take = expected["take"]
    else:
        inspect(project)
        fresh(out)
        take = "assemble_" + uuid.uuid4().hex[:10]
        print("Java 26.4 |", take, flush=True)
        args = [
            *runtime.lab_command(),
            "-Take",
            take,
            "-Build",
            str(project.resolve()),
            "-BuildOnly",
            "-WaitForExit",
            "-Assemble",
        ]
        subprocess.run(args, cwd=ROOT, check=True)
    result, layout, initial, signature = audit(project, take)
    print(
        "Function PASS |",
        result["parts"],
        "templates |",
        result["blocks"],
        "blocks |",
        result["command"],
        flush=True,
    )
    reload_take = (
        expected["pack_free_reload"]["take"] if replay else exercise(project, out, take, layout)
    )
    result["pack_free_reload"] = trial(project, out, layout, initial, signature, reload_take)
    if replay:
        same(result, expected, "assembly receipt")
    else:
        dump(out / "assembly.json", result)
    print(
        "Reload PASS |", result["pack_free_reload"]["samples"], "samples |", out / "assembly.json"
    )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="recheck the original lab save and archived measurements",
    )
    args = parser.parse_args(argv)
    run(args.project, args.out, replay=args.verify)


if __name__ == "__main__":
    main()
