"""A physical make-before-break aperture for the four-comparator v10 loop.

A local, qualified active-high word pulse feeds three branches. The middle
one suppresses retention. The other two meet in a strong block below the
write inhibit. Their overlap extends the write aperture by one RT at each
end without widening the input pulse or adding a state bit. This is an
isolated one-row experiment. Its one-bit address is not an array decoder.
"""

from __future__ import annotations

from graphlib import TopologicalSorter
from itertools import product

from rededa.pnr import signal_strength as ss
from rededa.verify.hex import _number
from rededa.verify.ticks import Device
from tools.weave3_micro.meter import require

from . import lab_io as io
from . import mem_extract
from . import retained_ring as rr
from .geometry import Tiles, E, W, N, S


def station():
    """One retention loop and local pulse envelope, with a mismatch input."""
    b = Tiles()
    b.diode(0, -1, S, delay=1)
    b.tap("write", b.diode(0, 0, E, sub=True))
    b.tap("q", b.block(1, 0))
    b.diode(2, 1, N, delay=1)
    b.tap("feedback", b.diode(2, 0, W, sub=True))
    b.line([(1, 0), (1, -2), (3, -2), (3, 0)])

    b.block(-6, 2, -4)
    b.rise(-6, 2, -4, 2)
    b.tap("word", b.wire(-6, 2, E, 2, -2, bit=True))

    # Two copies of the word pulse reach one strong OR at 4 and 6 RT.
    b.line([(-4, 2), (-4, -2), (0, -2)], -2, bit=True)
    b.wire(-4, 2, E, 4, -2, bit=True, extra=2)
    b.wire(0, 2, N, 4, -2, bit=True, end=False)
    b.rise(0, -2, -2, 2)
    # A separate 4-RT path followed by two inversions supplies retention.
    b.line([(-4, 2), (-4, 4), (2, 4)], -2, bit=True)
    b.bend_up(2, 4, N, -2)
    b.bend_up(2, 3, N, -1)
    return b


def build():
    b = station()
    b.width, b.depth, b.reads = 4, 1, 0
    b.dac(-1, 0, E, "d", 0)
    # A real unate word selector, disabled by a zero on either qualifier.
    for pin, x, z, direction in (("clk", -10, 2, E), ("we", -6, -2, S), ("match", -6, 6, N)):
        b.block(x, z, -6)
        b.pins[pin] = b.put(x, z, "lever[face=ceiling,facing=north]", -7)
        b.rise(x, z, -6, 2)
        b.wire(x, z, direction, 4, -4, bit=True, end=False)
    b.inputs = [b.pins["d", i] for i in range(4)] + [b.pins[k] for k in ("match", "we", "clk")]
    b.outputs = [b.probes["q"]]
    return b


def extract(board):
    """Reconstruct all three paths from block faces and verify the input DAC."""
    require(
        (board.depth, board.width, board.reads) == (1, 4, 0)
        and len(board.inputs) == 7
        and len(board.outputs) == 1,
        "unexpected local aperture boundary",
    )
    view = ss._Layout([(*p, raw) for p, raw in board.blocks.items()])
    require(set(board.inputs) == view.controls, "foreign aperture pin")
    eq = {}
    todo = list(board.outputs)
    while todo:
        p = todo.pop()
        if p in eq:
            continue
        op, src, arg, d = eq[p] = view.equation(p)
        if op in ("compare", "subtract"):
            require(arg < 0, "unexpected comparator override")
        todo.extend(src)
    for p in set(view.cells) - eq.keys():
        kind = view.at(p)[0]
        require(
            kind in ("solid", "glass")
            and ss._add(p, ss._UP) in eq
            and view.at(ss._add(p, ss._UP))[0] in ss._DIODES,
            "orphan aperture device",
        )
    deps = {p: r[1] for p, r in eq.items()}
    loops = list(mem_extract.components(deps))
    require(len(loops) == 1, "extra or missing retention loop")
    cell = mem_extract.latch(eq, loops[0])
    require(
        cell.junction == board.outputs[0]
        and sum(eq[p][0] in ("compare", "subtract") for p in cell.loop) == 4,
        "wrong aperture junction or retention path",
    )
    data, wgate = deps[cell.write]
    fgate = deps[cell.feedback][1]
    require(all(eq[p][0] == "repeater" for p in (wgate, fgate)), "no direct inhibit diode")
    deps[cell.feedback] = deps[cell.feedback][1:]
    order = tuple(TopologicalSorter(deps).static_order())
    match, enable, clock = board.inputs[-3:]
    cut = {p: (op, deps[p], arg, d) for p, (op, _, arg, d) in eq.items()}
    lo, hi = mem_extract._phase_distance(cut, order, clock)
    require(
        lo[wgate] + 1 == lo[fgate] == hi[fgate] == hi[wgate] - 1,
        "write pulse no longer surrounds feedback closure",
    )
    live_modes = {}
    for x, ad, we, clk in product(range(16), range(2), range(2), range(2)):
        levels = [15 * ((x >> i) & 1) for i in range(4)] + [15 * ad, 15 * we, 15 * clk]
        state = dict(zip(board.inputs, levels, strict=True))
        for p in order:
            if p in state:
                continue
            op, src, arg, _ = eq[p]
            values = [state[q] for q in deps[p]]
            if p == cell.feedback:
                values.insert(0, 0)
            state[p] = _number(op, values, arg)
        active = bool(ad and we and clk)
        require(
            state[data] == x
            and state[cell.junction] == (x if active else 0)
            and (state[wgate], state[fgate]) == ((0, 15) if active else (15, 0)),
            "miswired DAC or local word aperture",
        )
        if not x and not clk and (ad or we):
            mode = "write" if ad and we else "disabled" if ad else "miss"
            live_modes[mode] = state

    scope = set()
    todo = [cell.junction]
    while todo:
        p = todo.pop()
        if p in scope:
            continue
        scope.add(p)
        if p != data:
            todo.extend(eq[p][1])
    require((scope & view.controls) == {clock, enable, match}, "bypass of local qualifier")
    points = tuple(sorted(scope))
    modes = {}
    for mode in rr._MODES:
        live = live_modes[mode]
        devices = modes[mode] = {}
        for p in points:
            op, src, _, delay = eq[p]
            if p == data or op in ("constant", "lever"):
                devices[p] = Device("source", initial=live[p])
                continue
            split = op in ("compare", "subtract")
            devices[p] = Device(
                "wire" if op == "max" else op,
                src[:1] if split else src,
                src[1:] if split else (),
                max(1, delay),
                live[p],
                prioritize=rr._priority(board.blocks, p),
            )
    return rr.Ring(
        io.sha(rr.snapshot(board)),
        (1, 0),
        modes,
        points,
        tuple(sorted(cell.loop)),
        cell.junction,
        cell.write,
        cell.feedback,
        cell.retained,
        wgate,
        fgate,
        data,
        clock,
        enable,
        (match,),
        hi[wgate],
        hi[fgate],
        ((hi[wgate], hi[fgate], 1),),
        hi[wgate] - lo[wgate],
    )
