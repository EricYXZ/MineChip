"""Build and qualify a new singleplayer save. Never modify an existing world."""

import csv
import shutil
import subprocess
import uuid

import nbtlib as n

from .. import runtime

from minechip.paths import ROOT


def run(top, out, l, vectors):
    for x, y, z in l.blocks:
        if abs(x) > 85 or abs(z) > 85 or y < 59:
            raise ValueError(
                "world exceeds the local single-player test footprint (±85 X/Z, Y >= 59)"
            )
    if not l.inputs:
        raise ValueError("the game test requires at least one input")
    name = "RedstoneEDA-" + top
    saves = runtime.saves()
    if not saves.is_dir():
        raise ValueError("missing 26.4 instance")
    key = uuid.uuid4().hex[:10]
    target = saves / name
    if target.exists():
        target = saves / (name + "-" + key)

    def trial(phase, previous=None):
        take = phase + key
        folder = ROOT / "build/lab" / take
        args = [
            *runtime.lab_command(),
            "-Take",
            take,
            "-Build",
            str(out.resolve()),
            "-WaitForExit",
        ]
        if previous:
            args += ["-Reload", str(previous)]
        print(f"Java 26.4 | {phase} | {folder}", flush=True)
        subprocess.run(args, cwd=ROOT, check=True, timeout=360)
        trace = folder / "samples.csv"
        shutil.copyfile(trace, out / (phase + ".csv"))
        rows = list(csv.DictReader(trace.read_text().splitlines()))
        tests = vectors + [vectors[0]]
        if len(rows) != len(tests):
            raise ValueError(f"incomplete in-game trace: {trace}")
        for row, (a, b) in zip(rows, tests):
            if row["status"] != "PASS" or (
                row["inputs"],
                row["expected"],
                row["observed"],
            ) != (a, b, b):
                raise ValueError(f"game mismatch: {row} ({trace})")
        if not previous:
            text = (folder / "readback.txt").read_text()
            (out / "readback.txt").write_text(text)
            actual = {}
            for line in text.splitlines():
                at, state = line.split(" Block{minecraft:")
                actual[tuple(map(int, at.split(", ")))] = state
            for p, block in l.blocks.items():
                state = actual.get(p, "")
                if state.split("}")[0] != block.split("[")[0]:
                    raise ValueError(f"bad game block {p}: {state} expected {block}")
                if "[" in block:
                    for prop in block.split("[")[1][:-1].split(","):
                        if prop not in state:
                            raise ValueError(f"bad block state at {p}: {state}")
        return folder / "saves/chip"

    source = trial("placed")
    clean = source.parents[1] / "release"
    shutil.copytree(
        source,
        clean,
        ignore=shutil.ignore_patterns("players", "session.lock", "level.dat_old"),
    )
    f = n.load(clean / "level.dat")
    f["Data"].pop("singleplayer_uuid", None)
    f["Data"]["DataPacks"]["Enabled"] = n.List[n.String]([n.String("vanilla")])
    f.save()
    trial("reloaded", clean)
    shutil.copytree(clean, target)
    shutil.make_archive(str(out / top), "zip", root_dir=saves, base_dir=target.name)
    return dict(
        status="PASS",
        save=str(target),
        game="Java 26.4",
        blocks_checked=len(l.blocks),
        vectors_per_run=len(vectors),
        runs=["placed", "reloaded"],
        return_to_zero=True,
    )
