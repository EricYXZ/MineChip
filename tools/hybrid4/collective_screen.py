"""Measure simultaneous displacement on two frozen, anonymous 3-D gate cuts.

By default, produce only checked solver inputs. --solve also runs two cold
native solves after both placements are frozen. --replay recomputes every
integer movement and checks archived raw solutions without launching a solver.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from rededa.synth import refine
from tools.weave3_micro.meter import digest, require
from . import lab_io as io, mesh_cut_screen, mesh_local_probe
from .collective_place import Config, GroupPlacement
from .collective_levels import LayerSearch
from .mesh_cut_request import Archive


def _check(archive, placement, raw, order):
    before, after = archive.net, Archive.decode(raw)
    require(not mesh_local_probe._split(raw)[1], "nonempty initial routing")
    require(after.encode(after.net)[0] == raw and len(order) == len(set(order)) == len(before.rank)
            and set(order) == set(before.rank), "invalid gate bijection")
    require((after.grid, after.depth, after.rounds, after.seed, after.shelves, after.obstacles)
            == (archive.grid, archive.depth, archive.rounds, archive.seed, archive.shelves,
                archive.obstacles), "changed frame, budget or exclusions")
    require(after.prices == tuple(archive.prices[n-1] for n in order if archive.prices),
            "different switching weights")
    idx = {value: i for i, value in enumerate(order, 1)}
    for n, rank in before.rank.items():
        k = idx[n]
        require(after.net.rank[k] == placement.rank[n] and not (placement.rank[n] - rank) % 2
                and after.net.positions[k] == placement.positions[n],
                "changed electrode location or height")
        require((n in before.free, n in before.ports) == (k in after.net.free, k in after.net.ports),
                "changed public port assignment")
        if n in before.free or n in before.ports:
            require(before.positions[n] == after.net.positions[k] and rank == after.net.rank[k],
                    "moved external electrode")
        if n in before.gates:
            a, b = before.gates[n], after.net.gates[k]
            require(a.inv == b.inv and a.args == tuple(order[v-1] for v in b.args),
                    "changed polarity or Boolean dependency")
    require(mesh_cut_screen._coded(raw, order, placement).gates == before.gates,
            "physical parser disagrees with the logical cut")


def _place(folder, name, archive, config, replay):
    net, layers = archive.net, None
    if config.layers:
        net, layers = LayerSearch(archive, archive.original, config).schedule(config.layers)
    placement = GroupPlacement(replace(archive, net=net), archive.original, config)
    new, report = placement.run()
    candidate = replace(net, positions=new).check()
    raw, order = archive.encode(candidate)
    _check(archive, candidate, raw, order)
    journal = folder / f"{name}-journal.json"
    shifts = layers.pop("journal") if layers else []
    io.freeze(journal, dict(order=order, passes=report.pop("steps"), levels=shifts), replay)
    file = folder / (name + ".mesh")
    if replay:
        require(file.read_bytes() == raw, "different proposal on replay")
    else:
        with file.open("xb") as stream:
            stream.write(raw)
    return dict(**report, vertical=layers, request=digest(file), journal=digest(journal))


def _solve_pair(folder, pairs, replay):
    from .mesh_cluster_route import _metrics, _solve
    if not replay:
        with TemporaryDirectory(prefix="mesh-cohort-") as temp:
            native = refine.build_native(Path(temp))
            for name in pairs:
                _solve(folder / name, native, temp, (folder / (name + ".mesh")).read_bytes())
    actual = {}
    for name, archive in pairs.items():
        data = (folder / (name + ".mesh")).read_bytes()
        actual[name] = _metrics(folder / name, data, archive.rounds)
        print("NATIVE", name, actual[name], flush=True)
    complete = all(v["status"] == "ROUTED" for v in actual.values())
    return dict(both_routed=complete, metrics=actual)


def run(source, folder, *, config=Config(), replay=False, solve=False):
    from .mesh_cluster_screen import read_pair

    source, folder = map(Path, (source, folder))
    require(not folder.resolve().is_relative_to(source.resolve())
            and not source.resolve().is_relative_to(folder.resolve()), "overlapping cut outputs")
    pairs = read_pair(source)
    if replay:
        settings = io.read(folder / "settings.json")
        config, solve = Config(**settings["config"]), settings["solve"]
    else:
        folder.mkdir(parents=True, exist_ok=False)
    params = dict(config=asdict(config), solve=solve, parent=digest(source / "receipt.json"),
                  problems={k: digest(source / (k + ".mesh")) for k in pairs})
    io.freeze(folder / "settings.json", params, replay)
    observations = {}
    for name, archive in pairs.items():
        report = _place(folder, name, archive, config, replay)
        observations[name] = report
        print("PLACEMENT", name, report, flush=True)
    outcome = "ANALYSIS"
    route = None
    if solve:
        route = _solve_pair(folder, pairs, replay)
        outcome = "SCREENED" if route["both_routed"] else "REJECT"
    return io.freeze(folder / "result.json", dict(
        format="minechip/collective-displacement-1", status=outcome, scored=False,
        settings=digest(folder / "settings.json"), placement=observations, routing=route,
    ), replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--rounds", type=int, default=Config.rounds)
    parser.add_argument("--spring", type=int, default=Config.spring)
    parser.add_argument("--radius", type=int, default=Config.radius)
    parser.add_argument("--refinements", type=int, default=Config.refinements)
    parser.add_argument("--layers", type=int, default=Config.layers)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--solve", action="store_true")
    mode.add_argument("--replay", action="store_true")
    args = vars(parser.parse_args(argv))
    config = Config(**{k: args.pop(k) for k in asdict(Config())})
    print(run(config=config, **args)["status"])


if __name__ == "__main__":
    main()
