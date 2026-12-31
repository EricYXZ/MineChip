"""A compact, independently replayable witness of actual wall replacements."""
from __future__ import annotations

from dataclasses import asdict
from hashlib import sha256

from rededa.pnr import wallgrid
from rededa.verify import lvs
from rededa.verify.ticks import Device

from .bank_guard_study import _json
from .short_bank_proof import check
from .short_bank_wave import _restore


def _sites(changes):
    """Include explicitly empty neighbors, the hinge and the complete upper head."""
    sites = set()
    for c in changes:
        x, h, z = c["actuator"]
        low = c["bulb"][1]
        for y in range(low, h + 3):
            point = x, y, z
            sites.add(point)
            sites.update(lvs.shift(point, d) for d in lvs.SIDE.values())
        door = tuple(c["door"])
        sites.update(lvs.shift(door, d) for d in (*lvs.SIDE.values(), lvs.UP, lvs.DOWN))
        sites.update(tuple(c[k]) for k in ("reader", "source", "launch"))
    return sites


def shell(blocks, changes):
    return [[*p, blocks.get(p)] for p in sorted(_sites(changes))]


class _Surface:
    """Expose only actual recorded cells to the independent geometry checker."""

    def __init__(self, blocks):
        self.blocks, self.wall_uses = blocks, set()

    def kind(self, p):
        return lvs.parse(self.blocks[p] or "air")[0]

    def prop(self, p, key, default=None):
        return lvs.parse(self.blocks[p] or "air")[1].get(key, default)

    def require(self, p, kind):
        check(self.kind(p) == kind, "wrong material in shaft witness")

    def facing(self, p):
        return lvs.FACING[self.prop(p, "facing", "north")]


def verify(original, updated, plan, witness):
    """Rebuild each new source/receiver chain from the measured old event graph."""
    rows = {tuple(r[:3]): r[3] for r in witness}
    changes = plan["accepted"]
    check(len(rows) == len(witness) and rows.keys() == _sites(changes),
          "wall shell does not include every occupied and empty neighbor")
    previous = _Surface(rows)
    current = _Surface(rows.copy())
    delta = set()
    for x, y, z, old, new in plan["delta"]:
        p = (x, y, z)
        check(p not in delta and p in rows and rows[p] == old and new and old != new,
              "changed site is not bound to its predecessor")
        current.blocks[p] = new
        delta.add(p)
    devices, _, _ = _restore(original)
    modified = set()
    for c in changes:
        top, base, source, launch, sensor, door = (tuple(c[key]) for key in (
            "actuator", "bulb", "source", "launch", "sensor", "door"
        ))
        x, h, z = top
        height = c["stages"]
        saved = c["saving_rt"]
        check(1 <= saved < height and c["retained"] == height-saved
              and sensor == lvs.shift(base, lvs.UP) and top == lvs.shift(sensor, lvs.UP, height),
              "wrong physical heights in the shortened return")
        check(devices[base].kind == "bulb" and devices[base].rear == (sensor,)
              and devices[launch].kind == "repeater" and devices[launch].rear == (source,)
              and devices[source].kind == "source", "a wall consumes a different launch")
        gate = devices.pop(top)
        check(gate.kind == "trapdoor" and gate.rear == (launch,),
              "old trapdoor is not uniquely driven")
        previous.require(top, lvs.TRAP)
        previous.require(base, lvs.BULB)
        for pin in (source, launch):
            previous.require(pin, "repeater")
            check(previous.facing(pin) == lvs.SIDE["west"]
                  and previous.prop(pin, "delay", "1") == "1",
                  "wrong direction or delay at the physical source")
        for i in range(height):
            q = lvs.shift(sensor, lvs.UP, i)
            previous.require(q, "observer")
            check(previous.facing(q) == lvs.UP and devices[q].kind == "observer"
                  and devices[q].rear == (lvs.shift(q, lvs.UP),), "old return detour")
            if i < height - saved:
                check(previous.blocks[q] == current.blocks[q], "retained observer is missing")
            else:
                del devices[q]
        first = x, h-saved, z
        actuator, cap, count = wallgrid.recover(current, first)
        check(actuator == door and cap == lvs.shift(top, lvs.SIDE["north"])
              and count == c["wall_height"] == saved + 2
              and lvs.conductor(current.kind(cap))
              and lvs.shift(cap, lvs.SIDE["west"]) == launch,
              "changed wall tap or release cap")
        check(door not in devices and first not in devices, "new wall replaces another transfer")
        devices[door] = gate
        devices[first] = Device("wall", (door,), initial=gate.initial)
        modified.add(door)
    modified.update(current.wall_uses)
    check(modified <= delta, "incomplete pole replacement")
    for q in delta - modified:
        check(rows[q] is None and current.blocks[q] == wallgrid.BRACE and any(
            lvs.shift(q, d) in current.wall_uses for d in lvs.SIDE.values()
        ), "accessory does not brace a proven wall")
    overlay = dict(format="minechip/address-fast-overlay-1",
                   original_layout_sha256=original["layout_sha256"], delta=plan["delta"])
    new = dict(original, source_layout_sha256=original["layout_sha256"],
               layout_sha256=sha256(_json(overlay)).hexdigest(),
               devices=[[q, asdict(d)] for q, d in sorted(devices.items())])
    check(_json(new) == _json(updated), "projected cone does not follow the verified body")
    return dict(post_count=len(current.wall_uses), actuators=len(changes),
                retained_sources=len(updated["sources"]), cells=len(rows))
