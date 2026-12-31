"""Test whether a residual dispute is mandatory even after deleting all other wires.

This is a one-sided certificate. An exhausted directed flood cannot bypass
the voxel on that arc in any stricter placement with the same terminals. A
found path is only a witness in a relaxed graph, not a physically usable run.
In particular it is allowed to approach a previous diode from another side.
"""

from __future__ import annotations

import argparse
from heapq import heappop, heappush
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import lab_io as io, mesh_local_probe as probe
from .mesh_rescue import Geometry


def bypass(board, arc, avoid, budget=20000):
    """Ignore all other wires, preserving all fixed gates and occupied beds."""
    b = board
    start, stop = b.ends[arc]
    if avoid in (start, stop):
        return dict(status="MANDATORY", expanded=0)
    tx, last, tz = b.point(stop)
    seen = {start: -1}
    queue = [(0, start)]
    expanded = 0
    while queue:
        if expanded == budget:
            return dict(status="DEFER", expanded=expanded)
        _, p = heappop(queue)
        expanded += 1
        if p == stop:
            path = []
            while p >= 0:
                path.append(p)
                p = seen[p]
            return dict(status="RELAXED_BYPASS", expanded=expanded, path=list(reversed(path)))
        x, h, z = b.point(p)
        for dx, dz in ((0, 0), (2, 0), (-2, 0), (0, 2), (0, -2),
                       (3, 0), (-3, 0), (0, 3), (0, -3)):
            width = abs(dx) + abs(dz)
            u, t, v = x + dx, h + int(not width), z + dz
            if not (0 <= u < b.nx and 0 <= v < b.nz and t <= last):
                continue
            q = (t * b.nz + v) * b.nx + u
            if q == avoid or q in seen or (q != stop and q in b.hard):
                continue
            if width:
                stride = (q - p) // width
                if any(m == avoid or m in b.bed or m in b.hard
                       for m in range(p + stride, q, stride)):
                    continue
            elif p in b.up:
                continue
            seen[q] = p
            heappush(queue, (abs(tx - u) + abs(tz - v) + 2 * (last - t), q))
    return dict(status="MANDATORY", expanded=expanded)


def inspect(board, budget=20000):
    rows = []
    for p, nets in sorted(board.disputes.items()):
        witnesses = []
        mandatory = 0
        for owner in sorted(nets):
            arcs = [dict(arc=i, **bypass(board, i, p, budget)) for i in board.users(p, owner)]
            forced = any(row["status"] == "MANDATORY" for row in arcs)
            witnesses.append(dict(owner=owner, forced=forced, arcs=arcs))
            mandatory += int(forced)
        rows.append(dict(cell=p, point=board.point(p), owners=witnesses,
                         minimum_excess=max(0, mandatory - 1)))
    return dict(remaining=len(rows), fixed_minimum=sum(r["minimum_excess"] for r in rows),
                limited=sum(a["status"] == "DEFER" for q in rows for o in q["owners"] for a in o["arcs"]),
                results=rows)


def run(source, rescue, folder, *, replay=False):
    source, rescue, folder = map(Path, (source, rescue, folder))
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    report = {}
    parent = io.read(rescue / "result.json")
    for key, row in parent["observations"].items():
        require(key in ("original", "candidate"), "foreign physical graph")
        request = source / (key + ".mesh")
        require(row["request"] == digest(request), "changed MESH request")
        b = Geometry(request.read_bytes(), probe._archived(rescue / key, row, "response", "paths.txt.gz"))
        result = inspect(b)
        del b
        report[key] = result
        print(key, {k: v for k, v in result.items() if k != "results"}, flush=True)
    return io.freeze(folder / "result.json",
                     dict(parent=digest(rescue / "result.json"), observations=report), replay)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for field in ("source", "rescue", "folder"):
        parser.add_argument(field, type=Path)
    parser.add_argument("--replay", action="store_true")
    run(**vars(parser.parse_args()))
