"""Synthesize and independently read back targeted real observer-to-wall changes.

Fully routed spines use the standard production emission and extraction.
If a lower obstacle prevents a full spine, the isolated experiment may
retain its actual chain of lower observers. That choice is marked and
requires a separate, explicit physical check below. No production rule
is patched and no data-dependent clock or combinational launch is allowed.
"""

from __future__ import annotations

from dataclasses import asdict
from types import SimpleNamespace

from rededa.pnr import wallgrid
from rededa.verify import lvs

from .short_bank_proof import check


def _base(column, saving):
    """Locate the first post, with one actual observer directly below it."""
    check(1 <= saving < column.stages, "no retained physical wall detector")
    x, h, z = column.actuator
    return x, h - saving - 2, z


def _fit(blocks, column, partial):
    x, h, z = column.actuator
    complete = column.stages - 1
    if complete < column.required_rt:
        return None
    route = wallgrid.path(blocks, column.bulb, h)
    if route is not None:
        return complete, route
    if not partial:
        return None
    # A valid braced path remains valid when a suffix of lower wall
    # levels is omitted. Search the longest actual unobstructed segment.
    lo, hi, best = max(2, column.required_rt), complete - 1, None
    while lo <= hi:
        n = (lo + hi) // 2
        route = wallgrid.path(blocks, _base(column, n), h)
        if route is None:
            hi = n - 1
        else:
            best = (n, route)
            lo = n + 1
    return best


def _segment(blocks, column, saving, masks, door):
    x, h, z = column.actuator
    check(len(masks) == saving + 2, "incomplete physical post sequence")
    for j, mask in enumerate(masks):
        q = x, h + 1 - j, z
        expected = "air" if j == 0 else lvs.TRAP if j == 1 else "observer"
        check(lvs.parse(blocks.get(q, "air"))[0] == expected, "partial wall crosses another cell")
        for side in wallgrid.ARMS[mask]:
            blocks.setdefault(lvs.shift(q, lvs.SIDE[side]), wallgrid.BRACE)
        arms = ",".join(side + "=low" for side in wallgrid.ARMS[mask])
        blocks[q] = wallgrid.POST + "[" + arms + ",up=false]"
    check(door not in blocks, "the new contact is not free")
    blocks[door] = "iron_trapdoor[half=bottom,facing=north]"


def install(e, candidates, *, partial=False):
    """Edit only clocked return conductors. Record every physical refusal."""
    original = e.b
    changed = original.copy()
    owners = {}
    for r in e.reg.values():
        pin = r.get("receiver", r["q"])
        if pin in e.rec:
            owners[e.rec[pin][0]] = pin, r
    accepted, rejected = [], []
    for c in sorted(candidates, key=lambda a: (-a.required_rt, a.bulb)):
        detail = asdict(c)
        if c.bulb not in owners:
            rejected.append(dict(**detail, reason="not a direct registered return"))
            continue
        reader, r = owners[c.bulb]
        if (r.get("slave") != c.source or r.get("observer") != c.sensor
                or r.get("column_height") != c.stages or r.get("tap") != c.actuator
                or c.source not in e.locks or r.get("wall_height")):
            rejected.append(dict(**detail, reason="mismatched primary column or launch pulse"))
            continue
        check(e.kind(c.launch) == "repeater" and e.pin(c.launch) == (c.source,)
              and e.power(c.actuator) == (c.launch,),
              "the shaft is not fed by a unique physical slave")
        x, h, z = c.actuator
        door = x, h + 1, z - 1
        if e.power(door) != (c.launch,):
            rejected.append(dict(**detail, reason="raised hinge has another driver"))
            continue
        best = _fit(changed, c, partial)
        if best is None:
            rejected.append(dict(**detail, reason="no braced segment meets the demand"))
            continue
        saving, masks = best
        if saving == c.stages - 1:
            holder = SimpleNamespace(
                blocks=changed, tags={c.actuator: "return"}, classes={}, refresh=lambda: None,
                events=[dict(kind="column", source=c.actuator, receiver=c.bulb)],
            )
            actual = wallgrid.retrofit(holder)
            check(actual.get("converted") == 1 and actual["removed_observers"] == saving
                  and holder.events[0]["source"] == door, "standard wall emission disagreed")
        else:
            check(r.get("storage") == "locked_repeater" and "master" not in r,
                  "partial spine is only supported behind a single side-locked slave")
            _segment(changed, c, saving, masks, door)
        accepted.append(dict(**detail, reader=reader, door=door, saving_rt=saving,
                             retained=c.stages-saving, wall_height=len(masks)))
    delta = [[*p, original.get(p), changed[p]] for p in sorted(changed)
             if original.get(p) != changed[p]]
    check(set(original) <= changed.keys(), "the emitter removed an unrecorded physical block")
    return changed, dict(accepted=accepted, rejected=rejected, delta=delta)


