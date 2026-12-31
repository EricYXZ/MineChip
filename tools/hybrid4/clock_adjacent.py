"""Detached experiment: neighbouring, independently timed M/S locks.

On this four-diode native FF, the old M -> relay -> S -> launch is
replaced by M -> S -> powered solid -> launch. The solid belongs to S
alone. The D input, tap, source, receiver, launch delay and both clock
phases must remain equal. A real one-RT propagation interval separates
the master's falling-edge release from the next possible slave data
transition. The previous cell's extra relay cannot be counted as margin.

This is an alternate *offline extractor* and not part of production LVS.
"""

from __future__ import annotations

from collections import Counter

from rededa.pnr import near_bank_lvs, wallgrid
from rededa.verify import lvs
from . import clock_leaf as leaf
from .clock_leaf import require


def _available(e, p):
    return e.kind(p) == "air" and not e.driven.get(p)


def _support(e, changes, p):
    q = lvs.shift(p, lvs.DOWN)
    if _available(e, q):
        changes[q] = "glass"
    else:
        require(
            lvs.glass(e.kind(q)) or lvs.conductor(e.kind(q)),
            q, "new side lock has no reusable solid support",
        )


def _free(e, changes, p):
    """Only remove a glass bed if no other geometry relies on that glass."""
    q = lvs.shift(p, lvs.DOWN)
    if lvs.glass(e.kind(q)) and all(
        e.kind(n := lvs.shift(q, d)) != lvs.WALL
        and not (e.kind(n) == "observer" and lvs.shift(n, e.facing(n)) == q)
        for d in lvs.DIRECTIONS
    ):
        changes[q] = None


def _safe(e, p, excepted):
    for d in lvs.DIRECTIONS:
        q = lvs.shift(p, d)
        if q not in excepted:
            require(
                e.kind(q) not in (lvs.TRAP, lvs.BULB, lvs.LAMP, lvs.RAIL, lvs.WALL)
                and not (e.kind(q) == "observer" and lvs.shift(q, e.facing(q)) == p)
                and not (q in e.dirs and lvs.shift(q, e.dirs[q]) == p)
                and not (d == lvs.UP and lvs.conductor(e.kind(q))),
                p, "new phase contact would have an unrelated load",
            )


def propose(e, site, counts):
    """Map only an isolated native two-phase clock and its relay cell."""
    leaf._initial(e, site, counts)
    at = site.at
    ml, sl = site.locks
    new_s, new_l = at(1, 0, 0), at(1, 0, 1)
    launch = at(3, 0, 0)
    leaf._pure(e, new_s, "repeater", (site.master,), 1, counts)
    require(
        e.pin(site.slave) == (new_s,) and e.delay[site.slave] == e.delay[site.master] == 1
        and e.kind(launch) == "repeater" and e.pin(launch) == (site.slave,)
        and counts[site.slave] == 1 and _available(e, new_l)
        and e.dirs[new_s] == e.dirs[site.slave]
        and e.dirs[launch] == e.dirs[site.slave]
        and launch not in e.locks,
        site.slave, "extra slave tap, shifted launcher or occupied adjacent lock",
    )
    changes = {
        new_s: e.b[site.slave], site.slave: "cyan_concrete",
        new_l: e.b[sl], sl: None,
    }
    _support(e, changes, new_l)
    _free(e, changes, sl)
    _safe(e, site.slave, {new_s, launch, sl})
    torch = f"redstone_wall_torch[facing={leaf._name(site.axis)}]"
    if site.common:
        # The old eastward driver fed a solid and then a wall inverter.
        # Move this inverter to the shared input. If the previous diode is
        # on axis, move the existing positive arm one block inboard.
        left, arm, body, old_torch = at(0, 0, 2), at(1, 0, 3), at(2, 0, 3), at(2, 0, 2)
        next_arm = at(1, 0, 2)
        require(_available(e, next_arm), next_arm, "overlapping phase riser")
        require(
            counts[left] == 1 and e.pin(left) == e.pin(arm) == (site.trunk,)
            and e.driven[body] == [arm], body, "shared slave arm is not private",
        )
        changes.update({body: None, old_torch: None})
        _free(e, changes, arm)
        if (
            site.trunk == at(0, 0, 4)
            and e.kind(site.trunk) == "repeater"
            and e.dirs[site.trunk] == site.back
            and counts[site.trunk] == 2
        ):
            inlet = at(0, 0, 3)
            changes.update({arm: None, inlet: e.b[left], left: e.b[inlet], next_arm: torch})
            _support(e, changes, inlet)
            _free(e, changes, left)
            _safe(e, next_arm, {left, new_l, old_torch, arm})
            variant = "advanced"
        else:
            changes.update({arm: torch, next_arm: e.b[left]})
            _support(e, changes, next_arm)
            _safe(e, arm, {at(0, 0, 3), body, next_arm})
            variant = "shared"
    else:
        next_arm = at(1, 0, 2)
        require(_available(e, next_arm), next_arm, "occupied horizontal phase link")
        changes.update({
            at(1, -2, 2): None, at(1, -1, 2): None, at(2, -1, 2): None,
            at(2, 0, 2): None, next_arm: torch,
        })
        _safe(e, next_arm, {new_l, at(0, 0, 2), at(2, 0, 2)})
        variant = "standing"
    return variant, changes


