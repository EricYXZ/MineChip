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


def read_launches(c):
    """Trace the true bank address cones back to reloaded register values."""
    if not getattr(c, "partition", None):
        return set()
    pins = {b.pin(f"raddr[{i}]" if len(b.raddr) > 1 else "raddr")
            for b in c.partition.banks for i in range(len(b.raddr))}
    active = {c.ingress.outputs[k] for k in pins}
    for n, gate in reversed(c.ingress.gates.items()):
        if n in active:
            active.update(gate.args)
    return {name for name, n in c.ingress.inputs.items()
            if n in active and name in c.state}


def reserve(pack):
    """Reserve the insulated local Q elbow under each priority tap before routing."""
    if not getattr(pack, "sparse", False) or not getattr(pack.plan.c, "partition", None):
        return frozenset()
    # A glass diode bed is a physical obstruction even though it cannot
    # carry a redstone level. Keep the head of the post and its door clear
    # as well as the positive elbow which drives the first compute plane.
    return frozenset((x + dx, -1, z + dz) for name in read_launches(pack.plan.c)
                     for x, z in (pack.sites[name],)
                     for dx, dz in ((4, -1), (3, 1), (4, 1)))


def priority(chip, name, tap):
    """Take the local Q copy away from the raised actuator's power neighborhood."""
    from .clocktree import NORTH, SOUTH

    x, y, z = tap
    if name not in getattr(chip, "priority_copies", ()):
        return False
    if y != chip.base - 3:
        from .program_bus import DIRECT_DROP

        program = getattr(chip.plan.c, "program", None) or {}
        addresses = program.get("address", ())
        extra = getattr(chip.pack, "address_branch_drop", 0)
        if (not program.get("direct") or name not in addresses or extra != 4
                or y != chip.base - 3 - DIRECT_DROP - extra
                or z - 2 < 6 * addresses.index(name) + 1):
            return False
        # Moving the horizontal bend two blocks north can put its diode
        # bed through the full-height clock stem. In that case retain the
        # ordinary socket and the insulated observer return.
        shaft = getattr(chip, "clock_schedule", {}).get("shaft")
        if shaft and shaft[1] == z - 2 and shaft[0] < x:
            return False
    # Each voltage at the new cap has only its intended source. A normal
    # immediate wall torch at z-1 would continuously power the open door.
    required = [(x, y - 1, z - 1), (x, y, z - 1), (x, y, z - 2),
                (x, y + 1, z - 2), (x, y + 2, z - 2), (x, y + 2, z - 1)]
    # At a dual-purpose address socket the program branch takes its own
    # inversion at z-2. Continue the independent Q rise at z-1, leaving
    # the unpowered volume above the actuator completely clear.
    required.extend((x, h, z - 1) for h in range(y + 3, chip.base))
    if y != chip.base - 3:
        required.extend((x, y + i, z - 2) for i in (3, 4))
    if any(p in chip.blocks for p in required):
        return False
    chip.diode((x, y, z - 1), NORTH, "support_register")
    chip.solid((x, y, z - 2), "register")
    chip.put((x, y + 1, z - 2), "redstone_torch")
    chip.solid((x, y + 2, z - 2), "register")
    chip.wall_torch((x, y + 2, z - 1), SOUTH)
    for h in range(y + 3, chip.base, 2):
        chip.solid((x, h, z - 1), "register")
        chip.put((x, h + 1, z - 1), "redstone_torch")
    return True


def finish(chip):
    """Commit reserved, address-critical downlinks against all intervening blocks.

    The cap is immediately east of the wall. Its side pair rotates with the
    hinge. Only an isolated slave readout can drive the copy, including when
    the lower pins share a deck with the asynchronous bank readout.
    """
    from . import wallgrid

    placed = 0
    for event in chip.events:
        if not event.pop("reserved_wall", False):
            continue
        base = event["receiver"]
        x, h, z = event["source"]
        door = x + 1, h + 1, z
        # A neighboring storage riser can strongly power the door even if
        # its own electrode is clear. Test the real post-layout neighborhood.
        clear = all(wallgrid._kind(chip.blocks, shift(door, d)) in {"air", "glass"}
                    or lvs.glass(wallgrid._kind(chip.blocks, shift(door, d)))
                    for d in (UP, SIDE["north"], SIDE["south"], SIDE["east"]))
        plan = wallgrid.path(chip.blocks, base, h, actuator="east") if clear else None
        chip.tag, chip.role = "COPY." + event["state"], "return"
        if not plan:
            chip.put((x, h, z), "iron_trapdoor[half=bottom,facing=west]")
            for y in range(base[1] + 2, h):
                chip.put((x, y, z), "observer[facing=up]")
            continue
        chip.put(door, "iron_trapdoor[half=bottom,facing=east]")
        for j, mask in enumerate(plan):
            q = x, h + 1 - j, z
            arms = wallgrid.ARMS[mask]
            for side in arms:
                neighbor = shift(q, SIDE[side])
                if neighbor not in chip.blocks:
                    chip.put(neighbor, wallgrid.BRACE)
            spec = ",".join(side + "=low" for side in arms)
            chip.put(q, wallgrid.POST + "[" + spec + ",up=false]")
        event.update(source=door, kind="wall", folded=True)
        placed += 1
    return placed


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
    reserved = paired is not None and paired in getattr(p, "reserved_copies", ())
    if not reserved:
        p.put(door, f"iron_trapdoor[half=bottom,facing={facing}]")
    for h in range(y + 1, y + 2 if reserved else top):
        p.put((sx, h, z), "observer[facing=up]")
    p.put(copy, "waxed_copper_bulb")
    p.diode(reader, EAST, "support_register", comparator=True)
    p.diode(relay, EAST, "support_register")
    p.solid(tap, "register")
    p.events.append(
        dict(kind="column", auxiliary=True, state=name, source=door, receiver=copy, destination=tap)
    )
    if reserved:
        p.events[-1]["reserved_wall"] = True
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
    if e.kind(v) == lvs.WALL:
        from .wallgrid import recover
        expect(len(shaft) == 1, "COPY.SHAFT", observer, "one receiver below a wall")
        door, cap, height = recover(e, v, actuator="east")
        expect(not _watchers(e, door) and not e.driven[observer] and height >= 2,
               "COPY.ACTUATOR", door, "shared, short or injected copy descent")
        return _paired(e, door, copy, reader, relay, tap, 1, cap=cap, wall_height=height)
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


def _paired(e, door, copy, reader, relay, tap, height, *, cap=None, wall_height=None):
    """Check an auxiliary tap after the isolated post-slave level receiver."""
    output = cap if cap is not None else shift(door, SIDE["east"])
    driver, primary_read, primary = (shift(output, SIDE["east"], i) for i in (1, 2, 3))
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
    if wall_height is not None:
        e.toggle_copies[name]["wall_height"] = wall_height
    e.dirs[door] = DOWN if wall_height else SIDE["east"]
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
