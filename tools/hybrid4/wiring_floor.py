"""Fixed-placement lower bounds for extracted directional three-dimensional trees.

Every physical segment belongs to a transmitting tree or to one receiving
collector. A family of paths with disjoint launch *and* receive endpoints
therefore needs distinct crossings of any cut. It is not necessary to assume
that the router chose a shortest path. The bound does not apply after moving
a gate, changing a cell type or replacing a binary bus by a voltage channel.
"""

from __future__ import annotations

import argparse
from collections import defaultdict, deque
import gzip
from hashlib import sha256
from pathlib import Path

from rededa.pnr import mesh_route
from tools.weave3_micro.meter import digest, require
from . import lab_io as io, mesh_local_probe as probe


def matching(rows):
    """Count a matching and independently verify the corresponding vertex cover."""
    left = defaultdict(list)
    for a, b in rows:
        left[a].append(b)
    chosen, peer = {}, {}
    # Iterative augmenting paths also handle long alternating ladder cuts.
    for first in left:
        if first in chosen:
            continue
        pending = deque([first])
        seen, parent = {first}, {}
        done = False
        while pending and not done:
            a = pending.popleft()
            for b in left[a]:
                if b in parent:
                    continue
                parent[b] = a
                if b not in peer:
                    while True:
                        k = parent[b]
                        previous = chosen.get(k)
                        chosen[k], peer[b] = b, k
                        if previous is None:
                            break
                        b = previous
                    done = True
                    break
                if peer[b] not in seen:
                    seen.add(peer[b])
                    pending.append(peer[b])
    require(len(chosen) == len(peer) and all(peer[b] == a and b in left[a]
                                          for a, b in chosen.items()), "invalid cut matching")
    # All unmatched left vertices seed the alternating reachability test.
    reach = set(left) - chosen.keys()
    pending = deque(reach)
    rights = set()
    while pending:
        a = pending.popleft()
        for b in left[a]:
            if chosen.get(a) == b or b in rights:
                continue
            rights.add(b)
            require(b in peer, "cut still admits an augmenting path")
            if peer[b] not in reach:
                reach.add(peer[b])
                pending.append(peer[b])
    cover = set(left) - reach
    require(len(cover) + len(rights) == len(chosen)
            and all(a in cover or b in rights for a in left for b in left[a]),
            "crossing lower bound has no complete cover")
    return len(chosen)


