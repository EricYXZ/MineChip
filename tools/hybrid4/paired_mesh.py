"""Route both frozen anonymous gate graphs from scratch using matched native budgets."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from rededa.synth import refine
from tools.weave3_micro.meter import digest, require

from . import lab_io as io, mesh_local_probe as probe, mesh_recover


def run(folder, source, *, replay=False):
    folder, source = Path(folder), Path(source)
    receipt = io.read(source / "receipt.json")
    settings = io.read(source / "settings.json")
    require(receipt["status"] == "CUT_PROVED" and receipt["static_screen"] == "CANDIDATE"
            and receipt["proof"]["status"] == "PROVED"
            and receipt["proof"]["negative"]["status"] == "COUNTEREXAMPLE",
            "unverified physical cut")
    files = {"original": settings["input"], "candidate": receipt["physical_request"]}
    contract = {}
    for key, sha in files.items():
        path = source / (key + ".mesh")
        raw = path.read_bytes()
        body, warm = probe._split(raw)
        require(not warm and digest(path) == sha and raw == body, "seeded or changed routing problem")
        header = list(map(int, raw.splitlines()[0].split()[1:]))
        require(len(header) == 8, "wrong native header")
        contract[key] = dict(request=sha, grid=header[:3], gates=header[3], arcs=header[4],
                             obstacles=header[5], rounds=header[6], seed=header[7])
    a, b = contract.values()
    require(all(a[k] == b[k] for k in ("grid", "obstacles", "rounds", "seed")),
            "different native budgets")
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    io.freeze(folder / "selection.json", contract, replay)
    compared = {}
    for key in files:
        out = folder / key
        data = (source / (key + ".mesh")).read_bytes()
        if not replay:
            out.mkdir()
            with TemporaryDirectory(prefix="w4-mesh-") as temp:
                command = refine.build_native(Path(temp))
                child = subprocess.run(command, input=data, capture_output=True, cwd=temp, timeout=1800)
            saved = dict(request=files[key], code=child.returncode,
                         response=mesh_recover._store(out, child.stdout, "paths.txt.gz"),
                         diagnostic=mesh_recover._store(out, child.stderr, "progress.txt.gz"))
            io.freeze(out / "solve.json", saved, False)
        row = io.read(out / "solve.json")
        require(row["request"] == files[key], "changed gate variant")
        probe._archived(out, row, "diagnostic", "progress.txt.gz")
        response = probe._archived(out, row, "response", "paths.txt.gz")
        metrics = probe._score(data, response, row["code"])
        print(key, metrics, flush=True)
        compared[key] = dict(**metrics, bound=digest(out / "solve.json"))
    first, second = compared.values()
    ok = all(m["status"] == "ROUTED" for m in compared.values())
    if ok:
        ok = (second["horizontal"] + second["torches"] < first["horizontal"] + first["torches"]
              and second["mesh_rt"] <= first["mesh_rt"])
    result = dict(format="minechip/paired-physical-mesh-1", status="SCREENED" if ok else "REJECT",
                  observations=compared, selected=digest(folder / "selection.json"),
                  proof=digest(source / "receipt.json"), production=False)
    return io.freeze(folder / "result.json", result, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    print(run(**vars(p.parse_args(argv)))["status"])


if __name__ == "__main__":
    main()
