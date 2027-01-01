"""Positive, independently traceable escapes for lamps at different heights."""

from __future__ import annotations

from heapq import heappop, heappush
from itertools import count

from .. import lvs
from .io_package_route import (
    DIRS, FACES, GLASS, MECHANISMS, METAL, _diode, _material, _supporting_source,
    axis, check, exterior, move, reverse,
)


def _edges(p, y):
    """Arcs from one strongly driven conductor to the next."""
    if p[1] + 2 <= y:
        q = move(p, lvs.UP, 2)
        yield q, 1, True, {move(p, lvs.UP): "redstone_torch", q: METAL}
    if p[1] < y:
        for d in DIRS:
            torch = move(p, d)
            q = move(torch, lvs.UP)
            yield q, 1, True, {torch: f"redstone_wall_torch[facing={FACES[d]}]", q: METAL}
    for d in DIRS:
        for steps in (2, 3):
            q = move(p, d, steps)
            parts = {q: METAL}
            for i in range(1, steps):
                u = move(p, d, i)
                parts[u] = _diode(d)
                parts[move(u, lvs.DOWN)] = GLASS
            yield q, steps - 1, False, parts


def _endpoint(r, socket, normal, parts):
    lamp = move(socket, normal)
    if not exterior(r.layout, lamp):
        return None
    if lamp in parts or not r.free(lamp) or move(lamp, normal) in r.b:
        return None
    if any(sum(abs(a - b) for a, b in zip(lamp, pad["contact"], strict=True)) < 2
           for pad in r.pads):
        return None
    # Power may reach a lamp through a neighboring solid, a weak torch
    # or a direct output. This contact must see only the new socket.
    for d in lvs.DIRECTIONS:
        q = move(lamp, d)
        if q == socket:
            continue
        kind = _material(parts.get(q, r.b.get(q, "air")))
        if kind in lvs.TORCH | {"lever", lvs.BULB, lvs.RAIL, lvs.WALL}:
            return None
        if q in parts and kind == METAL:
            return None
        if lvs.conductor(kind) and _supporting_source(r.b, q):
            return None
    if _supporting_source(r.b, lamp):
        return None
    return lamp


def _path(r, root, normal):
    """Allow local detours around control walls. Prefer the least device delay."""
    edge, cross = axis(normal), 2 - axis(normal)
    rim = r.edge(normal)
    target = rim - normal[edge]
    queue = []
    best = {}
    serial = count()
    free = {}

    def clear(p):
        if p not in free:
            free[p] = (
                r.free(p)
                and abs(p[edge] - rim) <= max(4, r.y - root[1] + 1)
                and not _supporting_source(r.b, p)
                and not any(
                    _material(r.b.get(move(p, d), "air")) in MECHANISMS
                    for d in lvs.DIRECTIONS
                )
            )
        return free[p]

    def push(p, inverse, delay, points, parts):
        key = p, inverse
        if delay >= best.get(key, 10**9):
            return
        best[key] = delay
        estimate = delay + (r.y - p[1] + 1) // 2
        heappush(queue, (estimate, abs(p[cross] - root[cross]), len(parts), next(serial),
                         delay, p, inverse, points, parts))

    push(root, False, 0, [root], {})
    while queue:
        _, _, _, _, delay, p, inverse, points, parts = heappop(queue)
        if delay != best[p, inverse]:
            continue
        if p[1] == r.y and p[edge] == target and not inverse:
            lamp = _endpoint(r, p, normal, parts)
            if lamp is not None:
                return delay, points, parts, lamp
        for q, rt, invert, additions in _edges(p, r.y):
            polarity = inverse ^ invert
            if delay + rt >= best.get((q, polarity), 10**9):
                continue
            for pos, state in tuple(additions.items()):
                if state == GLASS and lvs.glass(_material(r.b.get(pos, "air"))):
                    del additions[pos]
            if root in additions or not additions.keys().isdisjoint(parts):
                continue
            if not all(clear(t) for t in additions):
                continue
            push(q, polarity, delay + rt, [*points, q], parts | additions)
    return None


def lift(r, pad, normal):
    """Replace only the exposed lamp and the private run of final buffers."""
    lamp = tuple(pad["contact"])
    chain = []
    root = move(lamp, normal, -1)
    while _material(r.b.get(root, "air")) == "repeater":
        _, props = lvs.parse(r.b[root])
        check(
            props.get("delay", "1") == "1" and props.get("locked", "false") == "false"
            and props.get("facing", "north") == FACES[reverse(normal)]
            and lvs.glass(_material(r.b.get(move(root, lvs.DOWN), "air"))),
            f"unusable lamp buffer at {root}",
        )
        chain.append(root)
        root = move(root, normal, -1)
    check(
        not r.layout.get("distributed_io") and lamp == tuple(pad["socket"])
        and chain and lvs.conductor(_material(r.b.get(root, "air"))),
        f"lamp at {lamp} has no isolated inward tap",
    )
    r.remove(lamp)
    for diode in chain:
        r.remove(diode)
    choices = []
    for face in (normal, *(d for d in DIRS if axis(d) != axis(normal))):
        if abs(r.edge(face) - root[axis(face)]) > max(4, r.y - root[1] + 1):
            continue
        option = _path(r, root, face)
        if option:
            choices.append((face, option))
    check(choices, f"no positive lamp escape from {root} to Y={r.y}")
    face, (delay, points, parts, endpoint) = min(
        choices, key=lambda item: (item[1][0], len(item[1][2]), item[0] != normal)
    )
    for p, raw in parts.items():
        r.add(p, raw)
    r.add(endpoint, lvs.LAMP, "package_pad")
    r.finish(pad, endpoint, points[-1], face, "lift", delay, [*points, endpoint], len(chain))
    if face != normal:
        r.routes[-1]["old_facing"] = FACES[normal]
