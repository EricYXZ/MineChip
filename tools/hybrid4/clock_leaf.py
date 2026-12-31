"""Offline equal-phase experiment on the two real side locks of a compact FF.

The dual-rail path, the latch locations, the actual Q return and the data
path are left in place. Only a private inverting arm can change. The new
subtractor reads an isolated, physically powered full-scale reference.
Its output needs a block entity, so fewer neighbour notifications alone
never establish a speedup.

This module does not alter the compiler or extend its accepted clock set.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from rededa.verify import lvs
from rededa.verify.cycle_activity import _CALLS


def require(ok, at, reason):
    lvs.expect(ok, "LEAF.PHASE", at, reason)


def _neg(d):
    return tuple(-x for x in d)


def _name(d):
    return next(k for k, v in lvs.SIDE.items() if d == v)


@dataclass(frozen=True)
class Leaf:
    """One full-swing electrode and the actual two clock receivers."""

    master: tuple
    slave: tuple
    axis: tuple
    back: tuple
    trunk: tuple
    common: bool

    def at(self, x, y, z):
        q = lvs.shift(self.master, self.axis, x)
        return lvs.shift(lvs.shift(q, self.back, z), lvs.UP, y)

    @property
    def locks(self):
        return self.at(0, 0, 1), self.at(2, 0, 1)

    @property
    def depth(self):
        return 3 if self.common else 2

    @property
    def compare(self):
        return self.at(2, 0, self.depth)

    @property
    def side(self):
        return self.at(1, 0, self.depth)

    @property
    def reference(self):
        return self.at(2, -1, self.depth + 1)


def locate(e, master, slave):
    """Recover a leaf from electrical direction and sources, without role labels."""
    ml, sl = e.locks[master], e.locks[slave]
    axis, back = _neg(e.dirs[master]), e.dirs[ml]
    require(
        lvs.shift(master, axis, 2) == slave
        and e.dirs[slave] == e.dirs[master]
        and e.dirs[sl] == back
        and lvs.shift(master, back) == ml
        and lvs.shift(slave, back) == sl
        and ml not in e.locks and sl not in e.locks,
        master, "storage orientation or lock placement differs",
    )
    common = e.kind(lvs.shift(ml, back)) == "repeater"
    junction = lvs.shift(ml, back, 2 if common else 1)
    if not common:
        junction = lvs.shift(junction, lvs.DOWN, 2)
    require(
        lvs.conductor(e.kind(junction))
        and e.kind(junction) not in (lvs.LAMP, lvs.TIE)
        and len(e.driven[junction]) == 1,
        junction, "clock entry must be one restored electrode",
    )
    return Leaf(master, slave, axis, back, e.driven[junction][0], common)


def _pure(e, p, kind, sources, delay, counts=None):
    require(
        e.kind(p) == kind and p not in e.locks and e.delay[p] == delay
        and e.inputs_by_device[p] == sources
        and (counts is None or counts[p] == 1),
        p, "unrecognized, branched or mistimed phase leg",
    )


def _initial(e, leaf, counts):
    """Check the old lamp-free splitter, including the two isolated lock diodes."""
    a = leaf.at
    ml, sl = leaf.locks
    if leaf.common:
        _pure(e, a(0, 0, 2), "repeater", (leaf.trunk,), 1)
        _pure(e, a(1, 0, 3), "repeater", (leaf.trunk,), 1, counts)
        _pure(e, a(2, 0, 2), "redstone_wall_torch", (a(1, 0, 3),), 1, counts)
        _pure(e, ml, "repeater", (a(0, 0, 2),), 3)
        _pure(e, sl, "repeater", (a(2, 0, 2),), 2)
    else:
        _pure(e, a(0, -1, 2), "redstone_torch", (leaf.trunk,), 1)
        _pure(e, a(1, -2, 2), "redstone_wall_torch", (leaf.trunk,), 1, counts)
        _pure(e, a(2, -1, 2), "redstone_wall_torch", (a(1, -2, 2),), 1, counts)
        _pure(e, ml, "repeater", (a(0, -1, 2),), 4)
        _pure(e, sl, "repeater", (a(2, -1, 2),), 3)
    require(
        e.kind(leaf.compare) not in (lvs.TIE, lvs.LAMP)
        and lvs.conductor(e.kind(leaf.compare)),
        leaf.compare, "missing old passive junction",
    )


def propose(e, leaf, counts):
    """Produce real block edits, with no idealized supply or shortcut wire."""
    _initial(e, leaf, counts)
    at, ref, cmp = leaf.at, leaf.reference, leaf.compare
    bed = lvs.shift(cmp, lvs.DOWN)
    seat = lvs.shift(ref, lvs.DOWN)
    rear = lvs.shift(ref, lvs.UP)
    require(
        e.kind(ref) == e.kind(seat) == e.kind(rear) == "air" and not e.driven.get(seat)
        and not e.driven.get(ref) and not e.driven.get(rear),
        ref, "constant-reference slot is occupied",
    )
    # A high torch powers above and to the sides. Reject all new connections,
    # including proximity to a mechanism reached through a powered conductor.
    for d in lvs.DIRECTIONS:
        q = lvs.shift(ref, d)
        if q == cmp:
            continue
        kind = e.kind(q)
        require(
            kind not in (lvs.LAMP, lvs.TRAP, lvs.BULB, lvs.RAIL, lvs.WALL)
            and not (d == lvs.UP and lvs.conductor(kind))
            and not (kind == "observer" and lvs.shift(q, e.facing(q)) == ref)
            and not (kind in lvs.DIODES and lvs.shift(q, e.dirs[q]) == ref),
            ref, "the full-scale reference could reach an unrelated load",
        )
    changes = {
        ref: "redstone_torch",
        rear: "cyan_concrete",
        seat: lvs.TIE,
        cmp: f"comparator[mode=subtract,facing={_name(leaf.back)}]",
    }
    if leaf.common:
        require(e.kind(bed) == "air" or lvs.glass(e.kind(bed))
                or lvs.conductor(e.kind(bed)), bed, "no subtractor support")
        if e.kind(bed) == "air":
            changes[bed] = "glass"
        changes[at(2, 0, 2)] = e.b[cmp]
    else:
        require(e.kind(leaf.side) == "air", leaf.side, "new clock arm crosses a route")
        changes[at(1, -2, 2)] = None
        changes[at(1, -1, 2)] = "glass"
        changes[bed] = "glass"
        changes[leaf.side] = f"repeater[facing={_name(_neg(leaf.axis))},delay=1]"
        changes[leaf.locks[1]] = f"repeater[facing={_name(leaf.back)},delay=2]"
    return changes


def transfer(e, leaf, *, endpoints=None):
    """Prove transport from a free two-level electrode to both real locks.

    Derive full amplitudes for both polarities. Each nonconstant gate is fed
    by exactly one moving input, so every edge induces one monotone response
    in each leg. A subtractor must be true subtraction from an isolated fixed
    torch. In particular a bare wire cannot claim a complementary phase.
    """
    found = {leaf.trunk: (0, (0, 15))}
    moving = Counter()
    path = set()

    def visit(q):
        if q in found:
            return found[q]
        require(q not in path and q not in e.locks, q, "cycle or hidden side lock")
        path.add(q)
        k = e.kind(q)
        if k == lvs.TIE:
            require(not e.driven.get(q), q, "driven zero under clock reference")
            found[q] = (0, (0, 0))
            return found[q]
        sources = e.inputs_by_device[q]
        if k == "comparator":
            require(
                q in e.subtract and q == leaf.compare and e.subtract[q] == leaf.side
                and sources == (leaf.reference, leaf.side)
                and e.kind(leaf.reference) == "redstone_torch"
                and e.inputs_by_device[leaf.reference] == (lvs.shift(leaf.reference, lvs.DOWN),)
                and e.kind(lvs.shift(leaf.reference, lvs.DOWN)) == lvs.TIE,
                q, "not an independently powered clock inverter",
            )
            _, ref = visit(sources[0])
            dt, side = visit(sources[1])
            require(ref == (15, 15), q, "reference drops under load")
            levels = tuple(max(0, x - y) for x, y in zip(ref, side, strict=True))
            tag = "subtract"
        else:
            require(k in lvs.TORCH | {"repeater"} and len(sources) == 1, q,
                    "not an isolated one-input clock contact")
            dt, levels = visit(sources[0])
            tag = "repeater"
            if k in lvs.TORCH:
                tag = "torch"
                levels = tuple(0 if x else 15 for x in levels)
        if levels[0] != levels[1]:
            require(set(levels) == {0, 15}, q, "partial-swing lock path")
            moving[tag] += 1
        elif q != leaf.reference:
            raise lvs.RuleError("LEAF.PHASE", q, "unexpected dead clock branch")
        path.remove(q)
        found[q] = dt + e.delay[q], levels
        return found[q]

    arms = tuple(visit(p) for p in (leaf.locks if endpoints is None else endpoints))
    expected = ((4, (0, 15)), (4, (15, 0))) if leaf.common else (
        (5, (15, 0)), (5, (0, 15))
    )
    require(arms == expected, leaf.master, "mismatched master/slave arrival or polarity")
    # Each side driver switches the LOCKED state of one physically separate
    # data repeater. LIT and POWERED on the fixed reference never change.
    calls = 2 * (sum(_CALLS[k] * n for k, n in moving.items()) + 2 * _CALLS["repeater"])
    return dict(
        levels=arms,
        clocks=dict(sorted(moving.items())),
        calls=calls,
        changes=2 * (sum(moving.values()) + 2),
        probes={p: value for p, (_, value) in found.items()},
    )
