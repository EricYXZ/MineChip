"""A bounded relocation trial after an actual congested three-dimensional search.

Reconstruct all claims including the space *between* neighbouring terminals.
Only unfixed Boolean pairs may move. Every new placement goes through the
normal native negotiation, path validator and final voxel-level extraction.
"""

from __future__ import annotations

from array import array
from collections import Counter, defaultdict
from contextlib import contextmanager
import gzip
from hashlib import sha256
from pathlib import Path
import re
from subprocess import CompletedProcess
from unittest.mock import patch

from rededa.pnr import mesh_route, negotiated
from rededa.pnr.mesh_detail import Sites
from . import lab_io as io


def resources(pack):
    """Count separate trees, not each of the arcs of a shared tree."""
    nx, nz, volume = mesh_route._volume(pack)
    first = array("i", [0]) * volume
    conflicts = {}

    def hit(x, h, z, net):
        q = (h*nz+z)*nx+x
        earlier = first[q]
        if not earlier:
            first[q] = net
        elif earlier != net:
            conflicts.setdefault((x, h, z), {earlier}).add(net)

    for (a, b), path in pack.mesh.items():
        private = len(pack.sinks[a]) == 1 and len(pack.sources[b]) > 1
        cut = 2*a[0]+1 if private else 2*b[0]-1
        for j, (x,h,z) in enumerate(path):
            tree = pack.table[a]+1 if h < cut else -pack.table[b]-1
            hit(x,h,z,tree)
            if j and path[j-1][1] == h:
                u,_,v = path[j-1]
                width = abs(x-u)+abs(z-v)
                for t in range(1, width):
                    hit(u+t*(x-u)//width, h, v+t*(z-v)//width, tree)
    total = sum(len(v)-1 for v in conflicts.values())
    if total != pack.collisions:
        raise ValueError(f"independent congestion count {total} differs from solver {pack.collisions}")
    return conflicts


def relief(pack, sites, conflicts, refused, turn):
    """Reopen the local area even when both endpoints of the collision are fixed."""
    scores = Counter()
    exclusion = defaultdict(set)
    nearby = defaultdict(list)
    for k in pack.keys:
        if k not in pack.fixed and pack.sources[k]:
            for h, p in ((2*k[0],sites.out[k]), (2*k[0]-1,sites.pin[k])):
                nearby[h].append((p,k))
    for (x, h, z), owners in sorted(conflicts.items()):
        for net in sorted(owners):
            key = pack.keys[abs(net)-1]
            source = net > 0
            opposite = pack.sinks[key] if source else pack.sources[key]
            for k in (key, *opposite):
                if k in pack.fixed or not pack.sources[k]:
                    continue
                u, t, v = mesh_route.contact(pack,k,receive=(k != key) == source)
                distance = abs(x-u) + abs(z-v) + 3*abs(h-t)
                scores[k] += max(1, 23-distance)
        # Free occupied escape contacts near either side of a congested
        # landing. Keep a bounded square around the current blockage empty.
        reach = 4 + turn % 3
        for level in range(h-1, h+2):
            for (u,v),k in nearby[level]:
                distance = abs(x-2*u)+abs(z-2*v)+2*abs(h-level)
                if distance <= reach:
                    scores[k] += reach+4-distance
                    exclusion[k].update((i,j) for i in range(x//2-1,x//2+2)
                                        for j in range(z//2-1,z//2+2))
    moved = []
    for k,_ in sorted(scores.items(), key=lambda item: (-item[1], pack.table[item[0]]))[:24 + 6*(turn%4)]:
        refused[k].add(sites.out[k])
        old = sites.out[k]
        if sites.move(k, radius=min(10, 4+turn), avoid=refused[k] | exclusion[k], repair=True):
            moved.append((k,old,sites.out[k]))
    return moved


def _store(folder, body, name):
    path = folder / name
    with path.open("xb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as z:
        z.write(body)
    return sha256(body).hexdigest()


def reuse(directory, ordinal, request):
    """Accept prior paths only for a byte-identical, fully specified subproblem."""
    if directory is None:
        return None
    where = Path(directory) / f"solve-{ordinal:03d}"
    if not (where / "solve.json").exists():
        return None
    saved = io.read(where / "solve.json")
    if saved["request"] != request:
        return None
    payload = []
    for name, field in (("input", "request"), ("paths", "response"), ("progress", "diagnostic")):
        content = gzip.decompress((where / f"{name}.txt.gz").read_bytes())
        if sha256(content).hexdigest() != saved[field]:
            raise ValueError("archive and physical search disagree")
        payload.append(content)
    return CompletedProcess(["cached mesh study"], saved["code"], payload[1], payload[2])


@contextmanager
def trial(folder, *, repairs=6, cap=96, previous_mesh=None):
    """Keep every unsuccessful result and the precise ownership of its conflicts."""
    if not 0 <= repairs <= 20 or not 8 <= cap <= 1024:
        raise ValueError("invalid physical repair budget")
    ordinal = 0
    previous = {}
    directory = Path(folder)
    directory.mkdir(parents=True, exist_ok=False)
    route = mesh_route.route
    search = mesh_route._search

    def trace(pack, rounds, command, home, proposal=b""):
        nonlocal ordinal
        ordinal += 1
        work = directory / f"solve-{ordinal:03d}"
        work.mkdir()
        rounds = min(cap, rounds)
        before = mesh_route.encode(pack, rounds) + proposal
        entry = dict(sequence=ordinal, rounds=rounds, grid=list(pack.grid),
                     depth=pack.plan.depth, request=_store(work,before,"input.txt.gz"))
        io.freeze(work / "request.json", entry, False)
        del before
        child = reuse(previous_mesh, ordinal, entry["request"])
        if child is None:
            child = search(pack, rounds, command, home, proposal)
        else:
            print("REUSED IDENTICAL REQUEST", ordinal, entry["request"], flush=True)
            entry["reused_request"] = entry["request"]
        entry.update(code=child.returncode, response=_store(work,child.stdout,"paths.txt.gz"),
                     diagnostic=_store(work,child.stderr,"progress.txt.gz"))
        if not child.returncode:
            over, used, count = map(int, child.stdout.split(b"\n",1)[0].split())
            entry.update(collisions=over, turns=used, arcs=count)
            previous[id(pack)] = (work, child.stdout)
        io.freeze(work / "solve.json",entry,False)
        print("MESH", ordinal, pack.plan.depth, entry.get("collisions","blocked"),
              entry.get("turns",0), flush=True)
        return child

    def attempt(pack, iters, *, directory):
        try:
            return route(pack,iters,directory=directory)
        except negotiated.Congested as exc:
            if "contested mesh junctions" not in str(exc) or id(pack) not in previous:
                raise
            failure = str(exc)
        sites = Sites(pack)
        refused = defaultdict(set)
        home = Path(directory).resolve()
        command = mesh_route.refine.build_native(home)
        for step in range(repairs+1):
            work, raw = previous[id(pack)]
            conflicts = resources(pack)
            moves = relief(pack,sites,conflicts,refused,step) if step < repairs else []
            io.freeze(work / "repair.json", dict(
                disputed=[[list(q),sorted(owners)] for q,owners in sorted(conflicts.items())],
                moved=moves), False)
            if not moves:
                break
            proposal = b"REWIRE\n" + raw.partition(b"\n")[2]
            for retry in range(4):
                child = trace(pack,min(48, iters),command,home,proposal)
                if not child.returncode:
                    break
                isolated = re.search(rb"isolated mesh (?:contact|branch) (\d+)", child.stderr)
                if not isolated:
                    raise mesh_route._failure(child)
                edge = mesh_route.arcs(pack)[int(isolated[1])]
                if not sites.escape(edge,refused):
                    raise mesh_route._failure(child)
            else:
                raise mesh_route._failure(child)
            mesh_route.decode(pack,child.stdout)
            if not pack.collisions:
                pack.validate()
                return None
            failure = f"{pack.collisions} contested mesh junctions after {step+1} relocations"
        raise negotiated.Congested(failure)

    with patch.object(mesh_route, "route", attempt), patch.object(mesh_route, "_search", trace):
        yield
