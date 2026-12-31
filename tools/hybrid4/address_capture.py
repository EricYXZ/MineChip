"""An isolated positive-edge hold for the actual read-address entrance.

The normal clock input drives both arms. A short inverted arm and a longer
noninverting arm create one low gap at a strong junction. A single inverting
fork then holds all five existing first diodes. The late arm ends the hold
even if STEP remains high. At rest the bank still reads asynchronously.
No production mapping or bank format is modified by this experiment.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from graphlib import TopologicalSorter

from rededa.pnr import forest
from rededa.pnr.clocktree import EAST, NORTH, SOUTH, WEST
from rededa.pnr.sram import port

from .short_bank_proof import check
from .short_bank_wave import _restore

GUARD = 2


@dataclass(frozen=True)
class Wave:
    """Earliest change, latest final level and bounded response to one launch."""

    early: int
    late: int
    single: bool
    zero_interval: bool
    one_interval: bool
    rises: int
    falls: int


def _combine(parents, kind, delay):
    """Bound a pulse even when an input falls before a rising repeater tick.

    All real sources switch on the RT lattice. At a positive-width input
    pulse the last rise is at least one RT before the final fall. A delayed
    repeater can stretch that pulse to its own delay. For one-RT devices
    there is no extra term. An OR of inputs with contiguous low intervals
    also has one contiguous low interval. Inverters exchange the two bounds.
    """
    once = len(parents) == 1 and parents[0].single
    zero = all(p.zero_interval for p in parents)
    one = len(parents) == 1 and parents[0].one_interval
    up, down = sum(p.rises for p in parents), sum(p.falls for p in parents)
    if zero or one:
        up = down = 1
    else:
        up, down = min(up, down + 1), min(down, up + 1)
    if kind == "torch":
        up, down = down, up
        zero, one = one, zero
    stretch = delay - 1 if kind == "repeater" and not once else 0
    return Wave(min(p.early for p in parents) + delay,
                max(p.late for p in parents) + delay + stretch, once, zero, one, up, down)


def bounds(projection):
    """Recount the complete projected electrical cone, without reading stimuli."""
    devices, pins, sources = _restore(projection)
    reachable = set()
    stack = list(pins)
    while stack:
        q = stack.pop()
        if q not in reachable:
            check(q in devices, "missing physical address predecessor")
            reachable.add(q)
            stack.extend(devices[q].rear)
    check(reachable == devices.keys(), "unconnected source or address primitive")
    start = {}
    for q, (_, _, delay, early, late) in zip(sources, projection["sources"], strict=True):
        check(type(delay) is int and 1 <= delay <= 4 and early == 0 and late in (0, 4),
              "unknown launch window at a physical source")
        start[q] = Wave(delay + early, delay + late, True, True, True, 1, 1)
    signals = {}
    order = TopologicalSorter({q: d.rear for q, d in devices.items()}).static_order()
    worst_torch = 0
    merges = 0
    for q in order:
        d = devices[q]
        if q in start:
            check(not d.rear and not d.side and d.kind == "source", "uncut storage aperture")
            signals[q] = start[q]
            continue
        check(not d.side and d.rear and d.kind in {
            "observer", "wall", "bulb", "trapdoor", "repeater", "torch", "compare",
        }, "ambiguous or non-binary address primitive")
        parents = [signals[r] for r in d.rear]
        merges += int(len(parents) > 1)
        if d.kind in {"observer", "bulb", "wall", "trapdoor"}:
            check(len(parents) == 1 and parents[0].single, "unbounded toggle inside a return")
        if d.kind == "bulb":
            check(devices[d.rear[0]].kind == "observer", "non-observed copper input")
        delay = d.delay_rt if d.kind == "repeater" else int(d.kind in ("compare", "observer", "torch"))
        check(type(delay) is int and int(d.kind == "repeater") <= delay <= 4,
              "invalid physical delay")
        signals[q] = _combine(parents, d.kind, delay)
        if d.kind == "torch":
            worst_torch = max(worst_torch, signals[q].falls)
    period = projection["period_gt"]
    check(type(period) is int and period % 4 == 0 and period > 0, "nonintegral half-cycle")
    first = min(signals[q].early for q in pins)
    last = max(signals[q].late for q in pins)
    # No 60-GT burnout window may straddle two distinct launches.
    check(worst_torch < 8 and (period // 2 - max(x.late - x.early for x in signals.values())) > 30,
          "the address cone lacks a static no-burnout bound")
    return dict(
        first_rt=first, last_rt=last, half_rt=period // 4, max_falls=worst_torch,
        sources=len(sources), devices=len(devices), merges=merges,
        contacts=[(signals[p].early, signals[p].late) for p in pins],
    )


def _delay_line(board, points, total):
    lengths = [sum(abs(x - y) for x, y in zip(a, b, strict=True)) // 2
               for a, b in zip(points, points[1:])]
    extra = total - sum(lengths)
    check(0 <= extra <= 3 * sum(lengths), "clock delay falls outside the physical route")
    for p, q, length in zip(points, points[1:], lengths):
        add = min(extra, 3 * length)
        forest.segment(board, p, q, length + add)
        extra -= add
    check(extra == 0, "unrealized pulse delay")


def _fan(board, head, contacts):
    """Three equal seven-RT wings, followed by one side diode per data bit."""
    mid, y, z = head
    locations = [contacts[i][0] + 2 for i in (0, 2, 4)]
    check(locations == [mid - 8, mid, mid + 8] and z == 6, "unexpected receiver pitch")
    for x in locations:
        if x != mid:
            forest.segment(board, head, (x, y, z), 4)
        board.diode((x, y, 5), NORTH, "support_clock", delay=4 if x == mid else 1)
        board.solid((x, y, 4), "clock")
        board.diode((x, y, 3), NORTH, "support_clock", delay=2 if x == mid else 1)
        board.diode((x, y, 2), NORTH, "support_clock")
        board.solid((x, y, 1), "clock")
    for i, (x, h, z) in enumerate(contacts):
        check(y == h and z == 0, "read address entrance is not planar")
        dx = 1 if i % 2 == 0 else -1
        board.diode((x + dx, y, 1), WEST if dx > 0 else EAST, "support_clock")


def build(master, limits, *, guard=GUARD):
    """Add a self-releasing hold under the existing address and write rails."""
    a = master.spec
    check(a.addr_bits == 5 and master.aligned and not any(
        q is not None for q in a.read_taps
    ) and a.clock_pad_rt == 0, "requires five aligned inputs and the terminal collector")
    check(type(guard) is int and guard >= GUARD, "insufficient settling margin")
    contacts = sorted(master.inputs[port("raddr", i, a.addr_bits)] for i in range(a.addr_bits))
    cx, clock_y, z = master.inputs[master.clock]
    # The shared write enable runs in the same plane as the clock socket.
    # Two true inversions clear that rail before turning west.
    lead_lifts = 2
    base = clock_y + 2 * lead_lifts
    mid, top = contacts[2][0] + 2, contacts[0][1]
    # A slimmer data deck can shift the low write decoder under the
    # preferred vertical return. Search only clear, even X electrodes.
    columns = [x for x in range(mid + 12, mid, -2)
               if all((x, h, 4) not in master.blocks for h in range(base, top - 1))]
    check(bool(columns), "no return aperture clear of the write mask")
    fork = columns[0]
    height = top - base
    check(z == 0 and cx > fork + 2 and height >= 8 and height % 4 == 0,
          "no positive clock spine under this bank")
    lifts = height // 2 - 1
    tail = lifts + (fork - mid) // 2 + 2 + 7 + 1
    aperture = master.clock_delay_rt
    # Hold starts before any state can contaminate this address. Choosing
    # the latest legal common delay shortens the required return track.
    steps = (cx - fork) // 2
    common = min(4 * steps, aperture + limits["first_rt"] - guard - 3 - tail - lead_lifts)
    check(common >= steps, "address changes before the earliest available hold")
    slow = aperture + limits["last_rt"] + guard - common - tail - lead_lifts
    west = fork - 4
    turns = [u for u in range(fork + 4, cx - 3, 2) if u - fork + 10 <= slow <= 4 * (u - fork + 10)]
    check(bool(turns), "late release needs a longer isolated west track")
    east = min(turns)
    check(slow - 3 >= 2 and slow - 3 + guard < limits["half_rt"],
          "one phase of CLK is shorter than the intended hold")
    trial = deepcopy(master)
    trial.tag, trial.role = "CAPTURE.LEAD", "clock"
    root = fork, base, 0
    departure = forest.rise(trial, trial.inputs[trial.clock], lead_lifts)
    forest.segment(trial, departure, root, common)
    trial.tag = "CAPTURE.FAST"
    trial.wall_torch((fork, base, 1), SOUTH)
    for offset in (2, 3):
        trial.diode((fork, base, offset), SOUTH, "support_clock")
    trial.tag = "CAPTURE.SLOW"
    join = fork, base, 4
    _delay_line(trial, [
        root, (west, base, 0), (west, base, 8), (east, base, 8), (east, base, 4), join,
    ], slow)
    trial.tag = "CAPTURE.LOCK"
    elevated = forest.rise(trial, join, lifts)
    forest.segment(trial, elevated, (mid, top - 2, 4), (fork - mid) // 2)
    for i in range(2):
        trial.wall_torch((mid, top - 2 + i, 5 + i), SOUTH)
        trial.solid((mid, top - 1 + i, 5 + i), "gate")
    _fan(trial, (mid, top, 6), contacts)
    trial.refresh()
    check(trial.low == master.low and trial.high == master.high, "hold expands the bank bounds")
    return trial
