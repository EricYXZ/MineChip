"""Reconstruct the bounded read hold from the emitted electrodes."""
from __future__ import annotations

from graphlib import TopologicalSorter

from rededa.pnr import near_bank_lvs
from rededa.verify import lvs, levels, preview

from .address_capture import GUARD
from .short_bank_proof import _arm, check


def _raw(master):
    """Keep every real side lock, including those unrelated to stored data."""
    blocks = master.blocks.copy()
    pins = {}
    for name, socket in master.inputs.items():
        check(socket[2] == 0, "a capture input is not on the north edge")
        q = lvs.shift(socket, lvs.SIDE["north"])
        check(q not in blocks, "blocked address contact")
        pins[name] = q
        blocks[q] = "lever[face=wall,facing=north]"
    e = lvs.Extractor(dict(inputs=pins, outputs={}, clock=master.clock,
                           registers=master.registers), blocks)
    e.trace_devices()
    for name, socket in master.outputs.items():
        q, = e.driven[socket]
        e.outputs[name] = q
    return e


def _paths(e, endpoint, root, active, seen):
    """Identify the two arms by their parity, independent of coordinates."""
    def walk(q):
        delay = 0
        negative = False
        local = set()
        while q != root:
            check(q in active and q not in local and q not in e.locks,
                  "hold cone crosses an old device, a storage loop or a side gate")
            local.add(q)
            seen.add(q)
            check(e.kind(q) in lvs.TORCH | {"repeater"}, "non-static hold primitive")
            dt = int(e.prop(q, "delay", "1"))
            check(dt == e.delay[q] and 1 <= dt <= 4, "bad physical delay on hold lead")
            delay += dt
            negative ^= e.kind(q) in lvs.TORCH
            parents = e.pin(q)
            if len(parents) == 2:
                check(e.kind(q) == "redstone_torch", "incorrect summing junction")
                return delay, negative, parents, q
            check(len(parents) == 1, "unbound electrical control")
            q, = parents
        return delay, negative, (), root

    shared, inverted, parents, join = walk(endpoint)
    check(inverted and len(parents) == 2, "no self-releasing active-high hold")
    arms = {}
    for q in parents:
        dt, sign, other, _ = walk(q)
        check(not other and sign not in arms, "another merge or equal polarity at hold")
        arms[sign] = dt
    return arms[True] + shared, arms[False] + shared, join


def _arrival(e, contract, after):
    pins = {n: p for p, n in e.inputs.items()}
    signals = {pins[name]: (after, after, {name}) for name in contract.read_address}
    expected = set(contract.read_address)
    for p in e.order:
        parents = [signals[q] for q in e.inputs_by_device[p] if q in signals]
        if parents:
            d = e.delay[p]
            signals[p] = (min(r[0] for r in parents) + d, max(r[1] for r in parents) + d,
                          set().union(*(r[2] for r in parents)))
    for r in e.reg.values():
        lo, hi, support = signals[_arm(e, r["q"])[0]]
        check(lo == hi and support == expected, "read aperture has unequal or omitted literals")
    outputs = []
    for name in contract.outputs:
        lo, hi, support = signals[e.outputs[name]]
        check(lo == hi and support == expected, "read bank has unequal physical return paths")
        outputs.append(hi)
    return outputs


