"""Private independent geometry and event checks for folded_rom."""

from __future__ import annotations

from collections import Counter
from graphlib import TopologicalSorter
from itertools import product

from rededa.pnr import hex_program, signal_strength as ss
from rededa.verify.hex import _number
from rededa.verify.ticks import Device, Network

from . import folded_rom


def extract(cells):
    blocks, sources = {}, []
    for cell in cells:
        x, y, z = cell.input
        fixture = {
            cell.input: "light_blue_concrete",
            (x + 1, y - 1, z): "blue_stained_glass",
            (x + 1, y, z): "comparator[mode=compare,facing=east]",
            (x + 2, y, z): "barrel[facing=up,open=false]",
        }
        assert fixture.keys().isdisjoint(cell.blocks)
        assert blocks.keys().isdisjoint(fixture) and blocks.keys().isdisjoint(cell.blocks)
        blocks.update(fixture)
        blocks.update(cell.blocks)
        sources.append((x + 2, y, z))
    view = ss._Layout([(*p, raw) for p, raw in blocks.items()], barrels=sources)
    pending = [p for cell in cells for p in cell.outputs]
    eq = {}
    while pending:
        p = pending.pop()
        if p not in eq:
            eq[p] = op, pins, arg, _ = view.equation(p)
            if op in ("compare", "subtract"):
                assert arg == -1, ("indirect reference", p)
            if op == "max":
                assert len(pins) == 1, ("non-private junction", p, pins)
            pending.extend(pins)
    for p in blocks.keys() - eq.keys():
        assert view.at(p)[0] == "glass" and ss._add(p, ss._UP) in eq, ("orphan", p)
    order = tuple(TopologicalSorter({p: item[1] for p, item in eq.items()}).static_order())
    times = {}
    cones = {}
    for p in order:
        op, pins, _, delay = eq[p]
        cones[p] = {p} if p in sources else set().union(*(cones[q] for q in pins))
        times[p] = delay + max((times[q] for q in pins if cones[q]), default=0)
    for cell, source in zip(cells, sources, strict=True):
        for p in cell.outputs:
            assert cones[p] == {source}, ("cross channel", p, cones[p])
        for i, p in enumerate(cell.adc):
            rear, side = eq[p][1]
            assert times[rear] == times[side] == times[cell.input] + 7 * i + 6
    return sources, eq, order, times


def evaluate(words, sources, eq, order, cells):
    values = dict(zip(sources, words, strict=True))
    for p in order:
        if p not in values:
            op, pins, arg, _ = eq[p]
            values[p] = _number(op, [values[q] for q in pins], arg)
    for cell, word in zip(cells, words, strict=True):
        for i, k in enumerate((8, 4, 2)):
            assert values[cell.adc[i]] == word % k
            assert values[cell.thresholds[i]] == max(0, k - word % (k * 2))
            assert values[cell.corrections[i]] == word & k
        for i, p in enumerate(cell.outputs):
            assert values[p] == values[cell.out[i]] == 15 * ((word >> i) & 1)
    return values


