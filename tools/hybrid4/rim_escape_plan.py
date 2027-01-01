"""Choose interacting escape paths together. Control and frame writers are untouched."""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from copy import copy
from unittest.mock import patch

from rededa import lvs
from rededa.pnr import io_package, io_package_shelf
from rededa.pnr.io_package_route import METAL, axis, check, move

from . import pad_alternatives as alt
from .rim_escape_paths import Choice, offers, rim

DEFAULT = dict(budget=1200, variants=6, assignments=30000)
_ZERO = (0, 0, 0, 0, 0)


def _plus(a, b):
    return tuple(x + y for x, y in zip(a, b, strict=True))


def _insulated_side(bid, p, direction):
    """A transverse side on a passive solid or an aligned one-way repeater.

    Two such sides can meet without a facing diode, a clock side input
    or a vertical attachment. Perpendicular outputs and torches still need
    the full halo. The independent post-route electrical audit is mandatory.
    """
    if direction[1] or p not in bid.additions:
        return False
    raw = bid.additions[p][0]
    if raw == METAL:
        return True
    d = alt._electrode(raw)
    return raw.startswith("repeater[") and d is not None and axis(d) != axis(direction)


def _assign(choices, *, budget, parallel=False):
    """A feasible upper bound survives a limited search or an empty domain.

    Incumbent/incumbent adjacency was already independently checked in the
    ordinary assembly. Only transverse aligned DC tracks can share a side.
    Conflicting two- and three-way moves can therefore be evaluated atomically.
    """
    original, domain, options = [], [], []
    claims, adjacent, insulated = defaultdict(int), defaultdict(int), defaultdict(int)
    old = 0
    for group in choices:
        mask, first = 0, []
        for candidate in sorted(group, key=lambda c: c.key):
            j = len(options)
            bit = 1 << j
            options.append(candidate)
            if candidate.original:
                old |= bit
                first.append(j)
            mask |= bit
            for p in candidate.bid.claims:
                claims[p] |= bit
            for p in candidate.bid.live:
                adjacent[p] |= bit
                if parallel:
                    for d in ((1, 0, 0), (0, 0, 1)):
                        if _insulated_side(candidate.bid, p, d):
                            insulated[p, axis(d)] |= bit
        check(len(first) == 1, "each terminal requires one physical incumbent")
        original.extend(first)
        domain.append(mask)
    conflicts = []
    for item in options:
        mask = 0
        for p in item.bid.claims:
            mask |= claims[p]
        for p in item.bid.live:
            for d in lvs.DIRECTIONS:
                q = move(p, d)
                others = adjacent.get(q, 0)
                if parallel and others and _insulated_side(item.bid, p, d):
                    others &= ~insulated.get((q, axis(d)), 0)
                mask |= others
        conflicts.append(mask & ~old if item.original else mask)
    # All choices are sorted in cost order. A sum of their smallest
    # still-available lexicographic costs is a valid optimistic lower bound.
    best = _ZERO
    for j in original:
        best = _plus(best, options[j].rank)
    initial = best
    selected = list(enumerate(original))
    stack = [(tuple(range(len(domain))), 0, _ZERO, ())]
    states = 0
    while stack and states < budget:
        pending, blocked, score, taken = stack.pop()
        states += 1
        if not pending:
            if score < best:
                best, selected = score, taken
            continue
        bound, priority, target = score, None, None
        for i in pending:
            available = domain[i] & ~blocked
            if not available:
                target = None
                break
            first = options[(available & -available).bit_length() - 1].rank
            bound = _plus(bound, first)
            rank = available.bit_count(), first[0] - options[original[i]].rank[0], i
            if priority is None or rank < priority:
                priority, target = rank, (i, available)
        if target is None or bound >= best:
            continue
        i, available = target
        rest = tuple(k for k in pending if k != i)
        for j in reversed(tuple(alt._indices(available))):
            stack.append(
                (rest, blocked | conflicts[j], _plus(score, options[j].rank), (*taken, (i, j)))
            )
    return [options[j] for _, j in sorted(selected)], dict(
        states=states,
        limited=bool(stack),
        options=len(options),
        incumbent=initial,
        selected=best,
        order=["active", "crossings", "functional_blocks", "delta_rt", "substitutions"],
    )


def _install(r, pad, choice):
    d = lvs.SIDE[choice.bid.pad["facing"]]
    with rim(r, d):
        alt._apply(r, pad, choice.bid)


