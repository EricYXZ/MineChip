"""Re-space physical row pairs and translate an isolated equal-time clock leg."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import patch

from rededa.pnr import forest, near_bank
from rededa.verify import lvs

from . import address_capture, short_bank
from .short_bank_proof import check


def spacing(e, old, info, prototype):
    """Recover protected vertical apertures through the actual candidate deck."""
    ox, oy, oz = info["offset"]
    locations = {tuple(a+b for a, b in zip(row[:3], info["offset"], strict=True))
                 for row in old["blocks"]}
    low = oy + prototype.base
    left = ox + min(q[0] for q in prototype.inputs.values())
    right = ox + max(q[0] for q in prototype.inputs.values())
    blocked = set()
    depth = max(row[2] for row in old["blocks"])
    for x in range(left, right+1):
        if not (x-ox) % 2:
            continue
        for z in range(oz+short_bank.FIRST, oz + depth + 1, 2):
            if any((x, y, z) not in locations and e.kind((x, y, z)) in (
                "observer", "redstone_torch", lvs.WALL,
            ) for y in range(low - 4, low + 7)):
                blocked.add(z-oz)
    return sorted(blocked)


def pairs(rows, blocked):
    """Both members launch from one midpoint. Preserve positive Z parity."""
    n = len(rows)
    start = short_bank.FIRST
    result = []
    while len(result) < n:
        if start in blocked or start+2 in blocked:
            start += 2
        else:
            result.extend((start, start+2))
            start += 4
    return tuple(result[:n])


def build(source, steps, limits):
    """Emit actual longer bitlines and let the standard clock planner re-price them."""
    base = source.spec
    check(len(steps) == len(base.rows) and steps[0] == short_bank.FIRST
          and all(y > x and not (y-x) % 2 for x, y in zip(steps, steps[1:]))
          and all(steps[i]+2 == steps[i+1] for i in range(0, len(steps)-1, 2)),
          "invalid staggered row assignment")
    leaves = tuple(steps[i]+1 for i in range(0, len(steps), 2))
    tree = near_bank._short_pulse(forest.plan(leaves))
    # No global placement change persists after construction. The actual
    # contacts, storage and every routed voxel are frozen on the master.
    with patch.object(short_bank, "_z", steps.__getitem__):
        native = short_bank.Array(replace(base, words=tree), shared=True, share_data=True)
        guarded = address_capture.build(native, limits)
    return native, guarded


def relocate(e, occupied, loads):
    """Re-use a pair of real rising inverters before an unbranched Z line."""
    horizontal = [q for q in occupied if e.kind(q) == "repeater" and q in e.clocks]
    for p in occupied:
        if lvs.conductor(e.kind(p)):
            horizontal.extend(q for q in e.driven[p] if e.kind(q) == "repeater" and q in e.clocks)
    check(bool(horizontal), "no recoverable clock gallery at the collision")
    start = min(horizontal)
    x, y, _ = start
    north = lvs.SIDE["north"]
    check(e.dirs[start] == north, "the available clock leg has a different orientation")
    while True:
        prev, = e.pin(start)
        if e.kind(prev) != "repeater" or e.dirs[prev] != north or prev[0:2] != (x, y):
            break
        start = prev
    initial = lvs.shift(start, north)
    source, = e.driven[initial]
    check(lvs.conductor(e.kind(initial)) and source in e.clocks,
          "no unambiguous clock take-off")
    current, chain = source, []
    drivers = set()
    route = set()
    while True:
        only, = loads[current]
        if e.kind(only) != "repeater":
            break
        check(only[:2] == (x, y) and e.dirs[only] == north and e.pin(only) == (current,)
              and only not in e.locks and only in e.clocks, "non-unary clock prefix")
        end = lvs.shift(only, north, -1)
        seat = lvs.shift(only, lvs.DOWN)
        check(lvs.glass(e.kind(seat)), "clock lead rests on a non-private support")
        route.update((only, seat))
        if lvs.conductor(e.kind(end)):
            check(e.driven[end] == [only], "clock segment has multiple sources")
            route.add(end)
        chain.append(only)
        drivers.add(only)
        current = only
    for j in range(2):
        q, = loads[current]
        check(e.kind(q) == "redstone_wall_torch" and e.pin(q) == (current,)
              and e.dirs[q] == north and q == lvs.shift(end, north, -1),
              "clock return is not a private pair of turns")
        end = lvs.shift(q, lvs.UP)
        check(lvs.conductor(e.kind(end)) and e.driven[end] == [q],
              "clock turn is not electrically independent")
        route.update((q, end))
        chain.append(q)
        drivers.add(q)
        current = q
    old = set(route)
    moved = {lvs.shift(q, lvs.UP, 4): e.b[q] for q in route}
    for j in range(2):
        q, = loads[current]
        check(e.kind(q) == "redstone_torch" and e.pin(q) == (current,)
              and q == lvs.shift(end, lvs.UP), "not a vertical positive clock restoration")
        end = lvs.shift(q, lvs.UP)
        check(lvs.conductor(e.kind(end)) and e.driven[end] == [q], "shorted clock restoration")
        old.update((q, end))
        moved[lvs.shift(initial, lvs.UP, 2*j+1)] = e.b[q]
        moved[lvs.shift(initial, lvs.UP, 2*j+2)] = e.b[end]
        chain.append(q)
        drivers.add(q)
        current = q
    check(set(occupied) <= old and moved[end] == e.b[end]
          and not ((moved.keys()-old) & e.b.keys()), "lifted clock touches a protected load or rail")
    check(len(chain) == len(drivers), "cycle in service tray")
    return old, moved, dict(
        start=initial, end=end, upstream=source, former_driver=current,
        delay_rt=sum(e.delay[p] for p in chain), old_steps=chain, old_cells=sorted(old),
        new_cells=sorted(moved),
    )


def restore_braces(e, blocks):
    """Preserve each prior tall pair and complete new physical glass side-pairs.

    Only an empty arm can receive a new passive brace. This is checked
    across the whole board again by the ordinary independent wall reader.
    No actuator, endpoint, electrical component or existing support moves.
    """
    from rededa.pnr import wallgrid

    added, marked = set(), set()
    pending = sorted(e.wall_uses)
    while pending:
        p = pending.pop()
        check(lvs.parse(blocks[p])[0] == lvs.WALL, "a service path consumed a live wall")
        props = lvs.parse(blocks[p])[1]
        for _, sides in wallgrid.PAIRS:
            loc = [lvs.shift(p, lvs.SIDE[side]) for side in sides]
            kinds = [lvs.parse(blocks.get(q, "air"))[0] for q in loc]
            if any(kind == lvs.TRAP for kind in kinds):
                continue
            arms = [props.get(side, "none") in ("low", "tall") for side in sides]
            real = [lvs.conductor(k) or lvs.glass(k) for k in kinds]
            if arms == real or not (any(arms) or any(real)):
                continue
            for side, q, kind, supported, formed in zip(sides, loc, kinds, real, arms, strict=True):
                if not supported:
                    check(kind == "air", f"no space for the original wall arm at {q}")
                    blocks[q] = wallgrid.BRACE
                    added.add(q)
                    for d in lvs.SIDE.values():
                        neighbor = lvs.shift(q, d)
                        if neighbor != p and neighbor in e.wall_uses:
                            pending.append(neighbor)
                if not formed:
                    key = side + "=none"
                    if key in blocks[p]:
                        blocks[p] = blocks[p].replace(key, side + "=low")
                    else:
                        check(blocks[p].endswith("]"), "unrecognized wall encoding")
                        blocks[p] = blocks[p][:-1] + "," + side + "=low]"
                    marked.add(p)
    return added, marked
