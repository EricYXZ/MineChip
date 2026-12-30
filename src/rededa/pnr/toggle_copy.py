"""Restore a gated copper Q on a lower deck without adding a state bit.

The launch observes a trapdoor on the twice-inverted comparator output.
Observing the primary bulb directly would generate an extra pulse when
POWERED drops, even though LIT has not changed. Only the comparator's
stable LIT readback is admitted to the shaft.
"""

from __future__ import annotations

from .. import lvs
from ..lvs import DOWN, SIDE, UP, expect, shift
from .clocktree import EAST


def attach(p, source, y, *, paired=None):
    """Branch from an isolated copper output or a folded receiver's driven Q."""
    x, top, z = source
    if type(y) is not int or y > top - 2:
        raise ValueError("a toggle copy needs at least one descending observer")
    primary = x, top - 4, z - 2
    names = [
        name
        for name, r in p.registers.items()
        if r.get("storage") == "copper_bulb" and tuple(r["q"]) == primary
    ]
    if paired is not None:
        r = p.registers[paired]
        names = [paired] if ("master" in r or "feedback" in r) and tuple(
            r.get("feedback", r["q"])
        ) == source else []
    if len(names) != 1 or source not in p.blocks:
        raise ValueError("no unique primary copper readout below the launch socket")
    name = names[0]
    sx = x - 1 if paired is not None else x + 1
    facing = "west" if paired is not None else "east"
    door = sx, top, z
    copy = sx, y, z
    reader, relay, tap = ((sx + i, y, z) for i in (1, 2, 3))
    previous = p.tag, p.role
    p.tag, p.role = "COPY." + name, "return"
    p.put(door, f"iron_trapdoor[half=bottom,facing={facing}]")
    for h in range(top - 1, y, -1):
        p.put((sx, h, z), "observer[facing=up]")
    p.put(copy, "waxed_copper_bulb")
    p.diode(reader, EAST, "support_register", comparator=True)
    p.diode(relay, EAST, "support_register")
    p.solid(tap, "register")
    p.events.append(
        dict(kind="column", auxiliary=True, state=name, source=door, receiver=copy, destination=tap)
    )
    # Independent settled probes sample the stored copy, its reader and
    # the restored output. The primary remains the only Java state pin.
    for i, pos in enumerate((copy, reader, relay)):
        p.cells.append(
            dict(
                stage=0,
                id=i,
                kind="Q_COPY",
                pos=pos,
                pins=[name],
                bypass=False,
                deck="copy." + name,
            )
        )
    p.tag, p.role = previous
    return tap


def _watchers(e, v):
    """All observers looking at a site, including unplanned sideways taps."""
    return {
        q
        for d in lvs.DIRECTIONS
        if e.kind(q := shift(v, d)) == "observer" and shift(q, e.facing(q)) == v
    }


def decode(e, reader, observer, relay):
    """Walk from the actual receiver up to the primary Q, before any cuts."""
    copy = shift(reader, SIDE["west"])
    tap = shift(relay, SIDE["east"])
    e.require(relay, "repeater")
    expect(
        e.dirs[reader] == e.dirs[relay] == SIDE["west"]
        and e.delay[relay] == 1
        and relay not in e.locks
        and e.driven[tap] == [relay]
        and lvs.conductor(e.kind(tap))
        and tap not in e.qpins
        and copy not in e.qpins
        and copy not in e.sample_pins,
        "COPY.RECEIVER",
        reader,
        "expected an isolated, buffered auxiliary readout",
    )
    expect(
        e.prop(copy, "powered", "false") == "false" and not _watchers(e, copy),
        "COPY.ISOLATE",
        copy,
        "powered copy or extra pulse load",
    )
    v = observer
    shaft = []
    while e.kind(v) == "observer":
        expect(
            e.facing(v) == UP
            and e.prop(v, "powered", "false") == "false"
            and (v == observer or v not in e.observers),
            "COPY.SHAFT",
            v,
            "observer must be idle and point straight up",
        )
        below = shift(v, DOWN)
        expect(
            e.driven[below] == [v] and _watchers(e, v) == ({below} if shaft else set()),
            "COPY.FANOUT",
            v,
            "shared pulse, extra observer or injected signal",
        )
        e.observers.add(v)
        shaft.append(v)
        v = shift(v, UP)
    door = v
    e.require(door, lvs.TRAP)
    expect(
        e.facing(door) in (SIDE["east"], SIDE["west"])
        and e.prop(door, "half", "bottom") == "bottom"
        and _watchers(e, door) == {shaft[-1]}
        and not e.driven[shaft[-1]],
        "COPY.ACTUATOR",
        door,
        "wrong hinge, side injection or additional observer",
    )
    if e.facing(door) == SIDE["west"]:
        # The upper physical slave may be the only supplied Q pin.
        # _paired validates the receiver and qualify binds its decoded owner.
        expect(shift(door, SIDE["east"]) in e.qpins
               or e.kind(shift(door, SIDE["east"], 2)) == "repeater",
               "COPY.ACTUATOR", door, "west-facing copy requires an adjacent registered launch")
        return _paired(e, door, copy, reader, relay, tap, len(shaft))
    output = shift(door, SIDE["west"])
    hi, mid, lo, base = (shift(output, DOWN, i) for i in range(1, 5))
    primary_read = shift(base, SIDE["north"])
    primary = shift(primary_read, SIDE["north"])
    e.require(primary, lvs.BULB)
    e.require(primary_read, "comparator")
    expect(
        primary in e.qpins
        and e.dirs[primary_read] == SIDE["north"]
        and e.prop(primary_read, "mode", "compare") == "compare",
        "COPY.PRIMARY",
        primary_read,
        "no direct reading of a primary copper Q",
    )
    for torch in (lo, hi):
        e.require(torch, "redstone_torch")
    for p, driver in ((base, primary_read), (mid, lo), (output, hi)):
        expect(
            lvs.conductor(e.kind(p))
            and e.kind(p) not in (lvs.TIE, lvs.LAMP)
            and e.driven[p] == [driver],
            "COPY.LAUNCH",
            p,
            "exactly two isolated vertical inverters required",
        )
    expect(
        e.power(door) == (hi,) and not e.driven[door],
        "COPY.ACTUATOR",
        door,
        "trapdoor must be driven only through the output socket",
    )
    name = e.qpins[primary]
    expect(name not in e.toggle_copies, "COPY.ALIAS", copy, "duplicate auxiliary copy")
    e.toggle_copies[name] = dict(
        primary=primary,
        primary_read=primary_read,
        output=output,
        source=door,
        receiver=copy,
        reader=reader,
        relay=relay,
        destination=tap,
        height=len(shaft),
    )
    # Preserve the actual socket load for macro boundary checks. Neither
    # the actuator nor the copy is a STATE. One monotone transition takes
    # one RT per observer, then the real comparator and output repeater.
    e.dirs[door] = SIDE["west"]
    e.inputs_by_device[door] = (hi,)
    e.inputs_by_device[copy] = (door,)
    e.inputs_by_device[reader] = (copy,)
    e.delay[door] = 0
    e.delay[copy] = len(shaft)


