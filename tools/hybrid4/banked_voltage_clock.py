"""Add a real positive-edge one-shot to the byte-write voltage memory.

The remaining array is extracted with the isolated strobe as a free pin.
Check every recovered equation against the assembled array and prove the
two physical propagation arms of the one-shot at the shared cut.
"""

from __future__ import annotations

from copy import deepcopy
from graphlib import TopologicalSorter
from itertools import product

from rededa.pnr import signal_strength as ss
from rededa.verify.hex import _number
from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import require

from . import lab_io as io, retained_ring
from .geometry import E, S, W


def attach(original):
    """Reuse the existing lower clock pin as the source of the positive pulse."""
    b = deepcopy(original)
    x, h, z = p = b.pins["clk"]
    require(b.blocks.pop(p) == "lever[face=ceiling,facing=north]", "unknown clock pin")
    b.pulse = p
    t = h - b.y - 1
    z -= 3
    b.block(x, z, t)
    b.pins["clk"] = b.put(x, z, "lever[face=ceiling,facing=north]", t-1)
    b.inputs[-1] = b.pins["clk"]
    b.put(x, z+1, "redstone_wall_torch[facing=south]", t)
    b.diode(x, z+2, S, t, delay=1)
    b.diode(x-1, z, W, t, delay=1)
    b.block(x-2, z, t)
    for d in (1, 2):
        b.diode(x-2, z+d, S, t, delay=2)
    b.block(x-2, z+3, t)
    b.diode(x-1, z+3, E, t, delay=1)
    b.block(x, z+3, t)
    b.put(x, z+3, "redstone_torch", t+1)
    return b


def validate(b, channels):
    """Independently trace the short inverting arm and the delayed true arm."""
    view = ss._Layout([(*p, raw) for p, raw in b.blocks.items()])
    require(view.controls == set(b.inputs), "unlisted clock driver")
    clock, pulse = b.inputs[-1], b.pulse
    control = {}
    todo = [pulse]
    while todo:
        p = todo.pop()
        if p in control:
            continue
        op, parents, _, delay = control[p] = view.equation(p)
        require(op in ("lever", "max", "torch", "repeater") and (op != "lever" or p == clock),
                "foreign drive on the shared strobe")
        todo.extend(parents)
    order = tuple(TopologicalSorter({p: eq[1] for p, eq in control.items()}).static_order())
    require(clock in control and order[-1] == pulse and control[pulse][0] == "torch",
            "unbound physical strobe")
    paths = {clock: [(0, 1)]}
    devices = {}
    for p in order:
        op, parents, _, delay = control[p]
        if p == clock:
            devices[p] = Device("source")
            continue
        require(len(parents) in ((1, 2) if op == "max" else (1,)), "invalid one-shot fan-in")
        paths[p] = [(d + delay, -sign if op == "torch" else sign)
                    for parent in parents for d, sign in paths[parent]]
        initial = _number(op, [devices[q].initial for q in parents], 0)
        devices[p] = Device("wire" if op == "max" else op, parents, (), max(delay, 1),
                            initial, prioritize=retained_ring._priority(b.blocks, p))
    require(sorted(paths[pulse]) == [(3, 1), (7, -1)] and not devices[pulse].initial,
            "expected one exact four-RT positive pulse")
    # A change is permitted at exactly one common boundary. Keep even
    # unused conductors and supports in the coverage check.
    covered = set(control)
    for channel in channels:
        require(channel.clock == pulse and set(channel.eq) & control.keys() == {pulse},
                "strobe enters the array through an undeclared side path")
        for point, eq in channel.eq.items():
            if point == pulse:
                continue
            require(view.equation(point) == eq, "one-shot altered a data, mask or address contact")
        covered.update(channel.eq)
    for p in set(b.blocks) - covered:
        up = ss._add(p, ss._UP)
        floor = up in view.controls and ss._add(up, view.at(up)[1]) == p
        require(view.at(p)[0] in ("solid", "glass") and up in covered and
                (view.at(up)[0] in ss._DIODES or floor), "orphan timing block")
    return devices


def sweep(b, branch):
    """Two consecutive pulses including a long manual high and a short recovery."""
    raw = []
    for high, low, reverse in product((8, 12, 24, 350, 476, 542, 4096), (8, 16, 476), (0, 1)):
        clock = b.inputs[-1]
        t = 1 + high + low
        drives = [(1, clock, 15), (1+high, clock, 0), (t, clock, 15), (t+high, clock, 0)]
        events = []

        class Watch:
            pulse_nodes = frozenset()

            def changed_at(self, net, p, value):
                if p == b.pulse:
                    events.append((net.now, value))

        devices = dict(sorted(branch.items(), reverse=reverse))
        net = Network(devices, monitor=Watch())
        observed = net.run(list(reversed(drives)) if reverse else drives, t+high+24)
        expected = [(a+d, v) for a in (1, t) for d, v in ((6, 15), (14, 0))]
        require(events == expected and not observed["pending"] and not observed["warning_counts"]
                and all(net.values[k] == dev.initial for k, dev in branch.items()),
                f"bad positive strobe for {high}/{low} GT: {events}")
        raw.append([high, low, reverse, events])
    return dict(cases=len(raw), minimum_high_gt=8, minimum_low_gt=8, width_rt=4,
                latency_rt=3, trace=io.sha(raw), observations=raw)
