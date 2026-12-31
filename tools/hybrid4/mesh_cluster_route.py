"""Matched cold routing of the two isolated anonymous placement candidates.

The default mode is offline verification of already captured results.
Only --measure explicitly builds and launches the native solver. The input
has no old paths and retains the original solver seed and round budget.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rededa.synth import refine
from tools.weave3_micro.meter import digest

from . import lab_io as io, mesh_local_probe as probe, mesh_recover
from .mesh_cluster_place import Config
from .mesh_cluster_screen import run as prepare
from .mesh_cut import require


def _solve(path, command, workdir, request):
    """Always preserve raw solver streams, including failed or timed-out runs."""
    path.mkdir()
    try:
        child = subprocess.run(command, input=request, capture_output=True, cwd=workdir, timeout=1800)
        response, progress, code = child.stdout, child.stderr, child.returncode
        timed_out = False
    except subprocess.TimeoutExpired as error:
        response, progress, code = error.stdout or b"", error.stderr or b"", -1
        timed_out = True
    observed = dict(code=code, timeout=timed_out,
                    response=mesh_recover._store(path, response, "paths.txt.gz"),
                    diagnostic=mesh_recover._store(path, progress, "progress.txt.gz"))
    io.freeze(path / "solve.json", observed, False)


def _metrics(path, request, expected):
    row = io.read(path / "solve.json")
    response = probe._archived(path, row, "response", "paths.txt.gz")
    probe._archived(path, row, "diagnostic", "progress.txt.gz")
    require(not row["timeout"] or row["code"] == -1, "bad solver timeout record")
    try:
        result = probe._score(request, response, row["code"])
    except (ValueError, RuntimeError, AssertionError) as exc:
        result = dict(status="REJECT", reason=io.public(exc))
    require(result.get("rounds", 0) <= expected, "solver exceeded the frozen turn budget")
    return dict(**result, native=digest(path / "solve.json"))


def run(source, screen, folder, *, measure=False):
    source, screen, folder = map(Path, (source, screen, folder))
    for root in (source, screen):
        require(not folder.resolve().is_relative_to(root.resolve())
                and not root.resolve().is_relative_to(folder.resolve()), "overlapping results")
    config = io.read(screen / "settings.json")
    staged = prepare(source, screen, config=Config(**config["config"]), replay=True)
    requests = {}
    for name in ("original", "candidate"):
        path = screen / (name + ".mesh")
        require(digest(path) == staged["observations"][name]["request"], "unbound solver input")
        data = path.read_bytes()
        require(not probe._split(data)[1], "non-cold cluster problem")
        requests[name] = data
    if measure:
        folder.mkdir(parents=True, exist_ok=False)
    identity = dict(screen=digest(screen / "result.json"),
                    sources={k: v["request"] for k, v in staged["observations"].items()},
                    seed=config["seed"], rounds=config["rounds"], grid=config["grid"])
    io.freeze(folder / "settings.json", identity, not measure)
    if measure:
        with TemporaryDirectory(prefix="cluster-frozen-") as root:
            command = refine.build_native(Path(root))
            for name, data in requests.items():
                _solve(folder / name, command, root, data)
    observations = {}
    for name, data in requests.items():
        result = _metrics(folder / name, data, config["rounds"])
        observations[name] = result
        print(name, result, flush=True)
    a, b = observations.values()
    both = all(row["status"] == "ROUTED" for row in (a, b))
    better = (both and b["horizontal"] + b["torches"] < a["horizontal"] + a["torches"]
              and b["mesh_rt"] <= a["mesh_rt"])
    comparison = dict(format="minechip/paired-cluster-routes-1", production=False,
                      status="SCREENED" if better else "REJECT", both_routed=both,
                      settings=digest(folder / "settings.json"), observations=observations)
    return io.freeze(folder / "result.json", comparison, not measure)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("source", "screen", "folder"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--measure", action="store_true")
    print(run(**vars(parser.parse_args(argv)))["status"])


if __name__ == "__main__":
    main()