def cuts(arcs, levels):
    """Independent directional cuts in actual block units and actual rise height."""
    claims = defaultdict(list)
    for source, sink, start, end in arcs:
        require(start[1] < end[1], "backward mesh connection")
        for axis in range(3):
            a, b = start[axis], end[axis]
            for at in range(min(a, b), max(a, b)):
                claims[axis, at, b > a].append((source, sink))
    by_axis = [[] for _ in range(3)]
    totals = [0, 0, 0]
    for (axis, at, positive), data in sorted(claims.items()):
        count = matching(data)
        weight = 1
        if axis == 1:
            span = levels[at+1] - levels[at]
            require(span > 0 and span % 2 == 0 and positive, "invalid stack level")
            weight = span // 2
        totals[axis] += count * weight
        by_axis[axis].append([at, int(positive), count, len(data), weight])
    return dict(crossings=dict(zip("XYZ", by_axis, strict=True)),
                minimum_horizontal=(totals[0]+1)//2 + (totals[2]+1)//2,
                minimum_torches=totals[1],
                min_x=(totals[0]+1)//2, min_z=(totals[2]+1)//2)


def occupancy(paths, levels, bound):
    """Bound the savings of a reroute if all non-mesh blocks remain fixed.

    A legal tree on either side of an arc has one root. Exactly one hop
    per logical arc crosses from its source tree to its destination tree.
    Subdividing vertical hops at torch pitch therefore leaves E - arcs
    internal joins. A length-d horizontal hop costs d-1 diodes and a join.
    Give the new route every possible diode support for free, but charge
    the old route for all of them, even where a support was shared.
    """
    points, terminals, hops = set(), set(), set()
    for path in paths:
        terminals.update((path[0], path[-1]))
        points.update(path)
        hops.update(zip(path, path[1:]))
    n = len(paths)
    require(len(points) - len(terminals) == len(hops) - n,
            "mesh branches do not form a pair of directed forests")
    torches = diodes = rises = horizontal = 0
    for (x, h, z), (u, k, v) in hops:
        if k != h:
            torches += (levels[k] - levels[h]) // 2
            rises += 1
        else:
            span = abs(u-x) + abs(v-z)
            horizontal += span
            diodes += span-1
    internal = len(points) - len(terminals) + torches - rises
    occupied = internal + torches + diodes
    require(occupied == horizontal + 2 * torches - n, "inconsistent emission count")
    target = sum(row[2] for axis in ("X", "Z") for row in bound["crossings"][axis])
    floor = target + 2 * bound["minimum_torches"] - n
    require(0 <= floor <= occupied, "inconsistent fixed mesh lower bound")
    return dict(joins=internal, diodes=diodes, torches=torches, occupied_without_support=occupied,
                maximum_allocated=occupied+diodes, minimum_without_support=floor,
                optimistic_saving=occupied+diodes-floor)


def screen(folder, *, blocks=True):
    source = folder / "solve.json"
    saved = io.read(source)
    require(not saved["code"] and not saved["collisions"], "requires a closed native solution")
    request, answer = [gzip.decompress((folder / file).read_bytes())
                       for file in ("input.txt.gz", "paths.txt.gz")]
    require(sha256(request).hexdigest() == saved["request"]
            and sha256(answer).hexdigest() == saved["response"], "unbound mesh")
    body, _ = probe._split(request)
    sites, obstacles, rounds = probe._parse(body)
    pack = sites.pack
    with probe._obstacles(pack, obstacles):
        require(mesh_route.encode(pack, rounds) == body, "noncanonical input")
        mesh_route.decode(pack, answer)
        mesh_route.validate(pack)
        metrics = probe._counts(pack, obstacles[0])
        edges = [(pack.table[a], pack.table[b], mesh_route.contact(pack, a),
                  mesh_route.contact(pack, b, receive=True)) for a, b in mesh_route.arcs(pack)]
        bound = cuts(edges, obstacles[0])
        if blocks:
            data = occupancy(list(pack.mesh.values()), obstacles[0], bound)
            require(data["torches"] == metrics.get("torches", 0)
                    and data["diodes"] == metrics.get("horizontal", 0),
                    "route model disagrees with independently counted devices")
            bound["occupancy"] = data
        require(bound["minimum_torches"] <= metrics.get("torches", 0)
                and bound["min_x"] <= metrics.get("x", 0)
                and bound["min_z"] <= metrics.get("z", 0), "lower bound exceeds the emitted routes")
    return dict(solver=digest(source), request=saved["request"], response=saved["response"],
                arcs=len(edges), realized=metrics, **bound)


def run(folder, source, *, replay=False):
    folder, source = Path(folder), Path(source)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    version = io.read(folder / "result.json")["format"] if replay else "minechip/fixed-placement-bound-2"
    require(version in ("minechip/fixed-placement-bound-1", "minechip/fixed-placement-bound-2"),
            "unrecognized floor ledger")
    blocks = version.endswith("-2")
    selected = {}
    for path in sorted((source / "mesh").glob("solve-*")):
        record = io.read(path / "solve.json")
        if record["code"] or record["collisions"]:
            continue
        found = selected[path.name] = screen(path, blocks=blocks)
        print(path.name, "horizontal", found["minimum_horizontal"], "/", found["realized"]["horizontal"],
              "vertical", found["minimum_torches"], "/", found["realized"]["torches"], flush=True)
    require(selected, "no verified native mesh")
    saved = dict(format=version, status="ANALYSIS",
                 study=digest(source / "screen.json"), solutions=selected)
    if blocks:
        final = io.read(source / "screen.json")
        if final["status"] == "SCREENED" and len(selected) == 2:
            costs = final["cost"]
            steps = [item["occupancy"]["diodes"] for item in selected.values()]
            if steps == [costs["compute_steps"], costs["ingress_steps"]]:
                saving = sum(item["occupancy"]["optimistic_saving"] for item in selected.values())
                saved["fixed_remainder"] = dict(original=costs["blocks"], optimistic_saving=saving,
                                                minimum=costs["blocks"]-saving)
                print("Fixed non-mesh minimum", saved["fixed_remainder"], flush=True)
    return io.freeze(folder / "result.json", saved, replay)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--replay", action="store_true")
    run(**vars(parser.parse_args(argv)))


if __name__ == "__main__":
    main()
