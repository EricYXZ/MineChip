"""Source-bound cold compiles and two independent world qualifications per design.

Each compile, including a hash-seed repeat, starts with a new public CLI
process and empty output tree. Keep every rejected observation in sequence.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from minechip.paths import ROOT
from rededa.frontend.source_set import resolve
from tools.quiet_host import QuietHost, clean_record
from tools.weave3_cold import cases
from tools.weave3_micro.meter import digest, require
from . import chip_lab, lab_io as io


def describe(index):
    label, paths = cases()[index]
    files, top = resolve([ROOT / name for name in paths])
    return dict(index=index, family=label, entry=list(paths), top=top,
                rtl=[dict(path=p.relative_to(ROOT).as_posix(), sha256=digest(p)) for p in files])


def project_summary(path):
    path = Path(path)
    closure = io.read(path / "closure.json")
    seal = io.read(path / "signoff.json")
    recipe = io.read(path / "recipe.json")
    report = io.read(path / "report.json")
    proof = io.read(path / "formal/equivalence.json")
    require(closure["status"] in ("LAYOUT_PROVED", "CLOSED")
            and closure["signoff_sha256"] == digest(path / "signoff.json")
            and all(closure[k] == v for k, v in seal.items() if k != "bindings")
            and not recipe["parameters"] and not recipe["defines"]
            and all(recipe["physical"].get(k) is None for k in ("grid", "floorplan"))
            and seal["drc"] == seal["lvs"] == seal["timing"]["status"] == "PASS"
            and proof["status"] == seal["formal"]["status"] == "PROVED"
            and proof["physical_graph_sha256"] == seal["physical_graph_sha256"]
            and proof["proof_engine"] == "redproof-native",
            "cold implementation used a non-default or unproved path")
    for name, checksum in seal["bindings"].items():
        require((path / name).resolve().is_relative_to(path.resolve())
                and checksum == digest(path / name), f"modified cold artifact {name}")
    layout = io.read(path / "layout.json")
    require(len(layout["blocks"]) == seal["blocks"], "inconsistent physical block count")
    pins = io.read(path / "pin-map.json")["pins"]
    heights = sorted({p["contact"][1] for p in pins})
    receipt = dict(top=seal["top"], signoff=digest(path / "signoff.json"),
                   layout=seal["bindings"]["layout.json"], blocks=seal["blocks"],
                   size=seal["size"], volume=seal["volume"], checked=proof["checked_bits"],
                   rtl=proof["rtl_sha256"], delay_rt=report["delay_rt"],
                   period_gt=seal["timing"].get("oscillator_gt"), pins=len(pins),
                   heights=heights, physical=seal["physical_graph_sha256"])
    if "io_package" in seal:
        body = seal["io_package"]
        require(len(heights) == 1 and body["audit"]["status"] == "PASS"
                and body["parent_layout_sha256"] == digest(path / "bare/layout.json")
                and body["parent_signoff_sha256"] == digest(path / "bare/signoff.json"),
                "wrong package or non-coplanar terminals")
        receipt["package"] = body
    return receipt


def compile_case(root, index, *, hash_seed=1729, replay=False, attempts=3):
    root = Path(root).resolve()
    record = describe(index)
    if not replay:
        root.mkdir(parents=True, exist_ok=False)
    io.freeze(root / "selection.json", dict(format="minechip/public-cold-1",
              hash_seed=hash_seed, attempts=attempts, design=record), replay)
    for i in range(1, attempts + 1):
        run = root / f"candidate-{i:03}"
        project = run / "die"
        if not replay:
            run.mkdir()
            watcher = QuietHost()
            command = [sys.executable, "-X", "utf8", "-u", "-m", "minechip",
                       *record["entry"], "--out", str(project)]
            env = dict(os.environ, PYTHONHASHSEED=str(hash_seed), PYTHONUTF8="1")
            try:
                with watcher:
                    subprocess.run(command, check=True, cwd=ROOT, env=env)
            finally:
                io.freeze(run / "host.json", watcher.record, False)
        if clean_record(io.read(run / "host.json")):
            break
        print("INVALID host", run, flush=True)
    else:
        raise ValueError("no clean cold compile")
    require({x.name for x in root.glob("candidate-*")} ==
            {f"candidate-{n:03}" for n in range(1, i + 1)}, "surplus or missing cold trial")
    bare = project_summary(project)
    packed = project_summary(project / "packaged")
    require("package" not in bare and "package" in packed and bare["top"] == record["top"]
            and packed["package"]["parent_layout_sha256"] == bare["layout"]
            and packed["package"]["parent_signoff_sha256"] == bare["signoff"]
            and all(bare[k] == packed[k] for k in ("top", "checked", "rtl", "pins")),
            "disconnected or incomplete package")
    result = dict(format="minechip/public-receipt-1", selection=digest(root / "selection.json"),
                  accepted=run.name, bare=bare, packaged=packed,
                  hosts=[digest(root / f"candidate-{j:03}/host.json") for j in range(1, i+1)])
    io.freeze(root / "compile.json", result, replay)
    return project


def release_case(project, root, *, attempts=5, replay=False):
    root = Path(root)
    if not replay:
        root.mkdir(parents=True, exist_ok=False)
    result = {}
    for key in ("bare", "packaged"):
        source = project if key == "bare" else project / "packaged"
        rows = []
        for n in range(1, attempts + 1):
            trial = root / f"{key}-{n:03}"
            candidate = root / f"board-{key}-{n:03}"
            if not replay:
                # No nested, unrelated package in the bare witness.
                def ignore(folder, names):
                    return {"packaged"} if Path(folder) == source and "packaged" in names else set()
                shutil.copytree(source, candidate, ignore=ignore)
            data = chip_lab.release(None if replay else candidate, trial, replay=replay)
            rows.append(dict(name=trial.name, status=data["status"], digest=digest(trial / "result.json")))
            print(key, trial.name, data["status"], flush=True)
            if data["status"] == "CLOSED":
                break
            require(data["status"] == "INVALID", "electrical or launch failure")
        else:
            raise ValueError("no clean release")
        result[key] = rows
    return io.freeze(root / "releases.json", result, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("compile", "release", "replay"))
    parser.add_argument("index", type=int)
    parser.add_argument("out", type=Path)
    parser.add_argument("--hash-seed", type=int, default=1729)
    parser.add_argument("--attempts", type=int, default=3)
    args = parser.parse_args(argv)
    require(0 <= args.index < len(cases()) and 0 <= args.hash_seed < 2**32 and args.attempts >= 1,
            "invalid trial identity")
    project = compile_case(args.out, args.index, hash_seed=args.hash_seed,
                           replay=args.action != "compile", attempts=args.attempts)
    if args.action == "release" or (args.action == "replay" and (args.out / "java").exists()):
        release_case(project, args.out / "java", replay=args.action == "replay")
    print("PASS", project)


if __name__ == "__main__":
    main()