def check_local(e, site):
    """Two unary clock legs must still reach opposite levels at the same instant."""
    at = site.at
    ml, sl = e.locks[site.master], e.locks[at(1, 0, 0)]
    require(
        ml == site.locks[0] and sl == at(1, 0, 1)
        and site.slave not in e.locks and e.pin(at(1, 0, 0)) == (site.master,)
        and e.driven[site.slave] == [at(1, 0, 0)]
        and e.pin(at(3, 0, 0)) == (at(1, 0, 0),)
        and e.delay[site.master] == e.delay[at(1, 0, 0)] == 1
        and lvs.conductor(e.kind(site.slave))
        and e.kind(site.slave) not in (lvs.LAMP, lvs.TIE),
        site.master, "incorrect M-to-S path, shared Q landing or extra time",
    )
    equivalent = leaf.Leaf(
        site.master, at(1, 0, 0), site.axis, site.back, site.trunk, site.common,
    )
    return leaf.transfer(e, equivalent, endpoints=(ml, sl))


class Extractor(lvs.Extractor):
    """Recover the alternative column directly from real post-edit blocks.

    Only the proposed read electrodes are supplied. Data, state, locks,
    actuator, all wall columns and the delay are recovered afresh.
    """

    def __init__(self, layout, blocks, changed):
        self.adjacent = frozenset(changed)
        super().__init__(layout, blocks)

    def decode_receiver(self, reader):
        if reader not in self.adjacent:
            return super().decode_receiver(reader)
        shift = lvs.shift
        axis = self.dirs[reader]
        bulb = shift(reader, axis)
        pin = shift(reader, axis, -1)
        landing = shift(pin, axis, -1)
        require(
            self.kind(bulb) == lvs.BULB and len(self.power(bulb)) == 1
            and self.kind(pin) == "repeater" and self.dirs[pin] == axis
            and self.delay[pin] == 1 and pin not in self.locks
            and self.driven[pin] == [reader] and self.driven[landing] == [pin]
            and landing in self.qpins and self.prop(reader, "mode", "compare") == "compare",
            reader, "native feedback electrode missing",
        )
        first, = self.power(bulb)
        sensor = first
        count = 0
        while self.kind(sensor) == "observer":
            require(
                self.facing(sensor) == lvs.UP and sensor not in self.observers
                and (count or shift(sensor, lvs.DOWN) == bulb),
                sensor, "shared, reversed or misaligned observer",
            )
            self.observers.add(sensor)
            count += 1
            sensor = shift(sensor, lvs.UP)
        require(count > 0, first, "missing real return observer")
        height = 0
        if self.kind(sensor) == lvs.WALL:
            require(count == 1, first, "more than one observer under folded return")
            door, cap, height = wallgrid.recover(self, sensor)
        else:
            door, cap = sensor, shift(sensor, lvs.SIDE["north"])
        def at(i):
            return shift(cap, axis, -i)
        master, slave, launch = at(4), at(3), at(1)
        require(
            self.kind(door) == lvs.TRAP and self.power(door) == (launch,)
            and lvs.conductor(self.kind(cap)) and self.driven[cap] == [launch]
            and all(self.kind(p) == "repeater" and self.dirs[p] == leaf._neg(axis)
                    for p in (master, slave, launch))
            and all(p in self.locks and self.delay[p] == 1 for p in (master, slave))
            and master not in self.qpins and slave not in self.qpins
            and self.pin(slave) == (master,)
            and set(self.driven[slave]) == {master, self.locks[slave]}
            and len(self.pin(master)) == 1 and lvs.conductor(self.kind(at(5)))
            and lvs.conductor(self.kind(at(2))) and self.kind(at(2)) not in (lvs.LAMP, lvs.TIE)
            and self.driven[at(2)] == [slave] and self.pin(launch) == (slave,)
            and launch not in self.locks and (height or self.delay[launch] == 1),
            master, "invalid launch or adjacent data aperture",
        )
        reg = dict(q=reader, master=master, slave=slave, d=self.pin(master)[0],
                   tap=door, observer=first, column_height=count)
        if height:
            reg["wall_height"] = height
        if self.delay[launch] > 1:
            reg["return_shift_rt"] = self.delay[launch] - 1
        name = self.qpins[landing]
        require(name not in self.reg, reader, "aliased state")
        self.reg[name] = reg
        self.rec[reader] = bulb, first
        self.delay[reader] = self.delay[slave] + self.delay[launch] + count + 1
        self.inputs_by_device[reader] = ()


