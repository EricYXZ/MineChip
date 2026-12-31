"""Isolated geometric choices for a coplanar Weave package.

All routes are built by the existing physical terminal writers. An offer is
a private overlay of just the touched blocks, not a second copy of the die.
The common terminal plane, original socket readers, exposed device type and
occupied chunk set remain hard constraints. No production hook is installed.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import MutableMapping
from contextlib import ExitStack, contextmanager
from copy import copy
from dataclasses import dataclass
from functools import lru_cache
from unittest.mock import patch

from rededa import lvs
from rededa.pnr import io_package, io_package_shelf as shelves
from rededa.pnr.io_package_route import (
    DIRS, FACES, Routing, _material, axis, check, chunk, move,
)


class _Overlay(MutableMapping):
    """Read through to an immutable original, including after a local deletion."""

    def __init__(self, base):
        self.base = base
        self.delta = {}
        self.deleted = set()

    def __getitem__(self, key):
        if key in self.deleted:
            raise KeyError(key)
        if key in self.delta:
            return self.delta[key]
        return self.base[key]

    def __contains__(self, key):
        return key not in self.deleted and (key in self.delta or key in self.base)

    def get(self, key, default=None):
        if key in self.deleted:
            return default
        if key in self.delta:
            return self.delta[key]
        return self.base.get(key, default)

    def __setitem__(self, key, value):
        self.deleted.discard(key)
        self.delta[key] = value

    def __delitem__(self, key):
        if key not in self:
            raise KeyError(key)
        self.delta.pop(key, None)
        if key in self.base:
            self.deleted.add(key)

    def __iter__(self):
        yield from (k for k in self.base if k not in self.deleted)
        yield from (k for k in self.delta if k not in self.base)

    def __len__(self):
        return len(self.base) - len(self.deleted) + sum(k not in self.base for k in self.delta)


@lru_cache(maxsize=1024)
def _active(raw):
    return _material(raw) in lvs.DIODES | lvs.TORCH | {
        "observer", "lever", lvs.BULB, lvs.TRAP, lvs.LAMP, lvs.RAIL,
    }


@lru_cache(maxsize=1024)
def _electrode(raw):
    kind, attrs = lvs.parse(raw)
    if kind not in lvs.DIODES:
        return None
    return lvs.SIDE[attrs.get("facing", "north")]


def _crossing(p, raw):
    d = _electrode(raw)
    return sum(chunk(p) != chunk(move(p, d, k)) for k in (-1, 1)) if d else 0


@dataclass
class Offer:
    route: dict
    pad: dict
    additions: dict
    removals: set
    links: list
    branches: dict
    cost: tuple
    claims: frozenset
    live: frozenset

    @property
    def key(self):
        return self.cost, tuple(self.pad["contact"]), self.pad["facing"]

    def describe(self):
        return dict(
            old=self.route["old_contact"], contact=self.pad["contact"],
            face=self.pad["facing"], mode=self.route["mode"],
            delay_rt=self.route["delay_rt"], delta_rt=self.route["delta_rt"],
            cost=self.cost, added=len(self.additions), removed=len(self.removals),
        )


def _draft(r, pad, operation):
    local = copy(r)
    local.b = _Overlay(r.b)
    local.changed, local.removed, local.branches = {}, set(), {}
    local.links, local.routes = [], []
    local.openings = set(r.openings)
    # Four alternative exits read the same fixed die. Reuse the physical
    # clearance check only outside the one-hop halo of the local edits.
    if hasattr(r, "_unchanged_shelf"):
        def safe(p, *, support=False):
            if p in local.removed or p in local.changed or any(
                q in local.removed or q in local.changed for q in
                (move(p, d) for d in lvs.DIRECTIONS)
            ):
                return Routing._safe(local, p, support=support)
            return r._unchanged_shelf(p, support)

        local._safe = safe
    pin = dict(pad)
    local.pads = [pin if p is pad else p for p in r.pads]
    operation(local, pin)
    check(len(local.routes) == 1, "no complete terminal path")
    route, = local.routes
    check(route["old_contact"] == list(pad["contact"]), "different terminal in offer")
    old, terminal = tuple(pad["contact"]), tuple(pin["contact"])
    check(_material(r.b[old]) == _material(local.b[terminal]), "terminal material changed")
    check(r.changed.keys().isdisjoint(local.removed), "overwrote a completed escape")
    check(all(chunk(p) in r.tickets for p in local.changed), "new chunk at a terminal")
    if route["mode"] != "keep":
        check(
            all(
                sum(abs(a - b) for a, b in zip(terminal, p["contact"], strict=True)) >= 2
                for p in r.pads if p is not pad
            ),
            "touching exposed contacts",
        )
    if route["mode"] == "route":
        # A different-facing diode can already sit directly on the source.
        # Never introduce a branch entry that aliases the original Q socket.
        for name, point in list(local.branches.items()):
            register = r.layout["registers"][name]
            if point == register.get("feedback", register.get("q")):
                del local.branches[name]
    additions = {p: (row[3], row[5]) for p, row in local.changed.items()}
    removed = [(p, r.b[p]) for p in local.removed]
    extra = sum(_active(v) for v, _ in additions.values()) - sum(_active(v) for _, v in removed)
    seams = sum(_crossing(p, raw) for p, (raw, _) in additions.items())
    seams -= sum(_crossing(p, raw) for p, raw in removed)
    volume = len(additions) - len(removed)
    # First price real endpoint transport, then active parts and crossing risk.
    cost = (route["delta_rt"], extra, seams, volume)
    live = {p for p, (v, _) in additions.items() if not lvs.glass(_material(v))}
    live.add(terminal)
    opening = move(terminal, lvs.SIDE[pin["facing"]])
    claims = {*additions, *local.removed, terminal, opening}
    return Offer(route, pin, additions, local.removed, local.links, local.branches,
                 cost, frozenset(claims), frozenset(live))


def _apply(r, pad, bid):
    for p in sorted(bid.removals):
        r.remove(p)
    for p, (state, role) in bid.additions.items():
        r.add(p, state, role)
    check(not (bid.branches.keys() & r.branches.keys()), "two outputs rewrote one branch")
    r.branches.update(bid.branches)
    r.links.extend(bid.links)
    row = bid.route
    r.finish(pad, tuple(row["contact"]), tuple(row["socket"]), lvs.SIDE[row["facing"]],
             row["mode"], row["delay_rt"], row["points"], row["delay_rt"] - row["delta_rt"])
    r.routes[-1].update(row)
    pad.update(bid.pad)


def _collect(r, pad, builds, log):
    options = []
    for method, op in builds:
        try:
            bid = _draft(r, pad, op)
        except ValueError as exc:
            log.append(dict(method=method, status="REJECT", reason=str(exc)))
            continue
        options.append(bid)
        log.append(dict(method=method, status="OFFER", **bid.describe()))
    return sorted(options, key=lambda bid: bid.key)


def _input(r, pad, original, records, display_safe):
    attempts = []
    options = _collect(r, pad, (
        ("ordinary", lambda board, pin: original(board, pin)),
        ("lever", lambda board, pin: board._dense_drop(pin)),
        ("socket", lambda board, pin: board._socket_drop(pin)),
    ), attempts)
    if display_safe and "display" in r.layout:
        eligible = []
        for bid in options:
            outside = next((p for p in bid.additions if any(
                p[i] < r.low[i] or p[i] > r.high[i] for i in (0, 2)
            )), None)
            if outside:
                attempts.append(dict(status="REJECT", method="display", point=outside,
                                     reason="would hide an exposed panel face"))
            else:
                eligible.append(bid)
        options = eligible
    records.append(dict(contact=pad["contact"], kind=pad["kind"], offers=attempts,
                        selected=options[0].describe() if options else None))
    check(options, "no isolated control drop")
    _apply(r, pad, options[0])


def _output_options(r, pad, log):
    contact = tuple(pad["contact"])
    initial = lvs.SIDE[pad["facing"]]
    if contact[1] == r.y and contact[axis(initial)] == r.edge(initial):
        # The signed old terminal is already accessible with its proper load.
        return _collect(r, pad, (("retain", lambda b, p: b.output(p, initial)),), log)
    if r.layout.get("distributed_io"):
        point = pad["socket"]
        faces = sorted(DIRS, key=lambda d: (abs(r.edge(d) - point[axis(d)]), d != initial, d))
        return _collect(r, pad, (
            (FACES[d], lambda b, p, d=d: b.output(p, d)) for d in faces
        ), log)

    def builds():
        yield "lamp", lambda b, p: b.output(p, initial)
        # A private run of existing binary buffers can be shortened. A
        # branching conductor is its own immutable boundary.
        for tap in shelves._taps(r, pad):
            for face in DIRS:
                if not (lane := shelves._lane(r, pad, tap, face)):
                    continue

                def render(board, pin, lane=lane):
                    candidate = copy(lane)
                    candidate.pad = pin
                    shelves._apply(board, [candidate])

                yield "shelf-" + FACES[face], render

    return _collect(r, pad, builds(), log)


def _sum(a, b):
    return tuple(x + y for x, y in zip(a, b, strict=True))


def _indices(mask):
    while mask:
        bit = mask & -mask
        yield bit.bit_length() - 1
        mask ^= bit


def _assign(choices, *, budget):
    """Choose non-overlapping offers together, most constrained pin first.

    Physical block contacts and a one-block electrical clearance around
    new active routes are conflicts. Score ties use positional order only.
    The lower bound permits early exit when every preferred route fits.
    """
    offers, domains = [], []
    claims, live = defaultdict(int), defaultdict(int)
    kept = 0
    for options in choices:
        mask = 0
        for bid in options:
            bit = 1 << len(offers)
            mask |= bit
            offers.append(bid)
            if bid.route["mode"] == "keep":
                kept |= bit
            for p in bid.claims:
                claims[p] |= bit
            for p in bid.live:
                live[p] |= bit
        domains.append(mask)
    conflicts = []
    for bid in offers:
        mask = 0
        for p in bid.claims:
            mask |= claims[p]
        for p in bid.live:
            for d in lvs.DIRECTIONS:
                neighbors = live.get(move(p, d), 0)
                mask |= neighbors & ~kept if bid.route["mode"] == "keep" else neighbors
        conflicts.append(mask)
    empty = (0, 0, 0, 0)
    stack = [(tuple(range(len(domains))), 0, empty, ())]
    explored, best, assignment = 0, None, None
    while stack and explored < budget:
        pending, blocked, score, selected = stack.pop()
        explored += 1
        if not pending:
            if best is None or score < best:
                best, assignment = score, selected
            continue
        bound, rank, target = score, None, None
        for i in pending:
            remaining = domains[i] & ~blocked
            if not remaining:
                target = None
                break
            cheapest = offers[(remaining & -remaining).bit_length() - 1].cost
            bound = _sum(bound, cheapest)
            priority = remaining.bit_count(), -cheapest[0], i
            if rank is None or priority < rank:
                rank, target = priority, (i, remaining)
        if target is None or (best is not None and bound >= best):
            continue
        item, available = target
        rest = tuple(i for i in pending if i != item)
        for j in reversed(tuple(_indices(available))):
            stack.append((rest, blocked | conflicts[j], _sum(score, offers[j].cost),
                          (*selected, (item, j))))
    summary = dict(states=explored, limited=bool(stack), cost=best, offers=len(offers))
    if assignment is None:
        return None, summary
    return [offers[j] for _, j in sorted(assignment)], summary


def _replan(r, pending, choices, history):
    """Re-search occupied terminal lanes before reverting to the ordinary writer.

    Two independently shortest paths can cross even when a one-track detour
    exists. Try two deterministic reservation orders inside private overlays.
    The actual die is never partially changed by a failed ordering.
    """
    orders = []
    for sign in (1, -1):
        order = sorted(
            range(len(pending)),
            key=lambda i: (
                len(choices[i]),
                -choices[i][0].cost[0] if choices[i] else 0,
                tuple(sign * v for v in pending[i]["socket"]),
            ),
        )
        if order not in orders:
            orders.append(order)
    solutions = []
    for order in orders:
        trial = copy(r)
        trial.b = _Overlay(r.b)
        trial.changed, trial.removed = dict(r.changed), set(r.removed)
        trial.branches, trial.openings = dict(r.branches), set(r.openings)
        trial.links, trial.routes = [], []
        trial.pads = [dict(pad) for pad in r.pads]
        pins = {id(old): new for old, new in zip(r.pads, trial.pads, strict=True)}
        selected, score = [], (0, 0, 0, 0)
        entry = dict(order=order, steps=[])
        history.append(entry)
        if hasattr(trial, "_unchanged_shelf"):
            del trial._unchanged_shelf
        for i in order:
            pin = pins[id(pending[i])]
            log = []
            options = _output_options(trial, pin, log)
            entry["steps"].append(dict(index=i, offers=log))
            if not options:
                entry["status"] = "NO_ESCAPE"
                break
            bid = options[0]
            _apply(trial, pin, bid)
            score = _sum(score, bid.cost)
            selected.append((i, bid))
        else:
            entry.update(status="ROUTED", cost=score)
            solutions.append((score, selected))
    return min(solutions, key=lambda item: item[0])[1] if solutions else None


def _incumbent(r, pending):
    """Replay the released sequential writer into a private, fully routed overlay."""
    trial = copy(r)
    trial.b = _Overlay(r.b)
    trial.changed, trial.removed = dict(r.changed), set(r.removed)
    trial.branches, trial.openings = dict(r.branches), set(r.openings)
    trial.links, trial.routes = [], []
    trial.pads = [dict(pad) for pad in r.pads]
    pins = {id(old): new for old, new in zip(r.pads, trial.pads, strict=True)}
    counts = Counter(p["facing"] for p in r.layout["pads"] if p["kind"] != "output")
    selected = []
    for old in pending:
        pin = pins[id(old)]
        facing = pin["facing"]
        if counts and r.layout.get("distributed_io"):
            facing = min(counts, key=lambda f: (-counts[f], f))
        direction = lvs.SIDE[facing]
        bid = _draft(trial, pin, lambda b, p, d=direction: b.output(p, d))
        _apply(trial, pin, bid)
        selected.append(bid)
    return selected


def _guarded(r, pads, candidates, summary):
    """Keep a working plan at all times. No individual terminal may get slower."""
    selected = _incumbent(r, pads)
    limit = [bid.cost for bid in selected]
    claims, halo = Counter(), Counter()

    def mark(bid, amount):
        for p in bid.claims:
            claims[p] += amount
        for p in bid.live:
            for d in lvs.DIRECTIONS:
                halo[move(p, d)] += amount

    for bid in selected:
        mark(bid, 1)
    gains = [
        (options[0].cost[0] - selected[i].cost[0], tuple(pads[i]["socket"]), i)
        for i, options in enumerate(candidates) if options
    ]
    replacements = []
    for order in (sorted(gains), sorted(gains, reverse=True)):
        for _, _, i in order:
            prior = selected[i]
            mark(prior, -1)
            for bid in candidates[i]:
                if bid.cost >= prior.cost:
                    break
                if bid.cost[1] > prior.cost[1] or bid.cost[2] > limit[i][2]:
                    continue
                if any(claims[p] for p in bid.claims) or any(halo[p] for p in bid.live):
                    continue
                selected[i] = bid
                replacements.append(dict(index=i, old=prior.describe(), new=bid.describe()))
                break
            mark(selected[i], 1)
    check(all(bid.cost[0] <= limit[i][0] for i, bid in enumerate(selected)),
          "late package escape")
    summary.update(status="GUARDED", replacements=replacements, original=limit)
    return selected


def _outputs(r, pads, original, records, budget, guard):
    pending = sorted(original(r, pads), key=lambda p: (tuple(p["socket"]), tuple(p["contact"])))
    if not pending:
        return []
    log = []
    candidates = []
    @lru_cache(maxsize=100_000)
    def frozen(p, support):
        return Routing._safe(r, p, support=support)

    r._unchanged_shelf = frozen
    try:
        for pad in pending:
            trials = []
            candidates.append(_output_options(r, pad, trials))
            log.append(dict(contact=pad["contact"], offers=trials))
    finally:
        del r._unchanged_shelf
        frozen.cache_clear()
    if guard:
        summary = {}
        records.append(dict(kind="outputs", pads=log, search=summary))
        try:
            solution = _guarded(r, pending, candidates, summary)
        except ValueError as error:
            summary.update(status="INCUMBENT_UNAVAILABLE", reason=str(error))
            return pending
    else:
        solution, summary = _assign(candidates, budget=budget)
        records.append(dict(kind="outputs", pads=log, search=summary))
    if solution is None:
        summary["detours"] = []
        ordered = _replan(r, pending, candidates, summary["detours"])
        if ordered is None:
            summary["status"] = "NO_DISJOINT_PLAN"
            return pending
        summary["status"] = "DETOUR"
        for i, selected in ordered:
            log[i].update(selected=selected.describe(), choices=len(candidates[i]))
            _apply(r, pending[i], selected)
        return []
    summary.setdefault("status", "SELECTED")
    for pad, options, selected, note in zip(pending, candidates, solution, log, strict=True):
        note.update(selected=selected.describe(), choices=len(options))
        _apply(r, pad, selected)
    return []


@contextmanager
def policy(*, exits=True, controls=False, sparse=False, guard=False, display_safe=False, budget=4096):
    """Install an in-process experimental writer only for the enclosed call."""
    check(type(budget) is int and 1 <= budget <= 100_000, "invalid assignment budget")
    records = []
    drop, route, frame = Routing.drop, shelves.route, io_package._frame

    def first(board, pad, *, trim=None):
        if trim is not None or pad["contact"][1] == board.y:
            return drop(board, pad, trim=trim)
        return _input(board, pad, drop, records, display_safe)

    def wire(board, pads):
        return _outputs(board, pads, route, records, budget, guard)

    def beams(board, *, marked=False, cells=()):
        return frame(board, marked=True, cells=cells)

    with ExitStack() as stack:
        if exits:
            stack.enter_context(patch.object(shelves, "route", wire))
        if controls:
            stack.enter_context(patch.object(Routing, "drop", first))
        if sparse:
            stack.enter_context(patch.object(io_package, "_frame", beams))
        yield records


def package(layout, **options):
    with policy(**options) as records:
        result = io_package.package(layout)
    return result, records