def _incumbent(r, pads, rows, *, legacy=False):
    """Replay the actual successful baseline order, including a turned suffix."""
    trial = copy(r)
    trial.b = alt._Overlay(r.b)
    trial.changed, trial.removed = dict(r.changed), set(r.removed)
    trial.branches, trial.openings = dict(r.branches), set(r.openings)
    trial.links, trial.routes = [], []
    trial.pads = [dict(pad) for pad in r.pads]
    pins = {tuple(pad["contact"]): pad for pad in trial.pads if pad["kind"] == "output"}
    check(len(pins) == len(pads) == len(rows), "changed output count")
    assignments = {}
    for row in rows:
        origin = tuple(row["old_contact"])
        pin = pins.pop(origin)
        d = lvs.SIDE[row["facing"]]
        # The stock writer permits neighbouring, parallel contacts. Its
        # exact signed row must remain available even when a stricter
        # one-block *new-candidate* separation rule would discard it.
        # Only this reconstruction has a singleton clearance list. All
        # installed contacts, devices and openings remain in the overlay.
        if not legacy:
            trial.pads = [pin]
        bid = alt._draft(trial, pin, lambda board, p, d=d: board.output(p, d))
        check(bid.route == row, "released output order or private trace changed")
        choice = Choice(bid, "original")
        _install(trial, pin, choice)
        assignments[origin] = choice
    return assignments


def _wire(r, pads, routes, history, *, budget, variants, assignments, legacy, extended):
    check(r.layout.get("distributed_io") and pads, "expected a distributed output bank")
    rows = [row for row in routes if row["kind"] == "output"]
    check(
        [row for row in routes if row["kind"] != "output"] == r.routes,
        "control tree differs from stock writer",
    )
    originals = _incumbent(r, pads, rows, legacy=legacy)
    ordered = sorted(pads, key=lambda p: (tuple(p["socket"]), tuple(p["contact"])))
    notes = history["ports"]
    choices = []
    for pad in ordered:
        prior = originals[tuple(pad["contact"])]
        record = dict(old=prior.describe(), searches=[])
        notes.append(record)
        choices.append(
            offers(
                r,
                pad,
                prior,
                record["searches"],
                budget=budget,
                variants=variants,
                extended=extended,
            )
        )
    selected, history["search"] = _assign(choices, budget=assignments, parallel=extended)
    plan = {}
    for pad, choice, note in zip(ordered, selected, notes, strict=True):
        origin = tuple(pad["contact"])
        check(
            all(
                v <= bound
                for v, bound in zip(choice.bid.cost, originals[origin].bid.cost, strict=True)
            ),
            "changed per-port limit",
        )
        note["selected"] = choice.describe()
        plan[origin] = (pad, choice)
    # Apply in released order. This also preserves serialization and branch
    # metadata when the search elects to leave every old leg in place.
    for row in rows:
        _install(r, *plan[tuple(row["old_contact"])])
    return []


@contextmanager
def policy(routes=None, *, legacy=False, extended=True, **settings):
    """An opt-in, process-local hook. No changes to the production writer."""
    params = dict(DEFAULT, **settings)
    check(
        params.keys() == DEFAULT.keys()
        and all(type(x) is int and x > 0 for x in params.values())
        and params["budget"] <= 100000
        and params["variants"] <= 64
        and params["assignments"] <= 1000000,
        "invalid search limits",
    )
    history = dict(settings=params, ports=[])
    stock = io_package_shelf.route

    def route(board, pads):
        try:
            if routes is None:
                with patch.object(io_package_shelf, "route", stock):
                    anchor = io_package.package(board.layout)["io_package"]["routes"]
            else:
                anchor = routes
            check(not history["ports"], "multiple package builds inside one policy")
            return _wire(board, pads, anchor, history, legacy=legacy, extended=extended, **params)
        except (ValueError, KeyError, AssertionError) as exc:
            # The stock writer catches ValueError to try a different bank suffix.
            # An invalid experimental plan must not silently retry or fall back.
            raise RuntimeError("invalid egress proposal: " + str(exc)) from exc

    with patch.object(io_package_shelf, "route", route):
        yield history


def package(bare, **settings):
    """Convenience for an independent small fixture or a one-off fresh build."""
    with policy(**settings) as events:
        board = io_package.package(bare)
    check("search" in events, "no distributed egress was examined")
    return board, events
