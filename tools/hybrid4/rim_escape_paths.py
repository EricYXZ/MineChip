"""Physical, equal-or-better distributed egress offers on the unmodified die.

Potential paths are searched on a private overlay, not on a graph in which
the signed old output or its neighbouring loads have been erased globally.
Every accepted route is materialized as physical diodes and strong blocks.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count

from rededa import lvs
from rededa.pnr.io_package_route import (
    DIRS,
    FACES,
    GLASS,
    MECHANISMS,
    METAL,
    _diode,
    _material,
    axis,
    check,
    move,
    reverse,
)

from . import pad_alternatives as alt


@contextmanager
def rim(r, face):
    """Mirror Routing.output's single-contact clearance beyond a flush Core."""
    core = r.layout.get("core")
    i = axis(face)
    side = "high" if face[i] > 0 else "low"
    previous = getattr(r, side)
    if (
        core
        and r.layout.get("distributed_io")
        and core[side][i] == r.edge(face)
        and core["low"][1] <= r.y <= core["high"][1]
    ):
        corner = move(previous, face)
        check(corner[i] // 16 == previous[i] // 16, "terminal would open another chunk")
        setattr(r, side, corner)
    try:
        yield
    finally:
        setattr(r, side, previous)


def _idle_bed(r, bed, fixed):
    if (
        bed in fixed
        or bed in r.protected
        or bed in r.openings
        or bed in r.removed
        or not lvs.glass(_material(r.b.get(bed, "air")))
    ):
        return False
    # A brace or an observed glass face remains reserved, even if its top is air.
    return not any(_material(r.b.get(move(bed, d), "air")) in MECHANISMS for d in lvs.DIRECTIONS)


def _start(r, pad):
    old, start = tuple(pad["contact"]), tuple(pad["socket"])
    check(
        r.layout.get("distributed_io")
        and pad["kind"] == "output"
        and old[1] == start[1] == r.y
        and _material(r.b[old]) == "repeater"
        and lvs.conductor(_material(r.b[start]))
        and (start in r.owners or pad.get("source") == "logic"),
        "not an independent distributed output",
    )
    r.remove(old)
    bed = move(old, lvs.DOWN)
    if lvs.glass(_material(r.b.get(bed, "air"))):
        r.remove(bed)
    return start


def _backdrop(r):
    """Do not copy or mutate ambient copper, reserved air, frame or other lanes."""
    from copy import copy

    trial = copy(r)
    trial.b = alt._Overlay(r.b)
    trial.removed, trial.changed = set(), {}
    return trial


def _price(r, p, fixed):
    """Nonnegative number of new blocks for one diode, or zero if blocked."""
    if not r._safe(p):
        return 0
    bed = move(p, lvs.DOWN)
    if r._safe(bed, support=True):
        return 2
    return int(_idle_bed(r, bed, fixed))


def _lower(distance):
    # Stock positive legs use (one diode, one solid) or (two diodes, one solid).
    return (distance + 1) // 2


def _prefix(r, start, face):
    """Reproduce the stock two-inverter pickup, returning its two conductors."""
    raw = f"redstone_wall_torch[facing={FACES[face]}]"
    check(r.b.get(move(start, face)) == raw, "no existing inverter in that direction")
    second = move(start, face, 4)
    check(
        all(r._safe(move(start, face, i)) for i in range(2, 7)) and r.free(move(second, lvs.UP)),
        "blocked complementary output relay",
    )
    vertices = []
    for k in (2, 5):
        diode = move(start, face, k)
        r.add(move(diode, lvs.DOWN), GLASS)
        r.add(diode, _diode(face))
        end = move(diode, face)
        r.add(end, METAL)
        vertices.append(end)
    r.add(second, raw)
    return vertices


def _render(r, pad, face, steps, fixed, reused, *, complement=False):
    with rim(r, face):
        start = _start(r, pad)
        vertices = [start]
        delay = 1
        if complement:
            vertices.extend(_prefix(r, start, face))
            delay += 4
        operations = []

        def diode(p, d, role="package_route"):
            bed = move(p, lvs.DOWN)
            price = _price(r, p, fixed)
            check(price, "blocked output or glass bed")
            if price == 1:
                reused.add(bed)
            else:
                operations.append((bed, GLASS, role))
            operations.append((p, _diode(d), role))

        for direction, span in steps:
            check(
                span in (2, 3) and direction in DIRS and direction != reverse(face),
                "invalid egress step",
            )
            q = vertices[-1]
            for k in range(1, span):
                diode(move(q, direction, k), direction)
            end = move(q, direction, span)
            check(r._safe(end), "blocked conductor")
            operations.append((end, METAL, "package_route"))
            vertices.append(end)
            delay += span - 1
        terminal = vertices[-1]
        contact = move(terminal, face)
        diode(contact, face, "package_pad")
        # Clearance is relative to the old die. Once installed, each
        # in-line diode intentionally powers the next diode or conductor.
        for pos, raw, role in operations:
            r.add(pos, raw, role)
        if (name := r.owners.get(start)) is not None:
            r.branches[name] = list(terminal)
        r.finish(pad, contact, terminal, face, "route", delay, [*vertices, contact], 1)


@dataclass
class Choice:
    bid: alt.Offer
    method: str
    beds: tuple = ()

    @property
    def original(self):
        return self.method == "original"

    @property
    def rank(self):
        delay, active, seams, blocks = self.bid.cost
        return active, seams, blocks, delay, int(not self.original)

    @property
    def key(self):
        return self.rank, tuple(map(tuple, self.bid.route["points"])), self.bid.pad["facing"]

    def describe(self):
        return dict(
            method=self.method,
            **self.bid.describe(),
            points=self.bid.route["points"],
            reused_beds=self.beds,
        )


def _paths(r, pad, face, incumbent, *, budget, variants, stats, complement=False, diverse=False):
    """Bounded A* with several predecessors for an equal-delay contact.

    A physical position can be reached with either a short or a long last
    pitch. The first path is not a proof of optimality. Search exhaustion
    and every proposed/blocked path remain distinct in the outer receipt.
    """
    board = _backdrop(r)
    old = tuple(pad["contact"])
    start = _start(board, pad)
    fixed = r.changed.keys()
    with rim(board, face):
        i = axis(face)
        stop = board.edge(face) - face[i]
        lateral = 2 - i
        delta, active, seams, volume = incumbent.bid.cost
        cap = min(delta, active)
        allowed = seams + alt._crossing(old, r.b[old])
        ceiling = volume + len(board.removed)
        if complement:
            start = _prefix(board, start, face)[-1]
            cap = min(delta - 4, active - 3)
            allowed -= sum(alt._crossing(p, board.b[p]) for p in board.changed)
            ceiling -= len(board.changed)
        distance = (stop - start[i]) * face[i]
        stats.update(
            distance=distance,
            limit_rt=cap,
            min_rt=_lower(max(distance, 0)),
            explored=0,
            returned=0,
            limited=False,
        )
        if distance < 0 or distance == 1 or _lower(distance) > cap:
            stats["status"] = "DISTANCE_BOUND"
            return
        if allowed < 0 or ceiling < 1:
            stats["status"] = "MATERIAL_BOUND"
            return
        prices, clear = {}, {}

        def diode(p):
            if p not in prices:
                prices[p] = _price(board, p, fixed)
            return prices[p]

        def conductor(p):
            if p not in clear:
                clear[p] = board._safe(p)
            return clear[p]

        # Leave from the unchanged strong contact, even if the outward
        # neighbour is an existing torch. A side exit can save the entire
        # double-inversion prefix; that prefix is never removed from the core.
        serial = count()
        queue = [((_lower(distance), 0, 0, 0, 0), next(serial), start, 0, 0, 0, (), None)]
        visited = Counter()
        arrivals = Counter()
        while queue and stats["explored"] < budget and stats["returned"] < variants:
            _, _, p, elapsed, crossed, blocks, steps, side = heappop(queue)
            # Monotone normal position, no lateral about-face on the same row.
            # At most three different 2/3 decompositions per state.
            state = p, side
            if visited[state] >= 3:
                continue
            visited[state] += 1
            stats["explored"] += 1
            if p[i] == stop:
                terminal = move(p, face)
                if (
                    diode(terminal)
                    and move(terminal, face) not in board.b
                    and crossed + alt._crossing(terminal, _diode(face)) <= allowed
                    and blocks + diode(terminal) <= ceiling
                    and (not diverse or arrivals[terminal] < 2)
                ):
                    arrivals[terminal] += 1
                    stats["returned"] += 1
                    yield steps
            for d in (face, *(v for v in DIRS if axis(v) == lateral)):
                if side is not None and d == reverse(side):
                    continue
                for n in (2, 3):
                    q = move(p, d, n)
                    remaining = (stop - q[i]) * face[i]
                    t = elapsed + n - 1
                    lower = t + _lower(remaining)
                    if (
                        remaining < 0
                        or remaining == 1
                        or lower > cap
                        or blocks + n + 1 > ceiling
                        or not conductor(q)
                    ):
                        continue
                    raw = _diode(d)
                    pieces = [move(p, d, k) for k in range(1, n)]
                    if not all(diode(v) for v in pieces):
                        continue
                    seams = crossed + sum(alt._crossing(v, raw) for v in pieces)
                    amount = blocks + 1 + sum(diode(v) for v in pieces)
                    if seams > allowed or amount + 1 > ceiling:
                        continue
                    # Different pitches with the same RT can differ by an
                    # electrode crossing and whether an old bed is usable.
                    priority = (lower, seams, abs(q[lateral] - start[lateral]), -t, amount)
                    heappush(
                        queue,
                        (
                            priority,
                            next(serial),
                            q,
                            t,
                            seams,
                            amount,
                            (*steps, (d, n)),
                            None if d == face else d,
                        ),
                    )
        stats["limited"] = bool(queue)
        stats["status"] = "OFFERS" if stats["returned"] else "NO_ROUTE"


def offers(r, pad, incumbent, notes, *, budget, variants, extended=False):
    """Retain the measured plan as a fallback and never price a later port."""
    options = [incumbent]
    fixed = r.changed.keys()
    emitted = set()
    if incumbent.bid.route["mode"] == "keep":
        notes.append(dict(status="AT_BOUND"))
        return options
    searches = [(d, False) for d in sorted(DIRS)]
    if extended:
        start = tuple(pad["socket"])
        searches += [
            (d, True)
            for d in sorted(DIRS)
            if r.b.get(move(start, d)) == f"redstone_wall_torch[facing={FACES[d]}]"
        ]
    for d, complement in searches:
        stats = dict(face=FACES[d], plans=[])
        if extended:
            stats["pickup"] = "restored" if complement else "direct"
        notes.append(stats)
        try:
            for steps in _paths(
                r,
                pad,
                d,
                incumbent,
                budget=budget,
                variants=variants,
                stats=stats,
                complement=complement,
                diverse=extended,
            ):
                reused = set()
                retain = not complement and not steps and FACES[d] == pad["facing"]

                def build(
                    local,
                    pin,
                    d=d,
                    steps=steps,
                    reused=reused,
                    retain=retain,
                    complement=complement,
                ):
                    if retain:
                        local.output(pin, d)
                    else:
                        _render(local, pin, d, steps, fixed, reused, complement=complement)

                try:
                    bid = alt._draft(r, pad, build)
                    bid.claims |= frozenset(reused)
                    method = "retain" if retain else "restored" if complement else "direct"
                    option = Choice(bid, method, tuple(sorted(reused)))
                    key = option.key
                    item = option.describe()
                    stats["plans"].append(item)
                    if any(v > old for v, old in zip(bid.cost, incumbent.bid.cost, strict=True)):
                        item["status"] = "REGRESSION"
                    elif key in emitted or (
                        bid.route == incumbent.bid.route
                        and bid.additions == incumbent.bid.additions
                    ):
                        item["status"] = "DUPLICATE"
                    else:
                        emitted.add(key)
                        options.append(option)
                        item["status"] = "OFFER"
                except ValueError as exc:
                    stats["plans"].append(dict(status="REJECT", steps=steps, reason=str(exc)))
        except ValueError as exc:
            stats.update(status="REJECT", reason=str(exc))
    return sorted(options, key=lambda x: x.key)
