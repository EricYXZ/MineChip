"""Optional offline compensation of actual, registered read address launches.

Unrelated or reconvergent inputs, uncertain launch windows and an exhausted
diode budget are rejected. No test vector is used to infer a latency. This
module never changes an installed array, a proof file or the placer.
"""

from __future__ import annotations

from copy import deepcopy

from rededa.pnr import near_bank_lvs
from rededa.verify import hybrid_timing, lvs

from .short_bank_proof import _arm, check


def launches(e, mapping, contract):
    """Recover every physical signed route from its stored Q to the actual bank pin."""
    states = {r["q"]: r for r in e.reg.values()}
    readers = {r["receiver"]: r for r in e.reg.values() if "receiver" in r}
    windows, _, _, launch = hybrid_timing._capture(e, e.order, e.inputs_by_device, None)
    result = []
    for key in contract.read_address:
        socket = tuple(mapping["inputs"][key])
        check(len(e.driven[socket]) == 1, "read inlet is floating or has a second source")
        pin, = e.driven[socket]
        sign = 1
        path = []
        seen = set()
        at = pin
        while at not in states:
            check(at not in seen, "loop in the address arm")
            seen.add(at)
            kind = e.kind(at)
            if at in e.rec:
                sources, delay, _ = hybrid_timing._return(e, at, readers.get(at))
                check(tuple(e.inputs_by_device[at]) == tuple(sources) or any(
                    link["reader"] == at for link in e.toggle_copies.values()
                ), "changed physical copy electrode")
            else:
                check(kind in lvs.TORCH | {"repeater"} and at not in e.locks,
                      "a read address is not a pure registered forward path")
                sources = e.pin(at)
                delay = int(e.prop(at, "delay", "1"))
                check(delay == e.delay[at], "phase does not match component timing")
                if kind in lvs.TORCH:
                    sign = -sign
            check(len(sources) == 1, "a reconvergent address cannot be balanced as a wire")
            path.append((at, kind, delay))
            at, = sources
        register = states[at]
        check("master" in register and windows[at] == (launch, launch),
              "address is not on an exactly timed master/slave launch")
        if at in e.rec:
            pins, delay, _ = hybrid_timing._return(e, at, register)
            check(not pins and delay == e.delay[at], "incorrect stored return delay")
        else:
            check(at == register["slave"] and e.kind(at) == "repeater",
                  "unverified register branch point")
            delay = int(e.prop(at, "delay", "1"))
            check(delay == e.delay[at], "stored source delay changed")
        path.append((at, e.kind(at), delay))
        result.append(dict(
            pin=pin, electrode=socket, source=at, polarity=sign,
            delay_rt=sum(item[2] for item in path), aperture_rt=launch, path=path,
        ))
    check(len({r["source"] for r in result}) == len(result), "aliased read address bits")
    return result


def _arms(e, pin, socket):
    """Recover the complementary literals and only their three untapped diodes."""
    x, y, z = socket
    first = x, y, z+1
    check(e.kind(first) == "repeater" and e.pin(first) == (pin,) and first not in e.locks,
          "missing preliminary address repeater")
    arms = []
    for u in (x-2, x, x+2):
        points = tuple((u, y+4, z+offset) for offset in (3, 5, 7))
        if not all(e.kind(q) == "repeater" and e.dirs[q] == lvs.SIDE["north"]
                   and q not in e.locks for q in points):
            continue
        point = points[0]
        path = set()
        while point not in path and point not in e.inputs:
            path.add(point)
            sources = e.inputs_by_device.get(point, ())
            if len(sources) != 1:
                break
            point, = sources
        if point != pin:
            continue
        check(first in path and all(e.pin(q) == (previous,) for previous, q in zip(points, points[1:])),
              "nonprivate literal or disabled address chain")
        arms.append(points)
    check(len(arms) == 2, "expected distinct true and complemented read rails")
    return first, arms


def plan(master, contract, delays):
    """Use at most twelve RT of differential tuning on four real approach stages."""
    check(not getattr(master, "shared_read", False), "shared rails require the pre-fork diode budget")
    check(len(delays) == len(contract.read_address)
          and all(type(n) is int and n >= 0 for n in delays), "invalid read input times")
    old, before = near_bank_lvs._probe(master)
    table = {name: p for p, name in old.inputs.items()}
    target = max(n + 2*i for i, n in enumerate(delays))
    trial = deepcopy(master)
    fixes = []
    for i, key in enumerate(contract.read_address):
        margin = target - (delays[i]+2*i)
        check(0 <= margin <= 12, "the read delay cannot fit the physical approach")
        common, arms = _arms(old, table[key], master.inputs[key])
        shared = max(0, margin-9)
        settings = {common: 1+shared}
        for arm in arms:
            budget = margin - shared
            for point in arm:
                use = min(3, budget)
                settings[point] = 1 + use
                budget -= use
            check(budget == 0, "unallocated address delay")
        for q, delay in settings.items():
            previous = old.delay[q]
            if previous != delay:
                raw = trial.blocks[q]
                revised = raw.replace("delay=" + str(previous), "delay=" + str(delay))
                check(revised != raw, "address repeater delay is not editable")
                trial.blocks[q] = revised
                fixes.append((q, previous, delay))
    current, after = near_bank_lvs._probe(trial)
    check(before.graph == after.graph and before.stats["cts"] == after.stats["cts"],
          "timing compensation changed storage or logic")
    hi, lo, support = {}, {}, {}
    for key, arrival in zip(contract.read_address, delays, strict=True):
        hi[table[key]] = lo[table[key]] = arrival
        support[table[key]] = {key}
    expected = set(contract.read_address)
    for q in current.order:
        parents = [p for p in current.inputs_by_device[q] if p in hi]
        if parents:
            support[q] = set().union(*(support[p] for p in parents))
            hi[q] = max(hi[p] for p in parents) + current.delay[q]
            lo[q] = min(lo[p] for p in parents) + current.delay[q]
    for r in current.reg.values():
        mask, _ = _arm(current, r["q"])
        check(support.get(mask) == expected and lo[mask] == hi[mask],
              "physical mismatch inputs remain skewed or incomplete")
    outputs = [(lo[q], hi[q]) for q in current.outputs.values()]
    if not any(t is not None for t in master.spec.read_taps):
        check(all(a == b for a, b in outputs), "unbalanced terminal read merge")
    return trial, dict(
        status="SCREENED", incoming_rt=list(delays), edits=fixes,
        address_target_rt=target, envelopes=outputs, controls=len(current.reg),
    )
