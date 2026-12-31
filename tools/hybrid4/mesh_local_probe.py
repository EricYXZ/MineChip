"""Replay a cold archived MESH request with a different legal slot permutation.

No RTL identifiers, design tags or precomputed physical placements are needed.
An exact encoder round trip is required before the local optimizer may run.
Only the anchor rows may change. A routed result is still a screen, never
a substitute for full physical emission, independent LVS or clock closure.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager
import gzip
from hashlib import sha256
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from rededa.pnr import mesh_detail, mesh_route
from rededa.synth.packing import Span
from tools.weave3_micro.meter import require

from . import lab_io as io, mesh_local, mesh_recover


def _archived(folder, record, key, name):
    body = gzip.decompress((folder / name).read_bytes())
    require(sha256(body).hexdigest() == record[key], "corrupt native " + name)
    return body


def _split(body):
    head, marker, paths = body.partition(b"\nREWIRE\n")
    if not marker:
        return head, b""
    require(len(paths.splitlines()) == int(head.splitlines()[0].split()[5]),
            "incomplete native continuation")
    return head + b"\n", b"REWIRE\n" + paths


def _parse(body):
    lines = body.decode("ascii").splitlines()
    marker, *header = lines[0].split()
    require(marker == "MESH" and len(header) == 8, "expected native MESH request")
    nx, nz, depth, n, m, blocked, rounds, seed = map(int, header)
    require(nx % 2 == nz % 2 == 1 and 0 < n <= 500_000 and depth > 0, "bad mesh size")
    anchors = [tuple(map(int, row.split())) for row in lines[1:n + 1]]
    keys = [(r[0], i) for i, r in enumerate(anchors)]
    arcs = [tuple(map(int, row.split())) for row in lines[n + 1:n + m + 1]]
    first = n + m + 1
    masks = {tuple(map(int, row.split())) for row in lines[first:first + blocked]}
    require(len(masks) == blocked, "duplicate obstacle")
    continuation = {}
    for row in lines[first + blocked:]:
        tag, *values = row.split()
        require(tag in ("SHELVES", "MOBILE", "SWITCHING") and tag not in continuation,
                "foreign native continuation")
        continuation[tag] = tuple(map(int, values))
    mobile = continuation.get("MOBILE", (0,))
    require(mobile[0] == len(set(mobile[1:])), "incorrect mobile count")
    movable = set(mobile[1:])
    layers = continuation["SHELVES"]
    require(len(layers) == 2 * depth and all(v >= 0 and v % 4 == 0 for v in layers),
            "invalid shelf spacing")
    levels = [0]
    for gap in layers:
        levels.append(levels[-1] + 2 + gap)
    obstacles = {(x, levels[h] - int(kind == 2), z) for x, h, z, kind in masks if kind != 1}
    costs = continuation.get("SWITCHING", (0,))
    require(costs[0] == len(costs) - 1 and costs[0] in (0, n), "incorrect charge count")
    sources = {k: [] for k in keys}
    sinks = defaultdict(list)
    for a, b in arcs:
        require(0 <= a < b < n and keys[a][0] < keys[b][0], "non-advancing arc")
        sources[keys[b]].append(keys[a])
        sinks[keys[a]].append(keys[b])
    sources = {k: tuple(parents) for k, parents in sources.items()}
    rows = [dict() for _ in range(depth + 1)]
    elevated = {}
    plan = SimpleNamespace(
        depth=depth, rows=rows, input_layers=elevated,
        c=SimpleNamespace(inputs={}, state={}),
    )
    pack = SimpleNamespace(
        plan=plan, keys=keys, table={k: i for i, k in enumerate(keys)},
        grid=((nx + 1) // 2, (nz + 1) // 2), seed=seed, sources=sources, sinks=sinks,
        coord={}, spans={}, turn={}, fixed={}, left={}, history=[], mesh_pitch=1,
        switching_prices=costs[1:],
    )
    sites = SimpleNamespace(pack=pack, out={}, pin={})
    for i, (d, x, z, u, v) in enumerate(anchors):
        key = keys[i]
        if d and (u, v) == (-1, -1):
            u, v = x, z
            elevated[i] = d
            plan.c.inputs[i] = i
        require(all(j % 2 == 0 for j in (x, z, u, v)), "anchor off the gate grid")
        sites.out[key], sites.pin[key] = (x // 2, z // 2), (u // 2, v // 2)
        lane, launch = (x // 2, z // 2) if d % 2 else (z // 2, x // 2)
        collect = v // 2 if d % 2 else u // 2
        pack.coord[key] = lane
        pack.spans[key] = Span(min(launch, collect), max(launch, collect), collect, launch)
        if collect != launch:
            pack.turn[key] = launch - collect
        if i not in movable:
            pack.fixed[key], pack.left[key] = lane, launch
        args = tuple(q[1] for q in sources[key])
        require(bool(args) == (d > 0 and i not in elevated), "undriven interior gate")
        rows[d][i] = SimpleNamespace(args=args, inv=collect != launch) if args else None
    require(mesh_route.predecessors(plan) == sources, "capture order mismatch")
    return sites, (levels, obstacles, masks), rounds


@contextmanager
def _obstacles(pack, captured):
    def read(target):
        require(target is pack, "wrong contact universe")
        return captured

    with patch.object(mesh_route, "_obstacles", read):
        yield


def _counts(pack, levels):
    """Use the actual physical emission rules to count shared diode and torch sites."""
    seen = set()
    rises = set()
    report = Counter()
    arrival = {}
    for key in pack.keys:
        worst = 0
        for q in pack.sources[key]:
            path = pack.mesh[q, key]
            extra = 0
            for p, end in zip(path, path[1:]):
                x, h, z = p
                u, t, v = end
                if h < t:
                    count = (levels[t] - levels[h]) // 2
                    extra += count - 1
                    if p not in rises:
                        rises.add(p)
                        report["rises"] += 1
                        report["torches"] += count
                    continue
                step = abs(x - u) + abs(z - v)
                report["horizontal_unshared"] += step - 1
                for d in range(1, step):
                    mid = x + d * (u - x) // step, h, z + d * (v - z) // step
                    if mid not in seen:
                        seen.add(mid)
                        report["x" if x != u else "z"] += 1
            worst = max(worst, arrival[q] + mesh_route.arc_rt(pack, q, key) + extra)
        arrival[key] = worst
    require(len(seen) == mesh_route.steps(pack), "physical horizontal cost mismatch")
    report.update(horizontal=len(seen), mesh_rt=max(arrival.values(), default=0))
    return dict(report)


def _score(request, response, code):
    if code:
        return dict(status="REJECT", code=code)
    head, _ = _split(request)
    sites, captured, rounds = _parse(head)
    pack = sites.pack
    with _obstacles(pack, captured):
        require(mesh_route.encode(pack, rounds) == head, "noncanonical encoded request")
        mesh_route.decode(pack, response)
        last = pack.history[-1]
        if pack.collisions:
            conflict = mesh_recover.resources(pack)
            return dict(status="REJECT", collisions=pack.collisions, disputed=len(conflict),
                        rounds=last["rounds"])
        mesh_route.validate(pack)
        return dict(status="ROUTED", rounds=last["rounds"], moved=last.get("relocated", 0),
                    **_counts(pack, captured[0]))


def proposal(source, *, rounds=2, width=8, chain=4, mode="strip"):
    require(1 <= rounds <= 8 and 2 <= width <= 24 and 1 <= chain <= 8,
            "invalid geometry search budget")
    head, continuation = _split(source)
    sites, captured, iters = _parse(head)
    pack = sites.pack
    with _obstacles(pack, captured):
        require(mesh_route.encode(pack, iters) == head, "failed exact native request round trip")
        original = {key: (sites.out[key], sites.pin[key]) for key in pack.keys}
        if mode == "direct":
            sites = mesh_detail.Sites(pack)
            result = mesh_local._direct(sites, mesh_local.Forest(pack), rounds=rounds)
            checked = mesh_detail.Sites(pack)
            require(checked.out == sites.out and checked.pin == sites.pin,
                    "direct site reconstruction mismatch")
        else:
            require(mode == "strip", "unknown contact move")
            result = mesh_local._extended(sites, mesh_local.Forest(pack), rounds=rounds,
                                          width=width, chain=chain)
            require(
                Counter((k[0], sites.out[k], sites.pin[k]) for k in pack.keys)
                == Counter((k[0], *original[k]) for k in pack.keys),
                "contact exchange changed a reserved footprint",
            )
        require(all((sites.out[k], sites.pin[k]) == original[k] for k in pack.fixed),
                "moved a fixed contact")
        encoded = mesh_route.encode(pack, iters) + continuation
        n = len(pack.keys) + 1
        require(encoded.splitlines()[n:] == source.splitlines()[n:],
                "changed netlist, timing, obstacles or negotiation budget")
    return encoded, result


def selfcheck():
    """Two crossed private paths become four independent, one-level rises."""
    request = (
        b"MESH 25 17 2 6 4 0 32 17\n"
        b"0 2 2 2 2\n0 18 2 18 2\n1 18 2 18 2\n1 2 2 2 2\n"
        b"2 2 2 2 2\n2 18 2 18 2\n0 2\n1 3\n2 4\n3 5\n"
        b"SHELVES 0 0 0 0\nMOBILE 2 2 3\n"
    )
    changed, record = proposal(request)
    require(record["moved"] == 2 and not record["after"][0], "failed private exchange")
    area = 25 * 17
    paths = [f"{h * area + 50 + x} {(h + 1) * area + 50 + x}\n"
             for h in (0, 2) for x in (2, 18)]
    witness = b"0 1 4\n" + "".join(paths).encode("ascii")
    report = _score(changed, witness, 0)
    require(report["horizontal"] == 0 and report["torches"] == 4, "wrong material count")
    continuation = b"REWIRE\n" + witness.partition(b"\n")[2]
    require(proposal(request + continuation)[0] == changed + continuation,
            "changed continuation during exchange")
    offset = request.replace(b"1 18 2 18 2\n1 2 2 2 2", b"1 6 2 6 2\n1 14 2 14 2")
    aligned, record = proposal(offset, mode="direct")
    require(aligned == changed and record["moved"] == 2, "failed private column alignment")
    immobile = request.replace(b"MOBILE 2 2 3\n", b"")
    require(proposal(immobile)[0] == immobile, "changed a fixed launch")
    return report


def run(folder, dest, *, rounds=2, width=8, chain=4, mode="strip", solve=False, replay=False):
    """Keep failed physical routes and unmodified native responses for offline replay."""
    folder, dest = Path(folder), Path(dest)
    if not replay:
        dest.mkdir(parents=True, exist_ok=False)
    try:
        return _run(folder, dest, rounds, width, chain, mode, solve, replay)
    except BaseException as exc:
        if not replay:
            io.freeze(dest / "failure.json", dict(
                format="minechip/mesh-local-failure-1", status="ERROR",
                kind=type(exc).__name__, reason=str(exc),
            ), False)
        raise


def _run(folder, dest, rounds, width, chain, mode, solve, replay):
    params = dict(rounds=rounds, width=width, chain=chain, mode=mode)
    info = io.read(folder / "solve.json")
    source = _archived(folder, info, "request", "input.txt.gz")
    answer = _archived(folder, info, "response", "paths.txt.gz")
    _archived(folder, info, "diagnostic", "progress.txt.gz")
    settings = dict(format="minechip/mesh-slot-study-1", **params, solve=solve,
                    rewire=bool(_split(source)[1]),
                    original=info["request"], response=info["response"])
    io.freeze(dest / "settings.json", settings, replay)
    board, changes = proposal(source, **params)
    io.freeze(dest / "moves.json", changes, replay)
    if replay:
        require(gzip.decompress((dest / "input.txt.gz").read_bytes()) == board,
                "different candidate request during replay")
    else:
        mesh_recover._store(dest, board, "input.txt.gz")
    result = dict(**settings, input_sha256=sha256(board).hexdigest(),
                  before=changes["before"], after=changes["after"], moved=changes["moved"])
    result["baseline"] = _score(source, answer, info["code"])
    if solve and board != source:
        if replay:
            saved = io.read(dest / "solve.json")
            response = _archived(dest, saved, "response", "paths.txt.gz")
            _archived(dest, saved, "diagnostic", "progress.txt.gz")
        else:
            home = (dest.parent / "native").resolve()
            command = mesh_route.refine.build_native(home)
            child = subprocess.run(command, input=board, cwd=home, capture_output=True, timeout=1800)
            response = child.stdout
            saved = dict(code=child.returncode, request=sha256(board).hexdigest(),
                         response=mesh_recover._store(dest, response, "paths.txt.gz"),
                         diagnostic=mesh_recover._store(dest, child.stderr, "progress.txt.gz"))
            io.freeze(dest / "solve.json", saved, False)
        require(saved["request"] == result["input_sha256"], "mismatched native candidate input")
        result["candidate"] = _score(board, response, saved["code"])
        result["response_sha256"] = saved["response"]
    else:
        result["candidate"] = dict(status="UNCHANGED" if board == source else "NOT_RUN")
    io.freeze(dest / "result.json", result, replay)
    return result


def main(argv=None):
    import json

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--width", type=int, default=8)
    parser.add_argument("--chain", type=int, default=4)
    parser.add_argument("--mode", choices=("strip", "direct"), default="strip")
    parser.add_argument("--solve", action="store_true")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args(argv)
    print(json.dumps(run(**vars(args)), sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
