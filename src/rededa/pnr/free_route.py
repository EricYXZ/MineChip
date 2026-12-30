"""Route short rectilinear trees in the actual gaps between placed macros.

The global router provides direction, polarity, and a collision-free set of
contacts. Within a local window we may move a group of vertical crossings
and turn on *either* X/Z plane. A fanout may share a single inverter stack.
For fanin, each driver retains its own inversion before the wired OR.

All accepted paths are monotone between the original electrical terminals.
Every sink therefore sees the same number of one-tick repeaters and torches.
The chip is extracted from blocks as usual, without reading these proposals.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from ..verify import lvs
from .compact_compound import _isolated
from .layout import TORCH
from .voxel import FACE


@dataclass(frozen=True, slots=True)
class _Window:
    key: tuple[int, int]
    outgoing: bool
    arms: tuple[tuple[int, int], ...]
    pivot: int
    shift: int
    trim: tuple[tuple[int, int], ...]


def _windows(pack, key, outgoing):
    """Find parallel arms with a common movable (untapped) portion."""
    if outgoing:
        taps, center = pack.sinks[key], pack.spans[key].launch
    else:
        taps, center = pack.sources[key], pack.spans[key].collect
    if len(taps) < 2:
        return
    coord = pack.coord
    common = coord[key]
    groups = defaultdict(list)
    for other in taps:
        if outgoing:
            ends = [pack.spans[other].collect]
            ends.extend(coord[q] for q in pack.sources[other] if q != key)
        else:
            ends = [pack.spans[other].launch]
            ends.extend(coord[q] for q in pack.sinks[other] if q != key)
            if other in pack.left:
                ends.append(pack.left[other])
        if min(ends) > common:
            groups[1].append((coord[other], min(ends) - common, other))
        if max(ends) < common:
            groups[-1].append((coord[other], common - max(ends), other))
    contacts = [center, *(coord[a] for a in taps)]
    if outgoing and key in pack.left:
        contacts.append(pack.left[key])
    for sign, group in groups.items():
        group.sort()
        for i, (first, reach, _) in enumerate(group):
            for j in range(i + 1, min(len(group), i + 6)):
                last, length, _ = group[j]
                if last - first > 12:
                    break
                reach = min(reach, length)
                pivot = min(last, max(first, center))
                arms = tuple(a for _, _, a in group[i:j + 1])
                keep = [center, pivot, *(coord[a] for a in taps if a not in arms)]
                if outgoing and key in pack.left:
                    keep.append(pack.left[key])
                trim = tuple(
                    (old, new) for old, new in (
                        (min(contacts), min(keep)), (max(contacts), max(keep))
                    ) if old != new
                )
                # A through-branch must terminate before another driver's
                # join. A tree ending in separate vias may use the join.
                yield _Window(key, outgoing, arms, pivot, sign * min(reach, 20), trim)


class _Blocked(Exception):
    pass


class _Patch:
    """Collect both sides of an atomic occupancy and electrical check."""

    def __init__(self, chip, window, bottom, top):
        self.p, self.w = chip, window
        self.bottom, self.top = bottom, top
        self.old, self.new, self.contacts = set(), {}, set()
        self.axis = window.key[0] % 2
        self.vias = []

    def point(self, a, b, y):
        return (b, y, a) if self.axis else (a, y, b)

    def contact(self, x, z, y):
        q = self.point(x, z, y)
        block = self.p.blocks.get(q)
        if not block or not lvs.conductor(lvs.parse(block)[0]) or q in self.old:
            raise _Blocked
        self.contacts.add(q)

    def discard(self, q, key, *, expect=None):
        if q in self.contacts or self.p.tags.get(q) != f"L{key[0]}.{key[1]}":
            raise _Blocked
        if expect and self.p.blocks.get(q) != expect:
            raise _Blocked
        self.old.add(q)

    def stub(self, start, end, y, key):
        """Erase a private arm, preserving the conductor at its new tap."""
        a, b = start
        c, d = end
        self.contact(c, d, y)
        distance = abs(c - a) + abs(d - b)
        if not distance:
            return
        dx, dz = (c - a) // distance, (d - b) // distance
        for i in range(distance):
            x, z = a + i * dx, b + i * dz
            q = self.point(x, z, y)
            block = lvs.parse(self.p.blocks.get(q, "air"))[0]
            if i % 2:
                if block != "repeater":
                    raise _Blocked
                below = self.point(x, z, y - 1)
                if not lvs.glass(lvs.parse(self.p.blocks.get(below, "air"))[0]):
                    raise _Blocked
                self.discard(below, key)
            elif not lvs.conductor(block) or block == lvs.LAMP:
                raise _Blocked
            self.discard(q, key)

    def add(self, position, block, role):
        if position in self.p.blocks and position not in self.old:
            raise _Blocked
        if position in self.new and self.new[position] != (block, role):
            raise _Blocked
        self.new[position] = block, role

    def solid(self, a, b, y):
        q = self.point(a, b, y)
        if q not in self.contacts:
            self.add(q, self.p.palette["join"], "join")

    def line(self, start, end, y):
        """A local segment can turn perpendicular to its global channel."""
        a, b = start
        c, d = end
        n = abs(c - a) + abs(d - b)
        if not n:
            return
        dx, dz = (c - a) // n, (d - b) // n
        sign = 1 if self.w.outgoing else -1
        direct = (sign * dz, sign * dx) if self.axis else (sign * dx, sign * dz)
        axis = "x" if direct[0] else "z"
        repeater = f"repeater[delay=1,facing={FACE[direct]}]"
        for i in range(1, n, 2):
            x, z = a + dx * i, b + dz * i
            self.add(self.point(x, z, y), repeater, axis)
            self.add(self.point(x, z, y - 1), self.p.palette["support_" + axis], axis)
            self.solid(x + dx, z + dz, y)

    def via(self, a, b, src, targets):
        for y in range(self.bottom + 1, self.top):
            part = TORCH if (y - self.bottom) % 2 else self.p.palette["join"]
            self.add(self.point(a, b, y), part, "join")
        self.vias.append(
            dict(
                kind="branch_inverter", stage=src[0] + 1, src=src[1], dst=targets[0][1],
                destinations=[t[1] for t in targets],
                start=self.point(a, b, self.bottom), end=self.point(a, b, self.top),
            )
        )

    def lay(self, step, shared):
        w, pack = self.w, self.p.pack
        driver, arm = (self.bottom, self.top) if w.outgoing else (self.top, self.bottom)
        b, pivot = 2 * pack.coord[w.key], 2 * w.pivot
        turn = b + 2 * step
        self.contact(pivot, b, driver)
        for a, end in w.trim:
            self.stub((2 * a, b), (2 * end, b), driver, w.key)
        xs = []
        for other in w.arms:
            x = 2 * pack.coord[other]
            xs.append(x)
            dst = other if w.outgoing else w.key
            for y in range(self.bottom + 1, self.top):
                part = TORCH if (y - self.bottom) % 2 else self.p.palette["join"]
                self.discard(self.point(x, b, y), dst, expect=part)
            self.stub((x, b), (x, turn), arm, other)
        layer = arm if shared else driver
        if shared:
            self.solid(pivot, b, layer)
            self.via(pivot, b, w.key, w.arms)
        self.line((pivot, b), (pivot, turn), layer)
        for end in (min(xs), max(xs)):
            self.line((pivot, turn), (end, turn), layer)
        if not shared:
            for x, other in zip(xs, w.arms, strict=True):
                src, dst = (w.key, other) if w.outgoing else (other, w.key)
                self.via(x, turn, src, (dst,))
        if len(self.new) >= len(self.old):
            raise _Blocked
        if not _isolated(self.p.blocks, self.old | self.new.keys(), self.contacts):
            raise _Blocked

    def commit(self):
        p, key = self.p, self.w.key
        for q in self.old:
            del p.blocks[q], p.tags[q], p.classes[q]
        for q, (block, role) in self.new.items():
            p.blocks[q], p.tags[q], p.classes[q] = block, f"LOCAL.{key[0]}.{key[1]}", role


def route(chip):
    """Reroute a bounded set of adjacent branches under exact geometry."""
    pack = chip.pack
    vias = {
        ((v["stage"] - 1, v["src"]), (v["stage"], v["dst"])): i
        for i, v in enumerate(chip.vias)
        if not v.get("deck") and v["kind"] == "vertical_inverter"
    }
    # A previous physical compound may already have absorbed a crossing.
    # Its old contact is no longer a valid bound for trimming a branch.
    stale = {
        (k, outgoing) for u in pack.keys for v in pack.sinks[u]
        if (u, v) not in vias for k, outgoing in ((u, True), (v, False))
    }
    stale.update((k, bool(part)) for k, part in getattr(pack, "jogs", {}))
    proposals = [
        w for key in pack.keys for fanout in (True, False)
        for w in _windows(pack, key, fanout)
    ]

    def score(w):
        saved = (len(w.arms) - 1) * abs(w.shift)
        saved += sum(abs(a - b) for a, b in w.trim)
        saved -= abs(pack.coord[w.arms[0]] - pack.coord[w.arms[-1]])
        return saved, w.outgoing, len(w.arms)

    replaced, fresh, busy = set(), [], stale
    before = len(chip.blocks)
    fanin = fanout = 0
    for w in sorted(proposals, key=score, reverse=True):
        if (w.key, w.outgoing) in busy or any((a, not w.outgoing) in busy for a in w.arms):
            continue
        pairs = [(w.key, a) if w.outgoing else (a, w.key) for a in w.arms]
        if any(pair not in vias or vias[pair] in replaced for pair in pairs):
            continue
        stage = pairs[0][1][0]
        bottom, top = chip.stages[stage - 1]["y"], chip.stages[stage]["y"] - 2
        if top - bottom < 2 or (top - bottom) % 4 != 2:
            continue
        sign = 1 if w.shift > 0 else -1
        # Sharing the inversion is only valid on a single-driver fanout.
        # At its final arm endpoint an unrelated driver can also enter a
        # collector, so always stop a shared branch one step before it.
        for distance in range(abs(w.shift), -1, -1):
            shared = w.outgoing and distance < abs(w.shift)
            if not shared and distance == 0:
                break
            patch = _Patch(chip, w, bottom, top)
            try:
                patch.lay(sign * distance, shared)
            except _Blocked:
                continue
            patch.commit()
            busy.add((w.key, w.outgoing))
            busy.update((a, not w.outgoing) for a in w.arms)
            replaced.update(vias[pair] for pair in pairs)
            fresh.extend(patch.vias)
            fanout += int(w.outgoing)
            fanin += int(not w.outgoing)
            break
    if replaced:
        chip.vias = [v for i, v in enumerate(chip.vias) if i not in replaced] + fresh
    saved = before - len(chip.blocks)
    if chip.die and "blocks" in chip.die:
        chip.die["blocks"] -= saved
    return dict(
        fanout_trees=fanout, fanin_trees=fanin,
        relocated_crossings=len(replaced), shared_vias=len(replaced) - len(fresh),
        maze_routes=len(getattr(pack, "jogs", {})),
        saved_blocks=saved,
    )
