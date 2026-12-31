"""Physical, ROM-pitched transitions including Java diode scheduling priority."""

from itertools import product

import pytest

from rededa.pnr import (
    hex_adc,
    hex_adc_balanced as balanced,
    hex_program,
    program_rom,
    signal_strength as ss,
)
from rededa.verify import hybrid_rom
from rededa.verify.ticks import Device, Network
from test_hex_adc import _check, _extract


def _devices(cells, eq, initial, priority):
    rows = {}
    for c in cells:
        x, y, z = c.input
        rows.update(c.blocks)
        rows[c.input] = "light_blue_concrete"
        rows[x + 1, y, z] = "comparator[mode=compare,facing=east]"

    def diode_front(p):
        op, face, _ = ss._parse(rows.get(p, "air"))
        if op in ("compare", "subtract", "repeater"):
            return ss._add(p, ss._neg(face))

    def driven(p):
        return eq[p][1] if priority and eq[p][0] == "max" else (p,)

    devices = {}
    for p, (op, parents, override, ticks) in eq.items():
        if op in ("compare", "subtract"):
            assert override < 0
        if priority and op == "max":
            # Production preview flattens strongly powered solid junctions.
            continue
        split = op in ("compare", "subtract")
        front = diode_front(p)
        ahead = bool(priority and front is not None and diode_front(front) not in (None, p))
        kind = {"barrel": "source", "constant": "source", "max": "wire"}.get(op, op)
        rear = tuple(d for q in (parents[:1] if split else parents) for d in driven(q))
        side = tuple(d for q in parents[1:] for d in driven(q)) if split else ()
        devices[p] = Device(kind, rear, side, max(ticks, 1), initial[p], prioritize=ahead)
    return devices


def _sweep(module, *, priority, reverse):
    cells = [module.build((-53, 63, 15)), module.build((-53, 63, 23))]
    sources, eq, _, evaluate = _extract(cells)
    targets = [evaluate((v, 15 - v)) for v in range(16)]
    devices = _devices(cells, eq, targets[0], priority)
    if reverse:
        devices = dict(reversed(devices.items()))
    words = [v for pair in product(range(16), repeat=2) for v in pair]
    interval = 120

    class Edges:
        pulse_nodes = frozenset()

        def __init__(self):
            self.phase = 0
            self.volts = {p: targets[0][p] for p in devices}
            self.extra = []
            self.count = 0

        def finish(self, n):
            while self.phase < n:
                expected = targets[words[self.phase]]
                assert all(value == expected[p] for p, value in self.volts.items())
                self.phase += 1

        def changed_at(self, network, p, value):
            self.finish((network.now - 1) // interval)
            expected = targets[words[self.phase]][p]
            if self.volts[p] == expected or value != expected:
                self.extra.append((self.phase, p, value, expected, network.now))
            self.volts[p] = value
            self.count += 1

    monitor = Edges()
    model = Network(devices, monitor=monitor)
    result = model.run(
        (
            (1 + i * interval, p, v)
            for i, w in enumerate(words)
            for p, v in zip(sources, (w, 15 - w), strict=True)
        ),
        interval * len(words),
    )
    monitor.finish(len(words))
    assert not result["warning_counts"] and not result["pending"] and monitor.count > 0
    return monitor


@pytest.mark.parametrize("priority,reverse", tuple(product((False, True), repeat=2)))
def test_every_internal_and_restored_voltage_has_only_the_requested_edge(priority, reverse):
    trace = _sweep(balanced, priority=priority, reverse=reverse)
    assert not trace.extra, trace.extra[:6]


def test_sweep_detects_unbalanced_but_logically_correct_receiver():
    trace = _sweep(hex_adc, priority=True, reverse=False)
    outs = set(hex_adc.build((-53, 63, 15)).out)
    assert any(p in outs for _, p, *_ in trace.extra)


def test_physical_lanes_and_timing():
    a, b = balanced.build(), balanced.build((0, 6, 10))
    assert a.span == balanced.SPAN and a.pitch == 8
    assert a.input not in a.blocks and len(a.late) == 6
    assert all(5 <= y <= 6 and 0 <= z <= 6 and -a.span <= x <= 1 for x, y, z in a.blocks)
    assert a.out == tuple((1 - a.span, 6, z) for z in (0, 2, 4, 6))
    assert a.outputs == tuple((-a.span, 6, z) for z in (0, 2, 4, 6))
    assert all(a.blocks[p] == "repeater[delay=1,facing=east]" for p in a.out)
    _, eq, order, evaluate = _extract((a, b))
    timing = {}
    for p in order:
        _, parents, _, delay = eq[p]
        timing[p] = delay + max((timing[q] for q in parents), default=0)
    for p in a.adc:
        rear, side = eq[p][1]
        assert timing[side] - timing[rear] in (0, 1)
    assert [timing[p] - timing[a.input] for p in a.outputs] == [32, 31, 28, 21]
    for left, right in product(range(16), repeat=2):
        values = evaluate((left, right))
        _check(values, a, left)
        _check(values, b, right)
    with pytest.raises(ValueError, match="integer"):
        balanced.build((0, 6.5, 2))


@pytest.mark.parametrize("bits,width", [(4, 17), (6, 32)])
def test_actual_receiver_abuts_every_native_rom_lane_and_tail(bits, width):
    shape = program_rom.Shape(bits, width, True, True)
    address = [-8 + 6 * i for i in range(bits)]
    data = [address[-1] + 4 + 2 * i for i in range(width)]
    params = dict(x=13, y=72, address_z=address, data_z=data)
    image = tuple(((0x13579BDF * i) ^ 0xFEDCBA98) & ((1 << width) - 1) for i in range(shape.depth))
    tile = hex_program.make(image, balanced=True, **params)
    info = {**params, **{k: tile[k] for k in ("size", "inputs", "outputs", "hex")}}
    blocks = {tuple(row[:3]): row[3] for row in tile["blocks"]}
    assert len(blocks) == len(tile["blocks"])
    assert tile["size"] == [shape.span + 1, 7, data[-1] - address[0] + 1]
    assert hex_program.decode(blocks, info) == image
    model = hybrid_rom.inspect(info, blocks)
    for value in range(16):
        levels = model.levels(
            {r.select: int(i == value) for c in model.channels for i, r in enumerate(c.rows)}
        )
        for lane in model.channels:
            for bit, p in zip(lane.bits, lane.out, strict=True):
                assert levels[p] == 15 * ((image[value] >> bit) & 1)
