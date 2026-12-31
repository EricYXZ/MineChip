"""Prove that an inward pad relocation removed only its private old wires.

The input and output routes are traced on both bare and packaged voxels.
Consumers are measured before clock and storage cuts. A gate shared with
a clock aperture, a Q return, an observer or a neighbouring actuator is
never removable, even when a Boolean miter would mask the extra tap.
"""

from __future__ import annotations

from collections import defaultdict

from . import lvs


def _check(ok, p, message):
    lvs.expect(ok, "PKG.TRIM", p, message)


def users(e):
    """Raw electrical, lock, gate and observer loads, including oscillator feedback."""
    result = defaultdict(set)
    mixed = getattr(e, "hybrid_rom", None)
    for p, kind in e.kinds.items():
        if mixed and p in mixed.devices:
            rear, side = mixed.arcs[p]
            fan = rear + side
        elif kind in lvs.TORCH or kind == "repeater":
            fan = e.pin(p)
            if p in e.locks:
                result[e.locks[p]].add(p)
        elif kind in (lvs.LAMP, lvs.TRAP, lvs.BULB, lvs.RAIL):
            fan = e.power(p)
        elif kind == "comparator":
            if p in e.subtract:
                fan = (*e.pin(p), e.subtract[p])
            else:
                fan = (lvs.shift(p, e.dirs[p]),)
        elif kind == "observer":
            fan = (lvs.shift(p, e.facing(p)),)
        else:
            continue
        for q in fan:
            result[q].add(p)
    return result


def _own(e, points):
    """Only glass directly under a removed diode is a disposable support."""
    found = set(points)
    for p in points:
        if e.kind(p) == "repeater":
            bed = lvs.shift(p, lvs.DOWN)
            if lvs.glass(e.kind(bed)) and not any(
                e.kind(lvs.shift(bed, d)) == lvs.WALL for d in lvs.SIDE.values()
            ):
                found.add(bed)
    return found


def input_route(base, shell, loads, live, old, seat, reader, link, row):
    """Count the real original pad-to-reader delay, including the replaced diode."""
    landing = link["receiver"]
    end = link["destination"]
    _check(len(base.driven[end]) == 1, end, "the old control contact has multiple drivers")
    (original,) = base.driven[end]
    if link.get("toe") == "elbow":
        axis = base.dirs.get(original)
        direction = shell.dirs[reader]
        _check(
            axis
            and sum(x * y for x, y in zip(axis, direction, strict=True)) == 0
            and link.get("feed") == "lever"
            and link["delay_rt"] == 2
            and lvs.glass(shell.kind(lvs.shift(reader, lvs.DOWN))),
            end,
            "not an orthogonal passive lever descent",
        )
    else:
        _check(
            link.get("toe") == "trim"
            and original == reader
            and lvs.shift(reader, base.dirs[reader]) == landing
            and base.dirs[reader] == shell.dirs[reader]
            and lvs.conductor(base.kind(landing)),
            end,
            "altered inline contact",
        )
    _check(
        row.get("trimmed") is True
        and base.kind(original) == "repeater"
        and base.delay[original] == 1
        and lvs.shift(original, base.dirs[original], -1) == end
        and lvs.shift(reader, shell.dirs[reader], -1) == end
        and shell.driven[end] == [reader]
        and base.b.get(end) == shell.b.get(end)
        and loads[original] == live[reader]
        and bool(loads[original]),
        reader,
        "altered exit direction or core load",
    )
    p = original
    path = []
    conductors = []
    elapsed = 0
    while p != old:
        _check(
            p not in path and base.kind(p) == "repeater" and p not in base.locks,
            p,
            "input prefix includes state, inversion or a loop",
        )
        path.append(p)
        elapsed += int(base.prop(p, "delay", "1"))
        rear = lvs.shift(p, base.dirs[p])
        if lvs.conductor(base.kind(rear)):
            _check(base.kind(rear) not in (lvs.TIE, lvs.LAMP), rear, "invalid old wire")
            conductors.append(rear)
        else:
            _check(
                base.kind(rear) == "repeater" and base.dirs[rear] == base.dirs[p],
                rear,
                "broken old input chain",
            )
        fan = base.pin(p)
        _check(len(fan) == 1 and loads[fan[0]] == {p}, p, "input prefix has another owner")
        (p,) = fan
    _check(
        len(path) > 1
        and conductors[-1] == seat
        and link["delay_rt"] == row["delay_rt"]
        and row["delta_rt"] == link["delay_rt"] - elapsed,
        reader,
        "input shortening did not preserve the old socket or count every diode",
    )
    return _own(base, path) | set(conductors) | {old}


def output_route(base, shell, loads, live, surface, old, seat, point, root, row, new_devices):
    """Trace the old private lamp tower back to the same retained Q conductor."""
    _check(
        old == seat
        and base.kind(old) == lvs.LAMP
        and shell.kind(point) == lvs.LAMP
        and base.b.get(root) == shell.b.get(root)
        and lvs.conductor(base.kind(root))
        and base.kind(root) not in (lvs.TIE, lvs.LAMP)
        and set(base.driven[root]) == set(shell.driven[root])
        and bool(base.driven[root])
        and all(base.b[p] == shell.b.get(p) for p in base.driven[root]),
        root,
        "shared launch conductor or its real source changed",
    )
    leg = base.pin(old)
    _check(
        len(leg) == 1 and lvs.shift(old, lvs.SIDE[row["facing"]], -1) == leg[0],
        old,
        "the old lamp does not have a single inward source",
    )
    (p,) = leg
    consumer = old
    devices = []
    conductors = []
    inverted = False
    delay = 0
    while True:
        _check(
            p not in devices and loads[p] == {consumer}, p, "shared, branched or cyclic old output"
        )
        devices.append(p)
        kind = base.kind(p)
        _check(
            kind in lvs.TORCH or (kind == "repeater" and p not in base.locks),
            p,
            "storage or arithmetic on removed output chain",
        )
        inverted ^= kind in lvs.TORCH
        delay += int(base.prop(p, "delay", "1"))
        back = lvs.shift(p, base.dirs[p])
        if back == root:
            break
        if lvs.conductor(base.kind(back)):
            _check(
                base.kind(back) not in (lvs.TIE, lvs.LAMP) and surface.loads(back) == {p},
                back,
                "old output conductor is not private",
            )
            conductors.append(back)
        fan = base.pin(p)
        _check(len(fan) == 1, p, "old output chain has multiple drivers")
        consumer, p = p, fan[0]
    _check(
        not inverted and row["delta_rt"] == row["delay_rt"] - delay and delay > row["delay_rt"],
        old,
        "wrong polarity or delay of replaced lamp output",
    )
    # The root can branch to a register feedback actuator. That entire fanout
    # must be unchanged except for the incoming and outgoing lamp tower.
    _check(
        all(loads[p] - {devices[-1]} == live[p] - {new_devices[-1]} for p in base.driven[root]),
        root,
        "trim changed a non-output branch of the launch",
    )
    consumer = point
    for p in new_devices:
        _check(live[p] == {consumer}, p, "new output line has an unrelated load")
        consumer = p
    return _own(base, devices) | set(conductors) | {old}