def transitions(cell, reverse=False):
    """Count edges on every material node, not just the four user outputs."""
    sources, eq, order, times = extract([cell])
    targets = [evaluate([v], sources, eq, order, [cell]) for v in range(16)]
    devices = {}
    for p in reversed(order) if reverse else order:
        op, pins, _, delay = eq[p]
        kind = {"barrel": "source", "constant": "source", "max": "wire"}.get(op, op)
        split = op in ("compare", "subtract")
        devices[p] = Device(
            kind, pins[:1] if split else pins, pins[1:] if split else (), max(delay, 1), targets[0][p]
        )
    # Consecutive pairs cover every directed transition, including unchanged input.
    values = [x for pair in product(range(16), repeat=2) for x in pair]
    step = 2 * max(times.values()) + 10

    class Check:
        pulse_nodes = frozenset()

        def __init__(self):
            self.observed = targets[0].copy()
            self.phase = 0
            self.edges = Counter()
            self.total = 0

        def finish(self, n):
            while self.phase < n:
                old = targets[values[self.phase - 1] if self.phase else 0]
                want = targets[values[self.phase]]
                assert self.observed == want, ("wrong voltage", self.phase)
                for p in order:
                    assert self.edges[p] == int(old[p] != want[p]), (
                        "extra or missing edge", self.phase, p, self.edges[p], old[p], want[p]
                    )
                self.total += sum(self.edges.values())
                self.edges.clear()
                self.phase += 1

        def changed_at(self, network, p, value):
            self.finish((network.now - 1) // step)
            self.edges[p] += 1
            self.observed[p] = value

    check = Check()
    model = Network(devices, monitor=check)
    evidence = model.run(
        ((1 + i * step, sources[0], x) for i, x in enumerate(values)), len(values) * step
    )
    check.finish(len(values))
    assert not evidence["pending"] and not evidence["warning_counts"], evidence
    return {"directed_pairs": 256, "nodes": len(order), "edges": check.total}


def matrix(bits=6, width=32):
    depth = 1 << bits
    address = list(range(0, 6 * bits, 6))
    start = address[-1] + 4
    data = list(range(start, start + width * 2, 2))
    opts = dict(x=0, y=0, address_z=address, data_z=data)
    mask = (1 << width) - 1
    words = [((i * 0x5A574D29) ^ 0x83EF6BAC) & mask for i in range(depth)]
    rom = folded_rom.make(words, **opts)
    baseline = hex_program.make(words, **opts, balanced=True)
    full = {tuple(r[:3]): r[3] for r in rom["blocks"]}
    old = {tuple(r[:3]): r[3] for r in baseline["blocks"]}
    assert len(full) == len(rom["blocks"])
    assert rom["size"] == [2 * depth + 23, 7, data[-1] - address[0] + 1]
    assert len(rom["outputs"]) == width
    assert all(
        rom["outputs"][i] == [-2 * depth - 22, 6, z] for i, z in enumerate(data)
    )
    old_info = opts | {"hex": baseline["hex"]}
    # The isolated prototype has no production profile registration. Exercise
    # the *unchanged* public write list from the original balanced socket.
    contacts = []
    for n in range(depth):
        for lane in rom["hex"]["channels"]:
            for key in ("hi", "lo"):
                contacts.append((n, lane["bits"][0], tuple(lane["rows"][n][key])))
        for b in range(width - width % 4, width):
            contacts.append((n, b, (-2 * (n + 1), 5, data[b])))
    contacts = tuple(contacts)
    assert contacts == tuple(hex_program.contacts(old_info))
    assert len(contacts) == len({p for _, _, p in contacts}) == depth * (2 * (width // 4) + width % 4)
    for _, _, p in contacts:
        assert old.get(p) == full.get(p)
    for lane, old_lane in zip(rom["hex"]["channels"], baseline["hex"]["channels"], strict=True):
        assert lane["rows"] == old_lane["rows"]
        assert lane["bus"] == [old_lane["bus"][0] + 2, *old_lane["bus"][1:]]
    assert all(full[p] == raw for p, raw in old.items() if p[0] >= -2 * depth)
    swapped = [~word & mask for word in words]
    new = folded_rom.make(swapped, **opts)
    expected = {tuple(r[:3]): r[3] for r in new["blocks"]}
    updated = full.copy()
    for p, raw in hex_program.edits(old_info, swapped):
        if raw == "air":
            updated.pop(p, None)
        else:
            updated[p] = raw
    assert updated.keys() == expected.keys()
    for p, raw in expected.items():
        # A binary wordline uses a cosmetic coloured conductor for a cold zero.
        assert updated[p] == raw or (
            raw.endswith("_concrete") and updated[p].endswith("_concrete")
            and p[2] in data[width - width % 4:]
        )
    return {
        "span": rom["size"][0] - 1,
        "size": rom["size"],
        "blocks": len(full),
        "before": len(old),
        "contacts": len(contacts),
        "comparators": sum(raw.startswith("comparator") for raw in full.values()),
        "comparators_before": sum(raw.startswith("comparator") for raw in old.values()),
    }


def check():
    cells = [folded_rom.build(), folded_rom.build((0, 6, 10))]
    sources, eq, order, times = extract(cells)
    for pair in product(range(16), repeat=2):
        evaluate(pair, sources, eq, order, cells)
    cell = cells[0]
    return {
        "blocks": len(cell.blocks),
        "paths_rt": [times[p] - times[cell.input] for p in cell.outputs],
        "adjacent_pairs": 256,
        "forward": transitions(cell),
        "reverse": transitions(cell, reverse=True),
        "matrix": matrix(),
        "mixed": matrix(4, 17),
    }


if __name__ == "__main__":
    import json

    print(json.dumps(check(), sort_keys=True, indent=2))
