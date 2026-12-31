"""A single-nibble asynchronous 1R1W tile with a 4 RT write strobe.

All eight storage loops are populated. Read and write addresses occupy
independent planes. The column pitch is deliberately unoptimised. There
is no output latch or synthetic monitor register.
"""

from __future__ import annotations

from rededa.pnr import hex_adc_balanced
from tools.weave3_micro.meter import require

from . import retained_edge
from .geometry import Tiles, BASE, E, W, N, S


def _rail(board, x, z, taps, *, extra=0):
    for limit, direction in ((min(taps), N), (max(taps), S)):
        distance = (limit - z) * direction[1]
        if distance > 0:
            board.wire(x, z, direction, distance, -6, bit=True, extra=extra)


def _literals(board, port, rows, start, origins):
    columns = {}
    for bit, x in enumerate(origins):
        board.block(x, start, -8)
        board.pins[port, bit] = board.put(x, start, "lever[face=ceiling,facing=north]", -9)
        board.rise(x, start, -8, 2)
        board.bend_up(x, start, E, -8)
        board.bend_up(x + 1, start, E, -7)
        for polarity in (0, 1):
            a = x + 2 * polarity
            taps = [z for i, z in enumerate(rows) if i >> bit & 1 == polarity]
            extra = 8 - (1 + polarity) - (a - 4) // 2 if port == "ra" else 0
            _rail(board, a, start, taps, extra=extra)
            columns[bit, polarity] = a
    return [[columns[i, (r >> i) & 1] for i in range(3)] for r in range(8)]


def _write(board, bases):
    rows = [z + 2 for z in bases]
    center = (min(rows) + max(rows)) // 2
    for port, x in (("clk", -22), ("we", -20)):
        board.block(x, center, -6)
        board.pins[port] = board.put(x, center, "lever[face=ceiling,facing=north]", -7)
        _rail(board, x, center, rows)
    taps = _literals(board, "wa", rows, center, (-18, -14, -10))
    for row, z in enumerate(rows):
        for x in (-22, -20, *taps[row]):
            board.put(x, z, "redstone_torch", -5)
        board.block(-22, z, -4)
        pad = (max(rows) - center - abs(z - center)) // 2
        for x in range(-22, -6, 2):
            take = min(pad, 2)
            board.diode(x + 1, z, E, -4, delay=1 + take)
            pad -= take
            if x + 2 != -6:
                board.block(x + 2, z, -4)
        require(not pad, "unbalanced clock branch")


def _read(board, bases):
    rows = [z - 2 for z in bases]
    taps = _literals(board, "ra", rows, -10, (6, 10, 14))
    for row, z in enumerate(rows):
        for x in taps[row]:
            board.put(x, z, "redstone_torch", -5)
        far = max(taps[row])
        board.block(far, z, -4)
        board.wire(far, z, W, far - 4, -4, bit=True)
        board.rise(4, z, -4, 4)
        board.diode(4, z + 1, S, delay=1)
        board.tap(("read", row), board.diode(4, z + 2, E, sub=True))


def build():
    board = Tiles()
    board.width, board.depth, board.reads = 4, 8, 1
    bases = [8 * i for i in range(board.depth)]
    board.dac(-1, -8, E, "d", 0)
    board.wire(-1, -8, S, 8 + bases[-1])
    station = retained_edge.station()
    for row, z in enumerate(bases):

        def translate(p):
            return p[0], p[1], p[2] + z

        for p, raw in station.blocks.items():
            x, y, u = translate(p)
            board.put(x, u, raw, y - BASE)
        for key, p in station.probes.items():
            board.tap((key, row), translate(p))
    _write(board, bases)
    _read(board, bases)
    end = bases[-1] + 8
    board.block(5, 0)
    board.wire(5, 0, S, end)
    bus = board.tap("bus", board.wire(5, end, W, 2))
    adc = hex_adc_balanced.build(bus)
    for (x, y, z), state in adc.blocks.items():
        board.put(x, z, state, y - BASE)
    for tag, points in (
        ("residual", adc.adc),
        ("threshold", adc.thresholds),
        ("correction", adc.corrections),
    ):
        for weight, p in zip((8, 4, 2), points, strict=True):
            board.tap((tag, weight), p)
    board.inputs = [
        board.pins[tag, i] for tag, size in (("d", 4), ("wa", 3), ("ra", 3)) for i in range(size)
    ]
    board.inputs.extend((board.pins["we"], board.pins["clk"]))
    board.outputs = list(adc.outputs)
    return board
