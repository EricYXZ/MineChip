"""Offline accounting for negative routing trials, without a native search.

A rejected tree can still provide a useful counterexample. Reconstruct every
claimed site at full block pitch, including both diodes of a three-block jog.
No success flag here is a timing, equivalence or game qualification.
"""

from __future__ import annotations

from collections import Counter
from hashlib import sha256
import gzip
from pathlib import Path

from minechip.paths import PROCESS
from rededa.frontend.source_set import resolve
from tools.weave3_micro.meter import digest, require
from . import lab_io as io


def dispute(request, response):
    """Recover each conflicting conductor in a still-unpolished native tree."""
    lines = iter(request.splitlines())
    tag, *values = next(lines).split()
    nx, nz, depth, nodes, count, _, budget, _ = map(int, values)
    require(tag == b"MESH" and min(nx, nz, depth, nodes, count, budget) > 0
            and nx*nz*(2*depth+1) <= 8_000_000, "invalid mesh request")
    area = nx * nz
    anchors = [tuple(map(int, next(lines).split())) for _ in range(nodes)]
    pairs = [tuple(map(int, next(lines).split())) for _ in range(count)]
    fan, load = Counter(a for a, _ in pairs), Counter(b for _, b in pairs)
    rows = iter(response.splitlines())
    number, rounds, edges = map(int, next(rows).split())
    require(0 < number and 1 <= rounds <= budget and edges == count, "not a rejected mesh")
    owners = {}
    collisions = {}
    for (a, b), row in zip(pairs, rows, strict=True):
        require(0 <= a < b < nodes, "invalid node indices")
        lo, x, z, _, _ = anchors[a]
        hi, _, _, u, v = anchors[b]
        path = list(map(int, row.split()))
        require(len(path) >= 2 and path[0] == (2*lo*nz+z)*nx+x
                and path[-1] == ((2*hi-1)*nz+v)*nx+u, "disconnected rejected arc")
        cut = (2*lo+1 if fan[a] == 1 and load[b] > 1 else 2*hi-1) * area
        for i, q in enumerate(path):
            require(0 <= q < area*(2*depth+1), "claim outside mesh")
            net = a+1 if q < cut else -b-1
            if i and q != path[i-1] + area:
                prev = path[i-1]
                span = abs(q - prev)
                require(q // area == prev // area and
                        ((span in (2, 3) and q//nx == prev//nx) or span in (2*nx, 3*nx)),
                        "invalid jog")
                step = (1 if q > prev else -1)*(nx if span >= nx*2 else 1)
                claims = range(prev+step, q+step, step)
            else:
                claims = (q,)
            for p in claims:
                first = owners.setdefault(p, net)
                if first != net:
                    collisions.setdefault(p, {first}).add(net)
    total = sum(len(v)-1 for v in collisions.values())
    require(total == number, "incorrect native congestion census")
    disputes = [([q % nx, q // area, q // nx % nz], sorted(trees))
                for q, trees in collisions.items()]
    return [[p, ids] for p, ids in sorted(disputes)]


def solve(folder, index):
    record = io.read(folder / "solve.json")
    require(record["sequence"] == index, "missing native iteration")
    submitted = io.read(folder / "request.json")
    require(submitted == {k: record[k] for k in ("sequence", "rounds", "grid", "depth", "request")},
            "pre-submission differs from result")
    contents = {}
    for name, role in (("input", "request"), ("paths", "response"), ("progress", "diagnostic")):
        raw = gzip.decompress((folder / f"{name}.txt.gz").read_bytes())
        require(sha256(raw).hexdigest() == record[role], "changed physical screen")
        contents[role] = raw
    tag, *words = contents["request"].split(b"\n", 1)[0].split()
    x, z, d, _, m, _, rounds, _ = map(int, words)
    require(tag == b"MESH" and [x, z] == [2*a-1 for a in record["grid"]]
            and d == record["depth"] and rounds == record["rounds"], "changed solver budget")
    if record["code"]:
        require("collisions" not in record and not (folder / "repair.json").exists(),
                "failed search cannot be repaired as if it were routed")
        return
    number, used, count = map(int, contents["response"].split(b"\n", 1)[0].split())
    require((number, used, count) == (record["collisions"], record["turns"], record["arcs"])
            and count == m and 1 <= used <= rounds and number >= 0, "changed native result")
    if number:
        cells = dispute(contents["request"], contents["response"])
        if (folder / "repair.json").exists():
            require(cells == io.read(folder / "repair.json")["disputed"],
                    "changed disputed junctions")
    else:
        from .mesh_local_probe import _score

        require(not (folder / "repair.json").exists(), "unnecessary repair")
        require(_score(contents["request"], contents["response"], 0)["status"] == "ROUTED",
                "positive search failed independent resource and terminal validation")


def check(folder, entry):
    folder = Path(folder)
    saved = io.read(folder / "screen.json")
    source, _ = resolve([Path(entry)])
    settings = io.read(folder / "settings.json")
    require(saved["format"] == "minechip/hybrid-screen-1"
            and {k: saved[k] for k in settings} == settings
            and set(settings) == {"format", "settings", "inputs", "pdk"}
            and [digest(p) for p in source] == saved["inputs"] and digest(PROCESS) == saved["pdk"]
            and saved["candidates"] == digest(folder / "candidates.json"),
            "detached physical study")
    attempts = io.read(folder / "candidates.json")
    if "diagnostic_model" in saved:
        require(saved["diagnostic_model"] == {key: digest(folder / "model" / key)
                                              for key in ("layout.json", "report.json")},
                "altered routing-only snapshot")
    native = sorted((folder / "mesh").glob("solve-*"))
    for i, work in enumerate(native, 1):
        require(work.name == f"solve-{i:03d}", "missing mesh trial")
        solve(work, i)
    require(saved["status"] in ("SCREENED", "REJECT", "ERROR"), "unavailable screen")
    if saved["status"] == "SCREENED":
        require(attempts and min(saved["cost"][k] for k in ("blocks", "period_gt", "volume")) > 0
                and any(all(row.get(k) == v for k, v in saved["cost"].items()) for row in attempts)
                and saved["mask"]["images"] == 3, "unbound physical result")
    else:
        require(bool(saved["reason"]), "missing reason for rejected placement")
    return saved
