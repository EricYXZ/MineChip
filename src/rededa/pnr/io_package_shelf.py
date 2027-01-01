"""Recover independent outlet lines from a bank of overlapping lamp tiers.

An intermediate row can turn directly onto the adjoining face. Find an
injective assignment of usable old drive taps to crossing-free lanes on
the free level halfway between the two shelves. A turn is valid only if
both of the contact pillars and every new support fit the real material.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import lvs
from .io_package_route import DIRS, GLASS, METAL, _diode, _material, axis, exterior, move, reverse
from .io_package_trim import _diode as valid_diode, _loads


@dataclass
class Path:
    pad: dict
    face: tuple
    root: tuple
    old_delay: int
    removed: tuple
    points: list
    additions: dict
    delay: int


def _taps(r, pad):
    normal = lvs.SIDE[pad["facing"]]
    old = tuple(pad["contact"])
    if old != tuple(pad["socket"]) or _material(r.b[old]) != lvs.LAMP:
        return
    gone = [old]
    q = move(old, normal, -1)
    consumer = old
    elapsed = 0
    while True:
        if valid_diode(r.b, q, reverse(normal)):
            elapsed += 1
            gone.extend((q, move(q, lvs.DOWN)))
        elif lvs.conductor(_material(r.b.get(q, "air"))) and elapsed:
            # Preserve the first non-private branch even if an apparent
            # straight continuation exists on its opposite face.
            if _loads(r.b, q) != {consumer}:
                return
            yield q, elapsed, tuple(gone)
            gone.append(q)
        else:
            return
        consumer, q = q, move(q, normal, -1)


def _lane(r, pad, tap, face):
    root, old_delay, removed = tap
    cross = axis(face)
    span = abs(r.edge(face) - root[cross]) - 1
    height = r.y - root[1]
    if span < 2 or height < 0 or height % 4:
        return None
    first = move(root, lvs.UP, 2) if height else root
    end = move(first, face, span)
    socket = move(end, lvs.UP, height - 2) if height else end
    lamp = move(socket, face)
    if not exterior(r.layout, lamp):
        return None
    if any(sum(abs(a-b) for a,b in zip(lamp, other["contact"], strict=True)) < 2
           for other in r.pads):
        return None
    parts = {move(root, lvs.UP): "redstone_torch", first: METAL} if height else {}
    points = [root, first] if height else [root]
    q = first
    while span:
        n = 3 if span == 3 else 2
        for i in range(1, n):
            p = move(q, face, i)
            parts[p] = _diode(face)
            parts[move(p, lvs.DOWN)] = GLASS
        q = move(q, face, n)
        parts[q] = METAL
        points.append(q)
        span -= n
    while q != socket:
        parts[move(q, lvs.UP)] = "redstone_torch"
        q = move(q, lvs.UP, 2)
        parts[q] = METAL
        points.append(q)
    parts[lamp] = lvs.LAMP
    if not all(r.free(p) for p in parts):
        return None
    delay = sum(_material(b) in lvs.TORCH | {"repeater"} for b in parts.values())
    return Path(pad, face, root, old_delay, removed, points + [lamp], parts, delay)


def _plan(r, pads, face, *, partial=False):
    cross = axis(face)
    along = 2 - cross
    offers = {}
    for pad in pads:
        routes = []
        for tap in _taps(r, pad):
            lane = _lane(r, pad, tap, face)
            if lane:
                routes.append(lane)
        if not routes and not partial:
            return []
        if routes:
            offers[tuple(pad["contact"])] = sorted(
                routes, key=lambda route: (route.delay - route.old_delay, route.root)
            )
    assigned = {}

    def choose(p, seen):
        for lane in offers[p]:
            track = lane.root[along]
            if track in seen:
                continue
            seen.add(track)
            if track not in assigned or choose(tuple(assigned[track].pad["contact"]), seen):
                assigned[track] = lane
                return True
        return False

    for pin in sorted(offers, key=lambda p: (len(offers[p]), p)):
        if not choose(pin, set()) and not partial:
            return []
    tracks = sorted(assigned)
    if any(b - a < 2 for a, b in zip(tracks, tracks[1:])):
        return []
    return [assigned[t] for t in tracks]


def _apply(r, lanes):
    for lane in lanes:
        for p in lane.removed:
            if any(_material(r.b.get(move(p, step), "air")) == lvs.WALL for step in DIRS):
                continue
            r.remove(p)
        for p, material in lane.additions.items():
            r.add(p, material, "package_route" if material != lvs.LAMP else "package_pad")
        before = lane.pad["facing"]
        r.finish(lane.pad, lane.points[-1], lane.points[-2], lane.face, "lift",
                 lane.delay, lane.points, lane.old_delay)
        r.routes[-1]["old_facing"] = before


def turn_crowded_face(r):
    """Free a blocked switch column by turning its old lamp inside the same shelf."""
    work = []
    for p in r.pads:
        if p["kind"] != "output" or p["contact"][1] != r.y:
            continue
        cross = 2 - axis(lvs.SIDE[p["facing"]])
        q = tuple(p["contact"])
        distance = min(q[cross] - r.low[cross], r.high[cross] - q[cross])
        work.append((distance, q, p))
    for _, _, pad in sorted(work):
        cross = 2 - axis(lvs.SIDE[pad["facing"]])
        choices = []
        for tap in _taps(r, pad):
            for face in DIRS:
                if axis(face) == cross and (lane := _lane(r, pad, tap, face)):
                    choices.append(lane)
        if choices:
            lane = min(choices, key=lambda k: (k.delay, -k.old_delay, k.root))
            _apply(r, [lane])
    return bool(r.routes)


def route(r, pads):
    """Promote inner clock-free escape tiers, leaving local fast paths for the others."""
    levels = sorted({p["contact"][1] for p in pads})
    if len(levels) < 3 or r.layout.get("distributed_io"):
        return pads
    if len({axis(lvs.SIDE[p["facing"]]) for p in pads}) != 1:
        return pads
    middle = [p for p in pads if p["contact"][1] == levels[-2]]
    crossing = 2 - axis(lvs.SIDE[middle[0]["facing"]])
    faces = [d for d in DIRS if axis(d) == crossing]
    faces.sort(key=lambda d: sum(abs(p["contact"][crossing] - r.edge(d)) for p in middle))
    for d in faces:
        lanes = _plan(r, middle, d)
        if not lanes:
            continue
        _apply(r, lanes)
        remaining = [p for p in pads if p not in middle]
        occupied = {tuple(p["contact"]) for p in r.pads if p["contact"][1] == r.y}
        blocked = []
        for pad in remaining:
            x,y,z = pad["contact"]
            if y >= r.y:
                continue
            p = x,r.y,z
            if p in occupied or any(move(p, normal) in occupied for normal in DIRS):
                blocked.append(pad)
        if blocked:
            relief = _plan(r, blocked, reverse(d), partial=True)
            _apply(r, relief)
            remaining = [p for p in remaining if not any(p is lane.pad for lane in relief)]
        return remaining
    return pads
