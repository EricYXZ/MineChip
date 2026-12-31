"""Offline paired replay of local MESH repairs. No solver or compiler is launched.

For example, in the directory containing the frozen anonymous gate cut:

    python -m tools.hybrid4.mesh_rescue_replay screen-01 paired-01 rescue-01
    python -m tools.hybrid4.mesh_rescue_replay screen-01 paired-01 rescue-01 --replay

Both runs first authenticate the two original native responses, diagnostics
and proof binding via paired_mesh. Their rejected observations are immutable.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import lab_io as io, mesh_local_probe as probe, mesh_recover, paired_mesh
from .mesh_rescue import Limits, run as local_run


def run(source, paired, folder, *, replay=False, limits=Limits()):
    source, paired, folder = map(Path, (source, paired, folder))
    for parent in (source, paired):
        require(not folder.resolve().is_relative_to(parent.resolve()), "output overlaps frozen input")
    original = paired_mesh.run(paired, source, replay=True)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    settings = dict(format="minechip/local-mesh-1", paired=digest(paired / "result.json"),
                    proof=digest(source / "receipt.json"), limits=asdict(limits))
    io.freeze(folder / "settings.json", settings, replay)
    observations = {}
    for key in ("original", "candidate"):
        before, out = paired / key, folder / key
        if not replay:
            out.mkdir()
        solve = io.read(before / "solve.json")
        require(solve["code"] == 0, "cannot repair an absent route")
        request = (source / (key + ".mesh")).read_bytes()
        response = probe._archived(before, solve, "response", "paths.txt.gz")
        output, trace, result = local_run(request, response, limits)
        require(result["original"] == solve["response"] and result["request"] == solve["request"]
                and result["before"] == original["observations"][key].get("collisions", 0),
                "unbound native parent")
        if replay:
            require(probe._archived(out, result, "response", "paths.txt.gz") == output,
                    "local paths differ on replay")
        else:
            require(mesh_recover._store(out, output, "paths.txt.gz") == result["response"],
                    "local response write failed")
        io.freeze(out / "trace.json", trace, replay)
        report = dict(**result, trace=digest(out / "trace.json"), native=digest(before / "solve.json"))
        observations[key] = io.freeze(out / "result.json", report, replay)
        print(key, result["before"], "->", result["after"], result["physical"], flush=True)
    a, b = (v["physical"] for v in observations.values())
    routed = all(m["status"] == "ROUTED" and m["moved"] == 0 for m in (a, b))
    win = (routed and b["horizontal"] + b["torches"] < a["horizontal"] + a["torches"]
           and b["mesh_rt"] <= a["mesh_rt"])
    comparison = dict(format="minechip/paired-local-mesh-1", production=False,
                      status="SCREENED" if win else "REJECT", both_routed=routed,
                      settings=digest(folder / "settings.json"), observations=observations)
    return io.freeze(folder / "result.json", comparison, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("paired", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--replay", action="store_true")
    print(run(**vars(parser.parse_args(argv)))["status"])


if __name__ == "__main__":
    main()
