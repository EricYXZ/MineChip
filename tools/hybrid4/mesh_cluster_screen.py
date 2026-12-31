"""Prepare or replay two same-budget, anonymous physical placement screens.

Run with python -m tools.hybrid4.mesh_cluster_screen SCREEN_DIR CLUSTER_DIR
and append --replay to authenticate and regenerate an existing result. The
two inputs are the cold original.mesh and candidate.mesh of mesh_cut_screen.
No RTL compiler, native router, proof engine or game is launched here.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

from tools.weave3_micro.meter import digest

from . import lab_io as io, mesh_cut_screen
from .mesh_cluster import check_permutation
from .mesh_cluster_place import Config, Placement, guard_evidence, swap
from .mesh_cut import require
from .mesh_cut_request import Archive


def evidence(source, receipt):
    """Check legacy basename manifests and separately bind both nested traces."""
    files = {}
    legacy = {}
    for path in sorted(source.rglob("*")):
        if not path.is_file() or path.name == "receipt.json":
            continue
        require(path.resolve().is_relative_to(source.resolve()), "redirected source evidence")
        sha = digest(path)
        files[path.relative_to(source).as_posix()] = sha
        # The cut-1 writer keyed by basename in sorted order. Both proof
        # directories contain redproof.json and redproof.trace. Authenticate
        # the original receipt verbatim as well as the full-path map below.
        legacy[path.name] = sha
    require(receipt["hashes"] in (legacy, files), "unbound mesh source or original proof file")
    for name, status in (("positive", "PROVED"), ("wrong-polarity", "COUNTEREXAMPLE")):
        prefix = f"formal/{name}/"
        proof = io.read(source / prefix / "redproof.json")
        require(proof["status"] == status and proof["evidence_sha256"] == files[prefix + "redproof.trace"]
                and proof["checked_bits"] == receipt["proof"]["checked_bits"],
                "inconsistent original resolution evidence")
        if name == "positive":
            require(proof["miter_sha256"] == receipt["proof"]["miter"], "wrong positive cut miter")
    return files


def read_pair(source):
    """Check both sides against the same anonymous boundary and frozen proof."""
    source = Path(source)
    receipt = io.read(source / "receipt.json")
    require(receipt["status"] == "CUT_PROVED" and receipt["proof"]["status"] == "PROVED"
            and receipt["proof"]["negative"]["status"] == "COUNTEREXAMPLE"
            and receipt["static_screen"] == "CANDIDATE", "missing source proof or wrong-polarity test")
    evidence(source, receipt)
    settings = io.read(source / "settings.json")
    record = {}
    boundary = None
    for name, expected in (("original", settings["input"]),
                           ("candidate", receipt["physical_request"])):
        data = (source / (name + ".mesh")).read_bytes()
        require(sha256(data).hexdigest() == expected and b"\nREWIRE\n" not in data,
                "changed or seeded physical request")
        archive = Archive.decode(data)
        original = archive.net
        order = (tuple(range(1, len(original.rank) + 1)) if name == "original"
                 else tuple(io.read(source / "correspondence.json")))
        require(len(order) == len(original.rank) == len(set(order)), "aliased physical gate slots")
        inverse = {n: j for j, n in enumerate(order, 1)}
        capture = tuple(tuple(None if k is None else inverse[k] for k in row)
                        for row in settings["capture"])
        net = replace(original, capture=capture).check()
        pins = sorted((order[k - 1], k in net.free, k in net.ports, net.rank[k], net.positions[k])
                      for k in set(net.free) | set(net.ports))
        conditions = (pins, archive.grid, archive.depth, archive.shelves, archive.obstacles,
                      archive.rounds, archive.seed)
        if boundary is None:
            boundary = conditions
        require(conditions == boundary, "different launch, terminal, mask, layer or routing budget")
        record[name] = replace(archive, net=net)
    return record


def _geometry(archive, trial, code, order):
    """Verify a schedule again using the separate MESH parser and identity map."""
    require(sorted(order) == sorted(trial.rank), "missing physical correspondence")
    coded = mesh_cut_screen._coded(code, order, trial)
    decoded = Archive.decode(code)
    require((decoded.grid, decoded.depth, decoded.seed, decoded.rounds, decoded.shelves,
             decoded.obstacles) == (archive.grid, archive.depth, archive.seed, archive.rounds,
                                    archive.shelves, archive.obstacles),
            "changed grid, mask, shelf or solver budget")
    require(decoded.net.positions == {j: trial.positions[v] for j, v in enumerate(order, 1)}
            and decoded.net.rank == {j: trial.rank[v] for j, v in enumerate(order, 1)},
            "serialized gate geometry differs")
    require(decoded.prices == tuple(archive.prices[v - 1] for v in order if archive.prices),
            "switching prices did not follow the logical drivers")
    require({order[n - 1] for n in decoded.net.free} == set(trial.free)
            and {order[n - 1] for n in decoded.net.ports} == set(trial.ports),
            "changed fixed interface in physical archive")
    return check_permutation(archive.net, coded)


def _trial(folder, name, archive, config, replay):
    placement = Placement(archive, config)
    trial, metrics = placement.run()
    io.freeze(folder / f"{name}-journal.json", placement.journal, replay)
    accepted = [pair for pairs, status, _ in placement.journal
                if status in ("RETIME", "EXCHANGE") for pair in pairs]
    # Invert only the committed exchanges to recover the actual starting map.
    inverse = replace(trial, positions=trial.positions.copy(), rank=trial.rank.copy())
    for a, b in reversed(accepted):
        swap(inverse, a, b)
    require(inverse == archive.net, "non-reversible schedule")
    code, order = archive.encode(trial)
    recheck = _geometry(archive, trial, code, order)
    request = mesh_cut_screen._save(folder / (name + ".mesh"), code, replay)
    io.freeze(folder / f"{name}-order.json", order, replay)
    result = dict(source=sha256(archive.original).hexdigest(), request=request,
                  journal=digest(folder / f"{name}-journal.json"),
                  slots=digest(folder / f"{name}-order.json"), **metrics, verified=recheck,
                  changed_rank=sum(trial.rank[n] != archive.net.rank[n] for n in trial.gates),
                  changed_slot=sum((trial.rank[n], trial.positions[n])
                                   != (archive.net.rank[n], archive.net.positions[n])
                                   for n in trial.gates))
    if config.guard:
        result["guard"] = guard_evidence(archive.net, trial)
    return io.freeze(folder / f"{name}-screen.json", result, replay)


def run(source, folder, *, config=Config(), replay=False):
    source, folder = Path(source), Path(folder)
    require(not folder.resolve().is_relative_to(source.resolve())
            and not source.resolve().is_relative_to(folder.resolve()), "overlapping experiment")
    pair = read_pair(source)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    first = pair["original"]
    options = asdict(config)
    if not config.guard:
        # Preserve the first experiment's exact recorded configuration.
        options.pop("guard")
    common = dict(format="minechip/cluster-static-1", proof=digest(source / "receipt.json"),
                  source_hashes=evidence(source, io.read(source / "receipt.json")),
                  config=options, grid=first.grid, depth=first.depth, seed=first.seed,
                  rounds=first.rounds, obstacles=sha256(b"\n".join(first.obstacles)).hexdigest(),
                  shelves=sha256(first.shelves).hexdigest())
    io.freeze(folder / "settings.json", common, replay)
    observations = {}
    for name in ("original", "candidate"):
        row = _trial(folder, name, pair[name], config, replay)
        observations[name] = row
        print(name, row["counts"], "projected", row["before"]["blocks"], "->",
              row["after"]["blocks"], flush=True)
    report = dict(status="PLACED", production=False, native_route="NOT_RUN", java="NOT_RUN",
                  assumptions="Projected tile pressure and rectilinear tree costs only",
                  settings=digest(folder / "settings.json"), observations=observations)
    return io.freeze(folder / "result.json", report, replay)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("source", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--replay", action="store_true")
    p.add_argument("--trials", type=int, default=Config.trials)
    p.add_argument("--rank-radius", type=int, default=Config.rank_radius)
    p.add_argument("--guard", action="store_true",
                   help="protect each one-rank arc and aggregate straight-line travel")
    a = p.parse_args(argv)
    settings = Config(trials=a.trials, rank_radius=a.rank_radius, guard=a.guard)
    if a.replay:
        settings = Config(**io.read(a.folder / "settings.json")["config"])
    run(a.source, a.folder, config=settings, replay=a.replay)


if __name__ == "__main__":
    main()