class ReceiverExtractor(lvs.Extractor):
    """Reconstruct a contiguous upper wall and any retained lower observers."""

    def column(self, p, obs, pin, *, wall=False):
        if wall:
            return super().column(p, obs, pin, wall=True)
        top, stack = obs, []
        while self.kind(top) == "observer":
            check(self.facing(top) == lvs.UP, "return detector points away from the actuator")
            stack.append(top)
            top = lvs.shift(top, lvs.UP)
        if self.kind(top) != lvs.WALL:
            return super().column(p, obs, pin)
        check(len(stack) >= 2 and self.kind(pin) == "repeater"
              and self.dirs[pin] == lvs.SIDE["east"] and self.delay[pin] == 1
              and self.driven[lvs.shift(pin, lvs.SIDE["west"])] == [pin],
              "partial return lost its real output isolator")
        check(not any(q in self.observers for q in stack[1:]), "two readers share a return")
        self.observers.update(stack)
        door, cap, height = wallgrid.recover(self, top)
        launch = lvs.shift(cap, lvs.SIDE["west"])
        slave = lvs.shift(launch, lvs.SIDE["west"])
        check(lvs.conductor(self.kind(cap)) and self.power(door) == (launch,)
              and self.driven[cap] == [launch] and self.driven[launch] == [slave],
              "unbound partial-wall actuator")
        check(all(self.kind(q) == "repeater" and self.dirs[q] == lvs.SIDE["west"]
                  and self.delay[q] == 1 for q in (launch, slave)),
              "wrong direct-gated launch orientation or delay")
        check(slave in self.qpins and slave in self.locks and launch not in self.locks
              and self.pin(launch) == (slave,), "a physical slave is required")
        name = self.qpins[slave]
        check(name not in self.reg, "duplicated gated state")
        data, = self.pin(slave)
        self.reg[name] = dict(
            storage="locked_repeater", q=slave, slave=slave, d=data, lock=self.locks[slave],
            receiver=p, tap=door, observer=obs, column_height=len(stack), wall_height=height,
        )
        self.delay[p] = 2 + len(stack)
        self.inputs_by_device[p] = (slave,)


def verify(before, after, plan):
    """Bind all changed sites, all unmodified electrical arcs and all state cuts."""
    accepted = plan["accepted"]
    claimed = {c["reader"]: c for c in accepted}
    check(before.inputs == after.inputs and before.outputs == after.outputs
          and before.locks == after.locks and before.qpins == after.qpins
          and before.inputs_by_device == after.inputs_by_device
          and before.rec == after.rec and before.reg.keys() == after.reg.keys(),
          "a physical driver, sampled state, fixed port or electrical input changed")
    check(set(before.order) == set(after.order), "the physical graph gained an active endpoint")
    for q in before.order:
        expected = claimed[q]["saving_rt"] if q in claimed else 0
        check(before.delay.get(q, 0) - after.delay.get(q, 0) == expected,
              "the measured per-device timing change differs")
    for key, old in before.reg.items():
        new = after.reg[key]
        pin = old.get("receiver", old["q"])
        for k in ("q", "d", "slave", "master", "receiver", "observer", "lock", "gate"):
            check(old.get(k) == new.get(k), "another storage electrode was touched")
        if pin not in claimed:
            check(old.get("tap") == new.get("tap")
                  and old.get("column_height") == new.get("column_height")
                  and old.get("wall_height") == new.get("wall_height"), "unlisted return edit")
            continue
        c = claimed[pin]
        check(new["tap"] == c["door"] and new["column_height"] == c["retained"]
              and new.get("wall_height") == c["wall_height"]
              and new["slave"] == c["source"]
              and after.power(new["tap"]) == before.power(old["tap"]) == (c["launch"],),
              "a new passive return reads the wrong actual state")
    critical = {}
    for c in accepted:
        x, h, z = c["actuator"]
        critical[c["door"]] = lvs.TRAP
        for y in range(h + 1, h - c["saving_rt"] - 1, -1):
            critical[x, y, z] = lvs.WALL
    check(all(after.kind(q) == k for q, k in critical.items()), "missing physical actuator or post")
    for x, y, z, old, new in plan["delta"]:
        q = x, y, z
        check(before.b.get(q) == old and after.b[q] == new, "electrode inventory differs")
        if q not in critical:
            check(old is None and new == wallgrid.BRACE and any(
                critical.get(lvs.shift(q, d)) == lvs.WALL for d in lvs.SIDE.values()
            ), "changed site is not a brace on the new shaft")
    return dict(
        registers=len(after.reg), loads=len(after.order), real_posts=len(after.wall_uses),
        shortened=len(claimed), recovered_rt=sum(c["saving_rt"] for c in accepted),
        changes=len(plan["delta"]), growth=len(after.b)-len(before.b),
    )