def inspect(master, trial, pair, contract, limits):
    """Independently check the unchanged native body and the only new side arcs."""
    check(master.inputs == trial.inputs and master.outputs == trial.outputs
          and master.registers == trial.registers
          and all(trial.blocks.get(p) == raw for p, raw in master.blocks.items()),
          "the native memory, Q cuts or external contacts changed")
    body = _raw(master)
    e = _raw(trial)
    old, physical = pair
    timing = near_bank_lvs._measure(master, old, physical)
    check(old.b == body.b and old.outputs == body.outputs, "the original electrical body differs")
    check(timing["width_rt"] == 4 and physical.stats["cts"]["skew_rt"] == 0,
          "incorrect physical write timing")
    for p, drivers in body.inputs_by_device.items():
        check(e.inputs_by_device[p] == drivers and e.delay[p] == body.delay[p],
              "hold leaks into a preexisting data or clock cone")
    check(all(e.locks.get(p) == r for p, r in body.locks.items()), "changed Q side driver")
    pins = {n: p for p, n in e.inputs.items()}
    capture = {}
    for key in contract.read_address:
        p = lvs.shift(trial.inputs[key], lvs.SIDE["south"])
        check(e.kind(p) == "repeater" and e.pin(p) == (pins[key],)
              and p not in body.locks and p in e.locks, "unlocked or displaced address bit")
        capture[p] = e.locks[p]
    check(set(capture) == set(e.locks) - set(body.locks) and len(capture) == len(set(capture.values())),
          "another control was added or aliased")
    active = set(e.inputs_by_device) - set(body.inputs_by_device)
    seen = set()
    pairs = {_paths(e, driver, pins[e.clock], active, seen) for driver in capture.values()}
    check(len(pairs) == 1 and active == seen, "skew, split pulse or orphan control")
    close, opened, join = pairs.pop()
    # Account for every new non-active voxel. A hidden filler or unrelated
    # side device cannot qualify as a support or powered junction.
    pads = set()
    for q in active:
        pads.add(lvs.shift(q, e.dirs[q]))
        if e.kind(q) == "repeater":
            pads.add(lvs.shift(q, lvs.DOWN))
            pads.add(lvs.shift(q, e.dirs[q], -1))
        else:
            pads.add(lvs.shift(q, lvs.UP))
    for q in set(trial.blocks) - set(master.blocks) - active:
        check(q in pads and (lvs.glass(e.kind(q)) or lvs.conductor(e.kind(q))),
              "unrelated voxel in the capture extension")
    clock = timing["clock_delay_rt"]
    first, last = limits["first_rt"], limits["last_rt"]
    half = limits["half_rt"]
    check(close + GUARD <= clock + first and opened >= clock + last + GUARD,
          "read address can move while transparent")
    check(2 <= opened - close < half - GUARD,
          "clock reversal can truncate or repeat the hold")
    current = _arrival(old, contract, opened - clock)
    check(timing["q_read_max_rt"] + 5 + GUARD < opened - clock,
          "storage movement overlaps the captured read")
    residual = 2 * half - 12 - max(current)
    check(residual > 0, "no remaining setup budget at the output electrode")
    return e, dict(
        scope="electrode only", clock_rt=clock, close_rt=close - clock,
        release_rt=opened - clock, hold_rt=opened-close, half_rt=half, join=join,
        setup_rt=opened - clock - last, contamination_rt=clock + first - close,
        low_high_slack_rt=half - (opened - close), remaining_rt=residual,
        output_rt=current, extra_devices=len(active),
        extra_blocks=len(trial.blocks)-len(master.blocks),
        write_width_rt=timing["width_rt"], skew_rt=physical.stats["cts"]["skew_rt"],
        state_bits=len(old.reg), address_locks=sorted(capture.items()),
        # Releasing STEP low still permits normal asynchronous reading.
        minimum_step_sample_gt=2*(clock + max(current) + GUARD),
    )


def devices(e, pair, contract, initial):
    """Rebuild active controls without fabricating an unlatched address in the image."""
    old, _ = pair
    base = {n: initial >> i & 1 for i, n in enumerate(contract.read_address)}
    values = levels.settled(old, base, {})
    levels.passive_levels(old, values)
    new = {q: tuple(r for r in parents if r not in values)
           for q, parents in e.inputs_by_device.items() if q not in values}
    for q in TopologicalSorter(new).static_order():
        values[q] = int(any(values[r] for r in e.pin(q))) ^ int(e.kind(q) in lvs.TORCH)
    check(all(not values[driver] for q, driver in e.locks.items() if q not in old.locks),
          "read gates are not transparent when idle")
    return preview.devices_for(e, values)
