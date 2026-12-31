"""Check the placed strength converter without using its schematic as an oracle."""

from graphlib import TopologicalSorter
from itertools import product

import pytest

from rededa.pnr import hex_adc, signal_strength as ss
from rededa.verify.hex import _number
from rededa.verify.ticks import Device, Network


def _extract(cells):
    blocks = {}
    sources = []
    for cell in cells:
        x, y, z = cell.input
        assert not blocks.keys() & cell.blocks.keys()
        blocks.update(cell.blocks)
        blocks[x, y, z] = "light_blue_concrete"
        blocks[x + 1, y - 1, z] = "gray_stained_glass"
        blocks[x + 1, y, z] = "comparator[mode=compare,facing=east]"
        blocks[x + 2, y, z] = "barrel[facing=up,open=false]"
        sources.append((x + 2, y, z))
    view = ss._Layout([(*p, state) for p, state in blocks.items()], barrels=sources)
    pending = [p for cell in cells for p in cell.outputs]
    eq = {}
    while pending:
        p = pending.pop()
        if p not in eq:
            eq[p] = view.equation(p)
            pending.extend(eq[p][1])
    for q in blocks.keys() - eq.keys():
        assert view.at(q)[0] == "glass" and ss._add(q, ss._UP) in eq
    order = tuple(TopologicalSorter({p: item[1] for p, item in eq.items()}).static_order())

    def evaluate(words):
        values = dict(zip(sources, words, strict=True))
        for p in order:
            if p not in values:
                kind, pins, arg, _ = eq[p]
                values[p] = _number(kind, [values[q] for q in pins], arg)
        return values

    return sources, eq, order, evaluate


def _check(v, cell, value):
    for i, bit in enumerate(cell.out):
        expected = 15 * (value >> i & 1)
        assert v[bit] == v[cell.outputs[i]] == expected
    for k, weight in enumerate((8, 4, 2)):
        current = value % (2 * weight)
        assert v[cell.thresholds[k]] == max(0, weight - current)
        assert v[cell.corrections[k]] == int(current >= weight) * weight
        assert v[cell.adc[k]] == current % weight


def test_nibble_spacing_and_all_adjacent_pairs():
    a = hex_adc.build()
    b = hex_adc.build((0, 6, 10))
    assert a.input not in a.blocks and a.span == 20 and a.pitch == 8
    assert a.outputs == tuple((-20, 6, z) for z in (0, 2, 4, 6))
    assert a.out == tuple((-19, 6, z) for z in (0, 2, 4, 6))
    assert all(a.blocks[p] == "repeater[delay=1,facing=east]" for p in a.out)
    assert len(a.late) == 6 and all(a.blocks[p].startswith("composter[") for p in a.late)
    assert all(-20 <= x <= 0 and 5 <= y <= 6 and 0 <= z < 8 for x, y, z in a.blocks)
    _, eq, order, evaluate = _extract([a, b])
    timing = {}
    for p in order:
        _, src, _, delay = eq[p]
        timing[p] = delay + max((timing[q] for q in src), default=0)
    assert [timing[p] - timing[a.input] for p in a.outputs] == [29, 27, 25, 17]
    for left, right in product(range(16), repeat=2):
        volts = evaluate([left, right])
        _check(volts, a, left)
        _check(volts, b, right)


def test_every_directed_amplitude_transition_settles():
    cell = hex_adc.build((-27, 83, 11))
    sources, eq, _, evaluate = _extract([cell])
    initial = evaluate([0])
    devices = {}
    for p, (op, src, _, delay) in eq.items():
        kind = {"barrel": "source", "constant": "source", "max": "wire"}.get(op, op)
        split = op in ("compare", "subtract")
        devices[p] = Device(
            kind, src[:1] if split else src, src[1:] if split else (), max(delay, 1), initial[p]
        )
    words = [x for pair in product(range(16), repeat=2) for x in pair]
    step = 100
    targets = [evaluate([v]) for v in range(16)]

    class Check:
        pulse_nodes = frozenset()

        def __init__(self):
            self.observed = initial.copy()
            self.phase = 0

        def finish(self, n):
            while self.phase < n:
                assert self.observed == targets[words[self.phase]]
                self.phase += 1

        def changed_at(self, network, p, value):
            self.finish((network.now - 1) // step)
            self.observed[p] = value

    check = Check()
    model = Network(devices, monitor=check)
    evidence = model.run(
        ((1 + i * step, sources[0], x) for i, x in enumerate(words)), len(words) * step
    )
    check.finish(len(words))
    assert not evidence["pending"] and not evidence["warning_counts"]


def test_invalid_cell_origin():
    with pytest.raises(ValueError, match="integer ADC"):
        hex_adc.build((0, 6.5, 2))
