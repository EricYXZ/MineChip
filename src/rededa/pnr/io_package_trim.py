"""Reclaim wholly peripheral chunks without moving the routed circuit.

Only straight, private input stubs and the positive lift of an exposed
register tap qualify. The independent package audit must trace both the old
and new routes and compare the graphs modulo transparent relay stages.
"""

from __future__ import annotations

from dataclasses import dataclass

from .. import lvs
from .io_package_route import FACES, GLASS, METAL, _diode as repeater, _material, axis, check, chunk, move, reverse


@dataclass
class Intake:
    receiver: tuple
    reader: tuple
    destination: tuple
    removed: list
    delay: int
    face: tuple | None = None


@dataclass
class Outlet:
    root: tuple
    removed: list
    delay: int
    vertical: int
    lateral: int
    run: int


def _loads(blocks, p):
    """All immediate electrical pickups of a solid, independent of route tags."""
    result = set()
    for d in lvs.DIRECTIONS:
        q = move(p, d)
        kind, attrs = lvs.parse(blocks.get(q, "air"))
        face = lvs.FACING.get(attrs.get("facing", "north"))
        if (kind in lvs.DIODES and face == reverse(d)
                or kind == "redstone_torch" and d == lvs.UP
                or kind == "redstone_wall_torch" and face == d
                or kind in (lvs.LAMP, lvs.TRAP, lvs.BULB, lvs.RAIL)):
            result.add(q)
    return result


def _diode(blocks, p, facing):
    kind, attrs = lvs.parse(blocks.get(p, "air"))
    return (kind == "repeater" and attrs.get("facing", "north") == FACES[facing]
            and attrs.get("locked", "false") == "false" and attrs.get("delay", "1") == "1"
            and lvs.glass(_material(blocks.get(move(p, lvs.DOWN), "air"))))


def _input(r, pad, rim):
    old = tuple(pad["contact"])
    normal = lvs.SIDE[pad["facing"]]
    span = abs(rim - old[axis(normal)]) + 2
    # Look for the physical conductor which will feed the new read head.
    # An even span enters a repeater instead, requiring a different cut.
    if span < 3 or span % 2 != 1 or tuple(pad["socket"]) != move(old, normal, -1):
        return None
    gone = [old]
    delay = 0
    for i in range(1, span + 1, 2):
        p = move(old, normal, -i)
        q = move(p, normal, -1)
        if (not lvs.conductor(_material(r.b.get(p, "air"))) or _loads(r.b, p) != {q}
                or not _diode(r.b, q, normal)):
            return None
        gone.extend((p, q))
        if i < span:
            gone.append(move(q, lvs.DOWN))
        delay += 1
    end = move(q, normal, -1)
    if not lvs.conductor(_material(r.b.get(end, "air"))):
        return None
    return Intake(p, q, end, gone, delay)


