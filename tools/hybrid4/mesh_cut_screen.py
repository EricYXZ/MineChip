"""Freeze the independently checked, anonymous pre-routing cut study.

The replay entry point takes only the experiment folder. It never invokes
the RTL compiler, native router or Java. The physical positions and capture
pattern materialize in the frozen baseline request, without source names.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from . import lab_io as io, mesh_cut as mc, mesh_cut_cost as cost, mesh_cut_proof, mesh_local_probe
from .mesh_cut_request import Archive


def _hash(data):
    return sha256(data).hexdigest()


def _save(path, data, replay):
    if replay:
        mc.require(path.read_bytes() == data, "frozen material changed")
    else:
        with path.open("xb") as handle:
            handle.write(data)
    return _hash(data)


def _coded(data, order, tree):
    """Decode the new physical request via the independent gate reader."""
    sites, _, _ = mesh_local_probe._parse(data)
    pack = sites.pack
    mc.require(len(order) == len(set(order)) == len(pack.keys), "aliased physical gate")
    gates = {}
    for key in pack.keys:
        d, i = key
        n = order[i]
        gate = pack.plan.rows[d][i]
        mc.require((gate is None) == (n in tree.free) and d == tree.rank[n],
                   "changed launch or release layer")
        if gate is not None:
            gates[n] = mc.Gate(tuple(order[v] for v in gate.args), gate.inv)
        if n in tree.ports or n in tree.free:
            mc.require(key in pack.fixed, "floating boundary")
    mc.require(gates == tree.gates, "physical serialization changed a Boolean function")
    return replace(tree, gates=gates).check()


def _compare(original, trial):
    logical = cost._deadlines(original, "all")[0]
    actual = cost._deadlines(original, "all", elevated=True)[0]
    mapped = cost._deadlines(trial, "all")[0]
    elevated = cost._deadlines(trial, "all", elevated=True)[0]
    return dict(
        logical_later=sum(mapped[n] > logical[n] for n in original.ports),
        logical_earlier=sum(mapped[n] < logical[n] for n in original.ports),
        elevated_later=sum(elevated[n] > actual[n] for n in original.ports),
        elevated_earlier=sum(elevated[n] < actual[n] for n in original.ports),
    )


def _run(archive, folder, *, width, cap, replay, timeout_ms):
    original = archive.net
    base = mc.bound(original)
    raw, operations = mc.rewrite(original, width=width, cap=cap)
    selected, ledger = cost.select(original, raw, protect=True)
    io.freeze(folder / "truth-cuts.json", operations, replay)
    io.freeze(folder / "ledger.json", ledger, replay)
    rows = {}
    final = None
    for mode in ("unchanged", "direct", "shared", "all", "ports", "even", "none", "dual"):
        if mode == "unchanged":
            candidate = original
        elif mode == "direct":
            candidate = raw
        elif mode == "shared":
            candidate = selected
        else:
            candidate, moves = cost.kernels(archive, selected, deadline=mode)
            io.freeze(folder / f"products-{mode}.json", moves, replay)
        metrics = mc.bound(candidate)
        times = _compare(original, candidate)
        warnings = [
            key for key in (
                "gates", "arcs", "peak_rank", "depth", "projected_tree_rises",
                "projected_tree_xz", "optimistic_feedback_y",
            ) if metrics[key] > base[key]
        ]
        warnings.extend(k for k in ("logical_later", "elevated_later") if times[k])
        rows[mode] = dict(metrics=metrics, timing=times, regressions=warnings)
        if mode == "dual":
            final = candidate
        if not replay:
            print(mode, metrics["arcs"], metrics["gates"], metrics["projected_tree_rises"],
                  metrics["projected_tree_xz"], metrics["optimistic_feedback_y"], warnings, flush=True)
    io.freeze(folder / "candidates.json", rows, replay)
    request, order = archive.encode(final)
    actual = _coded(request, order, final)
    physical = _save(folder / "candidate.mesh", request, replay)
    io.freeze(folder / "correspondence.json", order, replay)
    proof = mesh_cut_proof.prove(original, actual, folder / "formal", replay=replay,
                                 timeout_ms=timeout_ms)
    ledger_sha = {name.name: _hash(name.read_bytes()) for name in sorted(folder.rglob("*"))
                  if name.is_file() and name.name != "receipt.json"}
    report = dict(
        format="minechip/anonymous-cut-1", status="CUT_PROVED", selected="dual",
        static_screen="REJECT" if rows["dual"]["regressions"] else "CANDIDATE",
        native_route="NOT_RUN", java="NOT_RUN", physical_request=physical, proof=proof,
        baseline=base, candidate=rows["dual"], hashes=ledger_sha,
    )
    return io.freeze(folder / "receipt.json", report, replay)


def screen(source, checkpoint, dest, *, width=7, cap=32, timeout_ms=150_000):
    source, checkpoint, dest = Path(source), Path(checkpoint), Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    base = Archive.read(source).placed(source, checkpoint=checkpoint)
    request, order = base.encode(base.net)
    mc.require(order == list(range(1, len(order) + 1)), "noncanonical source order")
    frozen = _save(dest / "original.mesh", request, False)
    io.freeze(dest / "settings.json", dict(
        width=width, cap=cap, input=frozen, capture=base.net.capture,
        source=_hash((source / "solve.json").read_bytes()), checkpoint=_hash(checkpoint.read_bytes()),
    ), False)
    return _run(base, dest, width=width, cap=cap, replay=False, timeout_ms=timeout_ms)


def replay(folder, *, timeout_ms=150_000):
    folder = Path(folder)
    params = io.read(folder / "settings.json")
    request = (folder / "original.mesh").read_bytes()
    mc.require(_hash(request) == params["input"], "different archived placement")
    base = Archive.decode(request)
    base = replace(base, net=replace(base.net, capture=tuple(map(tuple, params["capture"]))).check())
    return _run(base, folder, width=params["width"], cap=params["cap"],
                replay=True, timeout_ms=timeout_ms)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--source", nargs=2, type=Path, metavar=("SOLVE", "CHECKPOINT"))
    parser.add_argument("--width", type=int, default=7)
    parser.add_argument("--cap", type=int, default=32)
    args = parser.parse_args(argv)
    if args.source:
        report = screen(*args.source, args.folder, width=args.width, cap=args.cap)
    else:
        report = replay(args.folder)
    print(json.dumps({k: v for k, v in report.items() if k != "hashes"}, indent=2))


if __name__ == "__main__":
    main()