def _paired(e, door, copy, reader, relay, tap, height):
    """Check an auxiliary tap after the isolated post-slave level receiver."""
    output, driver, primary_read, primary = (
        shift(door, SIDE["east"], i) for i in (1, 2, 3, 4)
    )
    e.require(driver, "repeater")
    e.require(primary_read, "comparator")
    e.require(primary, lvs.BULB)
    expect(
        lvs.conductor(e.kind(output))
        and e.dirs[driver] == e.dirs[primary_read] == SIDE["east"]
        and e.delay[driver] == 1 and driver not in e.locks
        and e.driven[driver] == [primary_read]
        and e.driven[output] == [driver] and e.power(door) == (driver,)
        and not e.driven[door],
        "COPY.LAUNCH", door, "only an isolated registered level can drive a second deck",
    )
    # A single-lock word's correspondence is at the upper slave. The
    # comparator may be visited later, so defer that binding until every
    # physical return has been independently decoded.
    name = e.qpins.get(output, primary_read)
    expect(name not in e.toggle_copies, "COPY.ALIAS", copy, "duplicate auxiliary copy")
    e.toggle_copies[name] = dict(
        primary=primary, primary_read=primary_read, output=output, source=door,
        receiver=copy, reader=reader, relay=relay, destination=tap, height=height,
        paired=True,
    )
    e.dirs[door] = SIDE["east"]
    e.inputs_by_device[door] = (driver,)
    e.inputs_by_device[copy] = (door,)
    e.inputs_by_device[reader] = (copy,)
    e.delay[door] = 0
    e.delay[copy] = height


def qualify(e):
    """Bind the observed shaft to the independently recognized pulsed cell."""
    owners = {r["receiver"]: k for k, r in e.reg.items() if "receiver" in r}
    for site in [k for k in e.toggle_copies if isinstance(k, tuple)]:
        owner = owners.get(site)
        expect(owner is not None and owner not in e.toggle_copies, "COPY.PRIMARY", site,
               "missing or duplicated gated feedback owner")
        e.toggle_copies[owner] = e.toggle_copies.pop(site)
    for name, link in e.toggle_copies.items():
        primary, copy = link["primary"], link["receiver"]
        r = e.reg[name]
        if link.get("paired"):
            read = link["primary_read"]
            expect(("master" in r or "column_height" in r) and "slave" in r and read in e.rec
                   and r.get("receiver", r["q"]) == read and e.rec[read][0] == primary,
                   "COPY.PRIMARY", primary, "the source is not a recognized paired Q")
        else:
            expect(
                r.get("storage") == "copper_bulb"
                and r["q"] == primary
                and r["read"] == link["primary_read"]
                and r["gate"] in e.subtract
                and e.bulb_reads[r["read"]] == primary,
                "COPY.PRIMARY",
                primary,
                "launch is not the isolated gated copper Q",
            )
        # The bare TFFE starts off. The all-voxel parking pass also checks
        # both LIT flags and the trapdoor after a world is reloaded.
        for p in (primary, copy):
            expect(
                e.prop(p, "lit", "false") == "false" and e.prop(p, "powered", "false") == "false",
                "COPY.INIT",
                p,
                "primary and copy must start off and unpowered",
            )
        expect(
            e.prop(link["source"], "open", "false") == "false"
            and e.prop(link["source"], "powered", "false") == "false",
            "COPY.INIT",
            link["source"],
            "actuator must be parked before the first capture",
        )
