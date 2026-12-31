"""Shorten common source prefixes and common collector suffixes on a solved mesh.

Each trial only touches existing terminal planes. No rank, clock, state, fixed
contact, private owner, external net or inversion count is changed. The full
original resource validator still checks every contact and intermediate voxel.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

from rededa.pnr import mesh_route as mr
from rededa.synth.packing import Span
from tools.weave3_micro.meter import require

from . import lab_io as io, mesh_local_probe as probe, mesh_recover


def _line(p, q):
    x, h, z = p
    u, _, v = q
    width = abs(u - x) + abs(v - z)
    return [(x + k * (u - x) // width, h, z + k * (v - z) // width)
            for k in range(1, width)]


def _cells(path):
    used = set(path)
    for p, q in zip(path, path[1:]):
        if p[1] == q[1]:
            used.update(_line(p, q))
    return used


def _guard(pin, launch):
    x, h, z = pin
    u, t, v = launch
    if x == u and z == v:
        return (), None
    a, b = (x + u) // 2, (z + v) // 2
    return ((u, h, v), (a, h, b)), (a, t, b)


def _common(paths, incoming, depth):
    """Yield consecutive common prefixes in outward order from the physical gate."""
    path = paths[0]
    head = path[-1] if incoming else path[0]
    cost = 0
    row = []
    for length in range(min(depth + 1, min(map(len, paths)) - 1)):
        index = -length - 1 if incoming else length
        p = path[index]
        if p[1] != head[1] or any(other[index] != p for other in paths[1:]):
            break
        if row:
            cost += abs(p[0] - row[-1][0]) + abs(p[2] - row[-1][2]) - 1
        row.append(p)
        if not p[0] % 2 and not p[2] % 2:
            yield tuple(row), cost


def _walk(p, q, order):
    """A shortest horizontal elbow with two-block diode steps."""
    path = [p]
    for j in order:
        while path[-1][j] != q[j]:
            a = list(path[-1])
            a[j] += 2 if a[j] < q[j] else -2
            path.append(tuple(a))
    return tuple(path)


def _open(start, end, occupied, forbidden, released, hot):
    for order in ((0, 2), (2, 0)):
        path = _walk(start, end, order)
        if all(
            (q not in occupied or q in released)
            and ((mid := _line(p, q)[0]) not in occupied or mid in released)
            and mid not in forbidden and mid != hot
            for p, q in zip(path, path[1:])
        ):
            return path
        if start[0] == end[0] or start[2] == end[2]:
            break
    return None


class Slots:
    def __init__(self, pack):
        self.pack = pack
        self.levels, self.blocked, masks = mr._obstacles(pack)
        self.used = {(x, h, z) for x, h, z, kind in masks if kind == 0}
        self.forbid = {(x, h, z) for x, h, z, kind in masks if kind == 2}
        self.hot = set()
        for path in pack.mesh.values():
            self.used.update(_cells(path))
        for key in pack.keys:
            a = mr.contact(pack, key)
            self.used.add(a)
            if not pack.sources[key]:
                continue
            b = mr.contact(pack, key, receive=True)
            self.used.add(b)
            guard, hot = _guard(b, a)
            self.used.update(guard)
            if hot is not None:
                self.hot.add(hot)

    def _proposal(self, key, incoming, outgoing, overlap):
        pack = self.pack
        best = None
        answer = None
        d = key[0]
        rec = mr.contact(pack, key, receive=True)
        drive = mr.contact(pack, key)
        old_guard, old_hot = _guard(rec, drive)
        if old_hot:
            self.hot.remove(old_hot)
        try:
            for first, a in reversed(incoming):
                for last, b in reversed(outgoing):
                    x, h, z = first[-1]
                    u, t, v = last[-1]
                    for step in ((1, -1) if pack.spans[key].step else (0,)):
                        dx, dz = (0, 2 * step) if d % 2 else (2 * step, 0)
                        rx, rz = u - dx, v - dz
                        cost = (abs(rx - x) + abs(rz - z)) // 2
                        gain = a + b - cost
                        if gain < 1 or (best and -gain > best[0]) or (overlap and cost):
                            continue
                        released = _cells(first) | _cells(last) | set(old_guard)
                        released.difference_update((first[-1], last[-1]))
                        for sx in range(min(x, rx), max(x, rx) + 1, 2):
                            for sz in range(min(z, rz), max(z, rz) + 1, 2):
                                pin = sx, h, sz
                                launch = sx + dx, t, sz + dz
                                if not all(0 <= p[0] < pack.grid[0] * 2 - 1
                                           and 0 <= p[2] < pack.grid[1] * 2 - 1
                                           for p in (pin, launch)):
                                    continue
                                if not mr._gate_free(
                                    key, (launch[0] // 2, launch[2] // 2),
                                    (sx // 2, sz // 2), self.levels, self.blocked,
                                ):
                                    continue
                                guard, hot = _guard(pin, launch)
                                if any((q in self.used and q not in released)
                                       or q in (first[-1], last[-1]) for q in guard):
                                    continue
                                if hot and (hot in self.hot or (hot in self.used and hot not in released)):
                                    continue
                                left = _open(first[-1], pin, self.used, self.forbid, released, hot)
                                right = _open(last[-1], launch, self.used, self.forbid, released, hot)
                                if left is None or right is None:
                                    continue
                                new = _cells(left) | _cells(right)
                                if new.intersection(guard) or hot in new or not self.hot.isdisjoint(new):
                                    continue
                                motion = abs(launch[0] - drive[0]) + abs(launch[2] - drive[2])
                                rank = (-gain, motion, cost, sx, sz, step)
                                if best is None or rank < best:
                                    best = rank
                                    answer = (first, last, left, right, step, released,
                                              new | set(guard), hot, a, b)
        finally:
            if old_hot:
                self.hot.add(old_hot)
        return answer

    def move(self, k, depth, overlap):
        pack = self.pack
        arcs = [(q, k) for q in pack.sources[k]], [(k, q) for q in pack.sinks[k]]
        incoming = list(_common([pack.mesh[e] for e in arcs[0]], True, depth))
        outgoing = list(_common([pack.mesh[e] for e in arcs[1]], False, depth))
        if len(incoming) + len(outgoing) <= 2:
            return None
        answer = self._proposal(k, incoming, outgoing, overlap)
        if answer is None:
            return None
        first, last, left, right, step, released, added, hot, a, b = answer
        old_hot = _guard(first[0], last[0])[1]
        if old_hot:
            self.hot.remove(old_hot)
        if hot:
            self.hot.add(hot)
        self.used.difference_update(released)
        self.used.update(added)
        for e in arcs[0]:
            pack.mesh[e] = pack.mesh[e][:-len(first)] + left
        for e in arcs[1]:
            pack.mesh[e] = right[::-1] + pack.mesh[e][len(last):]
        x, _, z = right[-1]
        lane, launch = (x // 2, z // 2) if k[0] % 2 else (z // 2, x // 2)
        c = launch - step
        pack.coord[k] = lane
        pack.spans[k] = Span(min(c, launch), max(c, launch), c, launch)
        if step:
            pack.turn[k] = step
        return dict(
            node=pack.table[k], old=[first, last], new=[left, right],
            saved=a + b - len(left) - len(right) + 2,
        )


def collapse(pack, *, depth=5, overlap=False, branch=0, lifts=2, odd=False):
    """Keep the approved electrical DAG and submit the rewritten mesh to full validation."""
    require(not pack.collisions and 1 <= depth <= 16, "expected a conflict-free native mesh")
    before = mr.steps(pack)
    slots = Slots(pack)
    changes = []
    for k in mr._mobile(pack):
        proposal = slots.move(k, depth, overlap)
        if proposal:
            changes.append(proposal)
    mr.validate(pack)
    after = mr.steps(pack)
    require(sum(row["saved"] for row in changes) == before - after, "inexact shared-arm accounting")
    pack.length = after
    record = dict(before=before, after=after, moves=changes)
    if branch:
        from .mesh_local_trees import shorten

        record["branches"] = shorten(pack, depth=branch, lifts=lifts, odd=odd)
    return record


@contextmanager
def trial(folder, **settings):
    """Apply only to completed meshes, before any physical blocks are emitted."""
    dest = Path(folder)
    dest.mkdir(parents=True, exist_ok=False)
    original = mr.decode
    index = 0

    def decode(pack, body):
        nonlocal index
        original(pack, body)
        if not pack.collisions:
            index += 1
            record = collapse(pack, **settings)
            io.freeze(dest / f"fold-{index:03d}.json", record, False)

    with patch.object(mr, "decode", decode):
        yield


def run(folder, dest, *, depth=5, overlap=False, branch=0, lifts=2, odd=False, replay=False):
    folder, dest = Path(folder), Path(dest)
    if not replay:
        dest.mkdir(parents=True, exist_ok=False)
    meta = io.read(folder / "solve.json")
    source = probe._archived(folder, meta, "request", "input.txt.gz")
    paths = probe._archived(folder, meta, "response", "paths.txt.gz")
    record = dict(format="minechip/mesh-fold-1", depth=depth, overlap=overlap,
                  input_sha256=meta["request"], paths_sha256=meta["response"])
    if branch:
        record.update(branch=branch, lifts=lifts)
    if odd:
        record["odd"] = True
    io.freeze(dest / "settings.json", record, replay)
    sites, cap, rounds = probe._parse(probe._split(source)[0])
    pack = sites.pack
    with probe._obstacles(pack, cap):
        require(mr.encode(pack, rounds) == probe._split(source)[0], "input round trip failed")
        mr.decode(pack, paths)
        require(not pack.collisions, "unclosed source cannot be scored")
        record["before"] = probe._counts(pack, cap[0])
        changes = collapse(pack, depth=depth, overlap=overlap, branch=branch, lifts=lifts, odd=odd)
        record["after"] = probe._counts(pack, cap[0])
        record["moved"] = len(changes["moves"])
        if branch:
            record["rewritten_chains"] = changes["branches"]["changed"]
        io.freeze(dest / "moves.json", changes, replay)
        nx, nz, _ = mr._volume(pack)
        body = paths.partition(b"\n")[0] + b"\n" + b"".join(
            (" ".join(str((h * nz + z) * nx + x) for x, h, z in pack.mesh[edge]) + "\n").encode()
            for edge in mr.arcs(pack)
        )
    record["rewritten_sha256"] = sha256(body).hexdigest()
    if not replay:
        mesh_recover._store(dest, body, "paths.txt.gz")
    else:
        probe._archived(dest, record, "rewritten_sha256", "paths.txt.gz")
    rechecked = probe._score(source, body, 0)
    require(all(rechecked[k] == v for k, v in record["after"].items()),
            "rewritten physical resources differ under replay")
    io.freeze(dest / "result.json", record, replay)
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("dest", type=Path)
    parser.add_argument("--depth", type=int, default=5)
    parser.add_argument("--overlap", action="store_true")
    parser.add_argument("--branch", type=int, default=0)
    parser.add_argument("--lifts", type=int, default=2)
    parser.add_argument("--odd", action="store_true")
    parser.add_argument("--replay", action="store_true")
    print(run(**vars(parser.parse_args())))
