"""Recover a direct copper storage cell and its level-sensitive pulse mask."""

from __future__ import annotations
from graphlib import CycleError, TopologicalSorter
from .. import lvs


def extract(e):
    expect = lvs.expect
    expect(
        not e.oscillator
        and len(e.qpins) == len(e.outputs) == len(e.bulb_reads) == 1
        and not e.sample_pins
        and not e.rec
        and not e.layout.get("events")
        and not any(k in (lvs.RAIL, lvs.TRAP, lvs.WALL, "observer") for k in e.kinds.values()),
        "BULB.SCOPE",
        None,
        "one externally clocked copper bit required",
    )
    read, q = next(iter(e.bulb_reads.items()))
    expect(
        {p for p, k in e.kinds.items() if k == lvs.BULB} == {q} and q in e.qpins,
        "BULB.COUNT",
        q,
        "unbound or duplicated storage",
    )
    if "initial_state" not in e.layout:
        expect(
            not e.layout.get("idle_state", {}).get(e.qpins[q])
            and e.prop(q, "lit", "false") == e.prop(q, "powered", "false") == "false",
            "FF.INIT",
            q,
            "a bulb without a preset must be off and unpowered",
        )
    (lamp,) = e.outputs.values()
    sources = e.power(q)
    expect(len(sources) == 1, "BULB.CLOCK", q, "storage requires one isolated pulse source")
    gate = sources[0]
    edges = e.inputs_by_device
    expect(
        e.clock in e.inputs.values() and len(e.inputs) <= 3,
        "BULB.PIN",
        gate,
        "missing STEP or too many pins",
    )
    clk = next(pos for pos, name in e.inputs.items() if name == e.clock)
    try:
        e.order = tuple(TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise lvs.RuleError("BULB.LOOP", q, "cycle outside the storage cut") from exc
    expect(set(e.order) == set(edges), "BULB.OPEN", q, "unmodeled device")
    path = dict(storage="copper_bulb", q=q, read=read, gate=gate)
    e.clocks = {clk: 1}

    def clock_route(p):
        delay = 0
        while p != clk:
            expect(
                e.kind(p) == "repeater" and p not in e.locks and len(edges[p]) == 1,
                "BULB.PHASE",
                p,
                "clock must be a non-inverting repeater chain",
            )
            e.clocks[p] = 1
            delay += e.delay[p]
            p = edges[p][0]
        return delay

    if gate in e.subtract:
        rear, mask = edges[gate]
        expect(set(e.locks) == {mask}, "BULB.LOCK", mask, "pulse mask needs an exclusive side lock")
        high = clock_route(rear)
        lock = clock_route(e.locks[mask])
        # The sampled mask cannot change until the capture clock has gone
        # low at the gate. On the rise it must lock before changed Q can
        # return, even through a shortest-path comparator.
        expect(high < lock <= high + 1, "BULB.WINDOW", mask, "unsafe write or release phase")
        arrival = high + 1
        path.update(
            mask=mask,
            lock_driver=e.locks[mask],
            mask_lock_rt=lock,
            hold_rt=lock + e.delay[mask] - high,
        )
        e.clocks[gate] = 1
    else:
        expect(
            not e.locks and e.kind(gate) == "repeater",
            "BULB.CLOCK",
            gate,
            "expected a restored STEP path",
        )
        arrival = clock_route(gate)
    path["gate_rt"] = arrival
    for p, parents in edges.items():
        if p not in e.clocks:
            expect(not e.clocks.keys() & set(parents), "BULB.LEAK", p, "clock used as data")
    reachable = set()
    stack = [lamp, gate, *e.locks.values()]
    while stack:
        p = stack.pop()
        if p not in reachable:
            reachable.add(p)
            stack.extend(edges[p])
    expect(
        reachable == set(edges) and read in reachable,
        "BULB.ORPHAN",
        q,
        "unobserved storage or unrelated circuit",
    )
    e.arr = {}
    prev = {}
    for p in e.order:
        parent = max(edges[p], key=e.arr.get, default=None)
        prev[p] = parent
        e.arr[p] = arrival if p == q else e.arr.get(parent, 0) + e.delay.get(p, 0)
    e.critical = []
    end = max(e.order, key=e.arr.get)
    while end is not None:
        e.critical.append([*end, e.kind(end)])
        end = prev[end]
    e.critical.reverse()
    e.reg[e.qpins[q]] = path
    return e.netlist()


def next_bit(r, ids, alloc):
    """Power transition toggles once, Q' = Q xor !mask. No truth is read from RTL."""
    gate = r["gate"]
    q = ids[r["q"]]
    inv = alloc(gate, "NOT", [q])
    if "mask" not in r:
        return inv
    mask = ids[r["mask"]]
    flipped = alloc(gate, "NOT", [alloc(gate, "OR", [q, mask])])
    kept = alloc(gate, "NOT", [alloc(gate, "OR", [inv, alloc(gate, "NOT", [mask])])])
    return alloc(gate, "OR", [flipped, kept])


def check_window(layout, physical, period):
    """Check both Q values and every pair of setup and high-phase data words.

    The physical Boolean graph determines the expected change, independently
    of the event engine. The RTL-to-graph miter is checked separately.
    """
    from itertools import product
    from .preview import preview

    ((name, path),) = physical.stats["clock_paths"].items()
    (output,) = layout["outputs"]
    controls = [key for key in layout["inputs"] if key != layout["clock"]]
    edge = 2 * path["gate_rt"]
    probes = (path["gate"], path["q"])
    cases = writes = 0
    for bits in product((0, 1), repeat=2 * len(controls) + 1):
        start = dict(zip(controls, bits))
        high = dict(zip(controls, bits[len(controls) :]))
        q = bits[-1]
        state = {name: q}
        expected = physical.values(start, state)["next"][name]
        toggle = expected != q
        # Change D/en immediately after the lock can be observed. A second
        # transition one GT before falling checks early release and retrigger.
        trace = preview(
            layout,
            state=state,
            probes=probes,
            stimulus=[
                dict(gt=0, inputs=start),
                dict(gt=period, inputs={layout["clock"]: 1}),
                dict(gt=period + edge + 1, inputs=high),
                dict(gt=3 * period - 1, inputs=start),
                dict(gt=3 * period, inputs={layout["clock"]: 0}),
            ],
            until=4 * period,
        )

        def transitions(point):
            key = ",".join(map(str, point))
            frames = trace["samples"]
            return [
                (b["gt"], b["signals"][key])
                for a, b in zip(frames, frames[1:])
                if a["signals"][key] != b["signals"][key]
            ]

        pulse = [(period + edge, 15), (3 * period + edge, 0)] if toggle else []
        change = [(period + edge, 15 * expected)] if toggle else []
        lvs.expect(
            transitions(probes[0]) == pulse
            and transitions(probes[1]) == change
            and not trace["warning_counts"]
            and trace["final_outputs"][output] == expected,
            "BULB.GLITCH",
            probes[0],
            f"wrong pulse, hold or release at {q=}, {start=}, {high=}",
        )
        cases += 1
        writes += int(toggle)
    return dict(
        status="PASS",
        scope="offline-gt",
        cases=cases,
        writes=writes,
        suppressed=cases - writes,
        gate_delay_gt=edge,
        high_gt=2 * period,
    )