def _output(r, pad, rim, height, slaves):
    normal = lvs.SIDE[pad["facing"]]
    old = tuple(pad["contact"])
    if (tuple(pad["socket"]) != old or _material(r.b[old]) != lvs.LAMP
            or old[1] <= height):
        return None
    gone = [old]
    q = move(old, normal, -1)
    downstream = old
    delay = 0
    while True:
        if _diode(r.b, q, reverse(normal)):
            gone.extend((q, move(q, lvs.DOWN)))
            delay += 1
        elif (lvs.conductor(_material(r.b.get(q, "air")))
              and _loads(r.b, q) == {downstream}):
            gone.append(q)
            if _material(r.b.get(move(q, lvs.DOWN), "air")) == "redstone_torch":
                break
        else:
            return None
        downstream, q = q, move(q, normal, -1)
    while True:
        torch = move(q, lvs.DOWN)
        p = move(torch, lvs.DOWN)
        if (_material(r.b.get(torch, "air")) != "redstone_torch"
                or not lvs.conductor(_material(r.b.get(p, "air")))):
            return None
        gone.append(torch)
        delay += 1
        if move(p, normal, -2) in slaves and _diode(r.b, move(p, normal, -1), reverse(normal)):
            break
        if _loads(r.b, p) != {torch}:
            return None
        gone.append(p)
        q = p
    # At least one standing torch immediately above Q keeps the existing
    # register feedback cut. All following changes are in its private lift.
    span = (rim - p[axis(normal)]) * normal[axis(normal)] - 1
    choices = []
    for lateral in range(span + 1):
        rise = height - p[1] - lateral
        run = span - lateral
        if rise < 2 or rise % 2 or (rise // 2 + lateral) % 2 or run == 1:
            continue
        rt = rise // 2 + lateral + (run + 1) // 2
        if rt < delay:
            choices.append((rt, lateral, rise // 2, run))
    if choices:
        _, lateral, vertical, run = min(choices)
        return Outlet(p, gone, delay, vertical, lateral, run)
    return None


def _near_face(r, pad, original, low, high):
    """A long straight stub can turn onto the adjacent exposed face.

    Test every real two-cell stage up to the first branch or unsupported
    bed. A direct side launch needs either the edge itself or four cells
    of separation. The returned cut still ends on the old readout axis.
    """
    normal = lvs.SIDE[pad["facing"]]
    dim = axis(normal)
    cross = 2 - dim
    edge = original.receiver[cross]
    if min(edge - low[cross], high[cross] - edge) not in (0, 4):
        return original
    best = original
    p = move(original.receiver, normal, -2)
    while low[dim] + 2 <= p[dim] <= high[dim] - 2:
        trial = _input(r, pad, p[dim] + 2 * normal[dim])
        if not trial:
            break
        if all((p[0], y, p[2]) not in r.b for y in range(p[1] + 1, high[1] + 1)):
            best = trial
        p = move(p, normal, -2)
    return best


def _couple(r, inputs, low, high):
    """Pair two independent four-pitch intakes behind their closest side.

    The receivers return to two existing strong conductors from opposite
    sides. The shafts share passive supports only. Both switches directly
    power their own door from above, eliminating the pair of launchers.
    """
    paired = set()
    for i, (left, a) in enumerate(inputs):
        if i in paired:
            continue
        old = tuple(left["contact"])
        normal = lvs.SIDE[left["facing"]]
        dim = axis(normal)
        cross = 2 - dim
        for j in range(i + 1, len(inputs)):
            right, b = inputs[j]
            other = tuple(right["contact"])
            if (j in paired or left["facing"] != right["facing"]
                    or (old[dim], old[1]) != (other[dim], other[1])
                    or abs(old[cross] - other[cross]) != 4):
                continue
            mid = (old[cross] + other[cross]) // 2
            edge = min((low[cross], high[cross]), key=lambda x: abs(mid - x))
            if abs(edge - mid) != 2:
                continue
            face = tuple((edge - mid) // 2 if k == cross else 0 for k in range(3))
            # Put the slower original branch nearest its first consumer.
            offsets = [abs(s.destination[dim] - old[dim]) for s in (a, b)]
            positions = (min(offsets[0], offsets[1] + 2), min(offsets[1], offsets[0] + 2))
            if abs(positions[0] - positions[1]) != 2:
                continue
            chosen = []
            for pad, offset in zip((left, right), positions, strict=True):
                target = old[dim] - normal[dim] * offset
                spec = _input(r, pad, target + 4 * normal[dim])
                if spec is None:
                    break
                end = spec.destination
                step = tuple((end[cross] - mid) // 2 if k == cross else 0 for k in range(3))
                sensor = move(end, step, -2)
                reader = move(end, step, -1)
                if not r.free(sensor) or not r.free(reader) or not r.free(move(reader, lvs.DOWN)):
                    break
                if any((sensor[0], y, sensor[2]) in r.b for y in range(sensor[1] + 1, high[1] + 1)):
                    break
                removed = [*spec.removed, move(spec.reader, lvs.DOWN)]
                chosen.append((pad, Intake(sensor, reader, end, removed, spec.delay, face)))
            if len(chosen) == 2:
                inputs[i], inputs[j] = chosen
                paired.update((i, j))
                break


def _link_output(r, pad, spec):
    normal = lvs.SIDE[pad["facing"]]
    for p in spec.removed:
        r.remove(p)
    q = spec.root
    points = [q]
    for i in range(spec.vertical + spec.lateral):
        if i < spec.vertical:
            torch = move(q, lvs.UP)
            state = "redstone_torch"
        else:
            torch = move(q, normal)
            state = f"redstone_wall_torch[facing={FACES[normal]}]"
        q = move(torch, lvs.UP)
        r.add(torch, state)
        r.add(q, METAL)
        points.append(q)
    span = spec.run
    while span:
        length = 3 if span == 3 else 2
        for i in range(1, length):
            d = move(q, normal, i)
            r.add(move(d, lvs.DOWN), GLASS)
            r.add(d, repeater(normal))
        q = move(q, normal, length)
        r.add(q, METAL)
        points.append(q)
        span -= length
    lamp = move(q, normal)
    r.add(lamp, lvs.LAMP, "package_pad")
    delay = spec.vertical + spec.lateral + (spec.run + 1) // 2
    r.finish(pad, lamp, q, normal, "trim", delay, [*points, lamp], spec.delay)


def apply(r):
    """Recognize a geometry with a strict reduction in actual loaded chunks."""
    core = r.layout.get("core")
    if not core or r.layout.get("distributed_io") or any("slave" not in v and
            "q" not in v for v in r.layout.get("registers", {}).values()):
        return False
    sides = {axis(lvs.SIDE[pad["facing"]]) for pad in r.pads}
    if len(sides) != 1:
        return False
    dim, = sides
    low, high = list(r.low), list(r.high)
    low[dim], high[dim] = core["low"][dim], core["high"][dim]
    height = high[1] = core["high"][1] + 1
    if (height >= r.high[1] or low[dim] <= r.low[dim] or high[dim] >= r.high[dim]
            or (low[dim] // 16, high[dim] // 16) == (r.low[dim] // 16, r.high[dim] // 16)):
        return False
    slaves = {tuple(v["slave"]) for v in r.layout["registers"].values() if "slave" in v}
    inputs, outputs = [], []
    occupied = set()
    for pad in sorted(r.pads, key=lambda p: tuple(p["contact"])):
        normal = lvs.SIDE[pad["facing"]]
        rim = (low if normal[dim] < 0 else high)[dim]
        if pad["kind"] == "output":
            spec = _output(r, pad, rim, height, slaves)
            outputs.append((pad, spec))
        else:
            spec = _input(r, pad, rim)
            if spec is not None:
                spec = _near_face(r, pad, spec, low, high)
            inputs.append((pad, spec))
        if spec is None or not occupied.isdisjoint(spec.removed):
            return False
        occupied.update(spec.removed)
    if not inputs or not outputs:
        return False
    _couple(r, inputs, low, high)
    occupied = {p for _, spec in (*inputs, *outputs) for p in spec.removed}
    if any(p not in occupied and not (low[dim] <= p[dim] <= high[dim] and p[1] <= height)
           for p in r.b):
        return False
    r.low, r.high, r.y = tuple(low), tuple(high), height
    r.heads = {(s.receiver[0], height, s.receiver[2]) for _, s in inputs}
    for pad, spec in inputs:
        normal = lvs.SIDE[pad["facing"]]
        aligned = move(spec.receiver, normal, 2)[dim] == r.edge(normal)
        if spec.face is not None:
            check(r._dense_drop(pad, trim=spec), "no isolated paired control wall")
            continue
        if not (aligned and r._dense_drop(pad, trim=spec)):
            r.drop(pad, trim=spec)
    for pad, spec in outputs:
        _link_output(r, pad, spec)
    actual = {chunk(p) for p in r.b}
    check(actual < r.tickets, "input/output shortening did not reclaim isolated chunks")
    r.tickets = actual
    return True
