"""Recover an edge-preserving clock descent using only its physical contacts."""

from __future__ import annotations

from . import lvs


def decode(e, reader, observer, pin):
    """Locate the complete wall, including every opposing pair and its actuator."""
    from ..pnr import wallgrid

    check, shift = lvs.expect, lvs.shift
    bulb, sensor = e.rec[reader]
    check(sensor == observer and e.facing(sensor) == lvs.UP,
          "CLK.WALL", sensor, "clock descent needs an upward-facing bottom observer")
    check(e.prop(reader, "mode", "compare") == "compare" and e.delay[reader] == 1,
          "CLK.RESTORE", reader, "clock level requires a unity comparator")
    first = shift(sensor, lvs.UP)
    door, cap, height = wallgrid.recover(e, first)
    check(height >= 2 and lvs.conductor(e.kind(cap)),
          "CLK.WALL", first, "no protected downward wall channel")
    check(len(e.driven[cap]) == 1 and e.power(door) == tuple(e.driven[cap]),
          "CLK.WALL", cap, "clock door must see one exclusive cap driver")
    launch, = e.driven[cap]
    check(e.kind(launch) == "repeater" and launch not in e.locks,
          "CLK.LAUNCH", launch, "a free, unidirectional launch diode is required")
    check(all(e.prop(bulb, key, "false") == "false" for key in ("lit", "powered"))
          and all(e.prop(door, key, "false") == "false" for key in ("open", "powered"))
          and all(e.prop(q, "powered", "false") == "false" for q in (reader, sensor, launch)),
          "CLK.IDLE", bulb, "clock transport must be parked at a dry low level")
    for i in range(height):
        point = shift(first, lvs.UP, i)
        check(e.prop(point, "up") == "false" and e.prop(point, "waterlogged", "false") == "false",
              "CLK.IDLE", point, "expected a deasserted clock wall")
    if not hasattr(e, "clock_walls"):
        e.clock_walls = {}
    check(not any(link["source"] == door or link["receiver"] == bulb
                  for link in e.clock_walls.values()),
          "CLK.SHARE", reader, "aliased clock receiver")
    e.clock_walls[reader] = dict(
        source=door, receiver=bulb, destination=pin, launch=launch, height=height,
    )
    # The wall is passive. The bottom observer and comparator cost one RT
    # each. Qualification below proves both edges of a unipolar input level.
    e.inputs_by_device[reader] = (launch,)
    e.delay[reader] = 2


def qualify(e, clock):
    """Allow only an already verified, positive, unreconverged oscillator branch."""
    check = lvs.expect
    for reader, link in getattr(e, "clock_walls", {}).items():
        q = link["launch"]
        check(e.oscillator and reader in clock.raw and clock.raw[reader] == 1,
              "CLK.WALL", reader, "unclocked or inverted clock wall")
        root = tuple(e.oscillator["root"])
        seen = set()
        while q != root:
            parents = e.inputs_by_device.get(q, ())
            check(q not in seen and q not in e.locks and len(parents) == 1
                  and e.kind(q) in lvs.TORCH | {"repeater"},
                  "CLK.GLITCH", q, "only a unary clock tree can launch this descent")
            seen.add(q)
            q, = parents
        check(e.osc_stats["half_rt"] >= 8, "CLK.INTERVAL", root,
              "insufficient recovery between consecutive clock transitions")