def _normalized(e):
    return {
        k: (r.get("d"), r.get("master"), r.get("tap"), r.get("observer"),
            r.get("receiver"), r.get("column_height"), r.get("wall_height"),
            r.get("master_rt"), r.get("slave_rt"), r.get("open_rt"),
            r.get("close_rt"), r.get("hold_rt"))
        for k, r in e.reg.items()
    }


def timing(e):
    """Reapply bank setup/hold with the shorter true falling-edge margin."""
    near_bank_lvs._cut(e)
    wave = near_bank_lvs._Clock(e)
    tree = near_bank_lvs._timing(e, wave)
    for r in e.reg.values():
        if "master" in r:
            require(
                r["master_rt"] + e.delay[r["master"]] > r["slave_rt"],
                r["master"], "single-stage master release could overtake slave closure",
            )
    near_bank_lvs._presets(e)
    return _normalized(e), {k: v for k, v in tree.items() if k != "devices"}


def study(layout):
    """Build an alternate sparse physical image, then redo timing from scratch."""
    from .clock_trial import _boundary, _construct, _fixes, _hash

    blocks = lvs.layout_blocks(layout)
    e = _construct(layout, blocks)
    counts = Counter(p for fan in e.inputs_by_device.values() for p in fan)
    chosen = {}
    edits = {}
    blocked = set()
    excluded = []
    for r in sorted((r for r in e.reg.values() if "master" in r), key=lambda r: r["master"]):
        try:
            site = leaf.locate(e, r["master"], r["slave"])
            before = leaf.transfer(e, site)
            variant, patch = propose(e, site, counts)
            require(
                r["q"] in e.rec and site.at(3, 0, 0) in e.power(r["tap"])
                and not (patch.keys() & blocked),
                site.master, "not an isolated native Q path",
            )
        except lvs.RuleError as err:
            excluded.append(dict(master=r["master"], error=err.info))
            continue
        chosen[r["q"]] = site, before, variant
        edits.update(patch)
        blocked.update(patch)
        blocked.update(before["probes"])
        for p in patch:
            blocked.update(lvs.shift(p, d) for d in lvs.DIRECTIONS)
    # A launch drives exactly the same cap. Its immediate source changes
    # from the old slave to the adjacent slave via a real powered solid.
    inside = set(edits) | {
        p for site, _, _ in chosen.values() for p in (site.at(3, 0, 0), site.locks[0])
    }
    fixed = _boundary(e, inside)
    before_regs, before_clock = timing(e)
    del e, counts
    old_count = len(blocks)
    originals = [[*p, blocks.get(p)] for p in sorted(edits)]
    for p, material in edits.items():
        if material is None:
            del blocks[p]
        else:
            blocks[p] = material
    trial = Extractor(layout, blocks, changed=chosen)
    trial.trace_devices()
    require(fixed == _boundary(trial, inside), None, "unowned device or terminal changed")
    evidence = []
    for reader, (site, before, variant) in chosen.items():
        after = check_local(trial, site)
        require(
            before["levels"] == after["levels"] and after["calls"] <= before["calls"]
            and after["changes"] <= before["changes"],
            site.master, "phase changed or cost increased",
        )
        evidence.append(dict(
            reader=reader, master=site.master, old_slave=site.slave, slave=site.at(1, 0, 0),
            variant=variant, launch=site.at(3, 0, 0), trunk=site.trunk,
            before=before["clocks"], after=after["clocks"],
            calls_saved=before["calls"] - after["calls"],
            writes_saved=before["changes"] - after["changes"],
            endpoint_sha256=_hash(sorted(after["probes"].items())),
        ))
    after_regs, after_clock = timing(trial)
    require(before_regs == after_regs and before_clock == after_clock, None,
            "capture, hold, Q return or output timing was not preserved")
    return dict(
        format="minechip/offline-adjacent-locks-1",
        status="SCREENED" if evidence else "NO_FIT",
        measurement="detached topology check only, no candidate Java throughput",
        paired_bits=len(chosen) + len(excluded),
        replaced=len(chosen),
        replacements=dict(sorted(Counter(t["variant"] for t in evidence).items())),
        timing=after_clock,
        aperture_sha256=_hash(sorted(after_regs.values(), key=repr)),
        unmodified_boundary_sha256=fixed,
        added_comparator_entities=0,
        blocks_before=old_count, blocks_after=len(blocks),
        removed_data_relays=len(evidence), min_falling_hold_rt=1,
        projected_calls_saved=sum(x["calls_saved"] for x in evidence),
        projected_writes_saved=sum(x["writes_saved"] for x in evidence),
        legs=evidence, excluded=excluded, original=originals, edits=_fixes(edits),
    )
