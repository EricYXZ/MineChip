"""Isolated six-pitch byte tile with a central two-sided read collector.

The original station stores one native nibble in four real comparators.
Only the route to the byte qualification plane and the route from each
candidate to the ADC move. A horizontal reflection keeps the historical
western socket and the one-tick binary delivery diode. Nothing here changes
the frozen array emitter, any workload, or a registered circuit.
"""

from __future__ import annotations

from dataclasses import replace

from rededa.pnr import hex_adc_folded
from tools.weave3_micro.meter import require

from . import byte_rf_tiles as file_tiles, retained_macro
from . import banked_voltage_check as check, banked_voltage_clock as clock
from . import byte_lab_arm as commissioned, byte_lab_board as common, lab_io as io
from .bridge import Bridge
from .geometry import BASE, E, N, S, W


def _write(b, rows, groups):
    # The two arms have even lengths 20 and 22. Pay the single RT difference
    # in the first northbound repeater before any of its row taps.
    centre = 22
    b.stage = "write"
    b.block(-20, centre, -6)
    b.pins["clk"] = b.put(-20, centre, "lever[face=ceiling,facing=north]", -7)
    b.wire(-20, centre, N, centre - min(rows), -6, bit=True, extra=1)
    b.wire(-20, centre, S, max(rows) - centre, -6, bit=True)
    addresses = retained_macro._literals(b, "wa", rows, centre, (-32, -28, -24))
    remaining = {}
    for z, taps in zip(rows, addresses, strict=True):
        for x in (-20, *taps):
            b.put(x, z, "redstone_torch", -5)
        # The stable address mismatches approach from the other side. The
        # clock no longer crosses all three address columns before it meets WE.
        first = min(taps)
        b.block(first, z, -4)
        b.wire(first, z, E, -20 - first, -4, bit=True)
        travel = abs(z - centre) // 2 + int(z < centre)
        extra = (max(rows) - centre) // 2 - travel
        require(0 <= extra <= 9, "unreachable clock aperture")
        b.wire(-20, z, E, 4, -4, bit=True, extra=min(6, extra))
        remaining[z] = max(0, extra - 6)
        if groups > 1:
            b.rise(-16, z, -4, 8 * (groups - 1))
    for group in range(groups):
        b.y = BASE + 8 * group
        b.block(-12, centre, -6)
        b.pins["we", group] = b.put(-12, centre, "lever[face=ceiling,facing=north]", -7)
        retained_macro._rail(b, -12, centre, rows)
        for z in rows:
            b.put(-12, z, "redstone_torch", -5)
            b.wire(
                -16,
                z,
                E,
                10,
                -4,
                bit=True,
                end=False,
                extra=remaining[z] + 4 * (groups - 1 - group),
            )
            b.put(-6, z, "redstone_torch", -1)
    b.y = BASE


def _read(b, positions, centre):
    b.stage = "read"
    rows = [z - 2 for z in positions]
    start = -10
    origins = (18, 22, 26)
    taps = [[] for _ in rows]
    for j, x in enumerate(origins):
        b.block(x, start, -8)
        b.pins["ra", j] = b.put(x, start, "lever[face=ceiling,facing=north]", -9)
        b.rise(x, start, -8, 2)
        b.bend_up(x, start, E, -8)
        b.bend_up(x + 1, start, E, -7)
        for polarity in (0, 1):
            arm = x + 2 * polarity
            selected = [r for r in range(len(rows)) if r >> j & 1 == polarity]
            pad = 14 - (1 + polarity) - (arm - 4) // 2
            retained_macro._rail(b, arm, start, [rows[r] for r in selected], extra=pad)
            for r in selected:
                taps[r].append(arm)
    # All literal rails meet at x=18 before any row compensation.
    spans = [(z - 2 - start + abs(z - centre)) // 2 for z in positions]
    for z, pick, span in zip(rows, taps, spans, strict=True):
        for x in pick:
            b.put(x, z, "redstone_torch", -5)
        x = max(pick)
        b.block(x, z, -4)
        b.wire(x, z, W, x - min(origins), -4, bit=True)
        b.wire(min(origins), z, W, min(origins) - 4, -4, bit=True, extra=max(spans) - span)
        b.rise(4, z, -4, 4 * b.lanes)


def _mirror(p):
    x, y, z = p
    return -x, y, z


def _lane(b, j, rows, centre, template):
    b.y = BASE + 4 * j
    b.dx = 3
    b.pack(j, -8, "d")
    b.dx = 0
    b.stage = "distribution"
    b.wire(-1, -8, S, 8 + rows[-1])
    taps = {("weight", "d", k): b.probes["weight", "d", 4 * j + k] for k in range(4)}
    b.stage = "retained"
    for r, z in enumerate(rows):
        for (x, y, u), state in template.blocks.items():
            if not j % 2 and (x, y - BASE, u) == (-5, -2, 2):
                require(state.startswith("repeater[delay=1,"), "missing lane equalizer")
                state = state.replace("delay=1", "delay=3")
            b.put(x, z + u, state, y - BASE)
        for role, (x, y, u) in template.probes.items():
            taps[role, r] = b.point(x, z + u, y - BASE)
        b.diode(4, z - 1, S, delay=1)
        taps["read", r] = b.diode(4, z, E, sub=True)
    b.stage = "collector"
    b.block(5, rows[0])
    b.block(5, rows[-1])
    b.wire(5, rows[0], S, centre - rows[0])
    b.wire(5, rows[-1], N, rows[-1] - centre, end=False)
    bus = taps["bus"] = b.wire(5, centre, E, 2)
    b.stage = "adc"
    adc = hex_adc_folded.build(_mirror(bus))
    for (x, y, z), state in adc.blocks.items():
        b.put(-x, z, file_tiles._reflect(state), y - b.y)
    for role, points in (
        ("residual", adc.adc),
        ("threshold", adc.thresholds),
        ("correction", adc.corrections),
    ):
        for weight, p in zip((8, 4, 2), points, strict=True):
            taps[role, weight] = _mirror(p)
    b.outputs.extend(map(_mirror, adc.outputs))
    b.probes.update({(j, key): p for key, p in taps.items()})
    b.lane_probes.append(taps)
    b.y = BASE


def build(width=32):
    """Emit a detached array with the identical independent 3/3-bit address buses."""
    require(type(width) is int and width in (8, 16, 24, 32), "invalid byte count")
    b = Bridge(width, variant=5)
    b.depth, b.reads = 8, 1
    b.lane_probes, b.outputs = [], []
    rows = tuple(6 * i for i in range(b.depth))
    centre = 22
    _write(b, [z + 2 for z in rows], width // 8)
    _read(b, rows, centre)
    station = file_tiles.compact_station()
    for j in range(b.lanes):
        _lane(b, j, rows, centre, station)
    b.blocks = {_mirror(p): file_tiles._reflect(raw) for p, raw in b.blocks.items()}
    b.outputs = list(map(_mirror, b.outputs))
    b.late = list(map(_mirror, b.late))
    b.sections = {name: list(map(_mirror, ps)) for name, ps in b.sections.items()}
    b.lane_probes = [{k: _mirror(p) for k, p in row.items()} for row in b.lane_probes]
    b.probes = {k: _mirror(p) for k, p in b.probes.items()}
    b.pins = {k: _mirror(p) for k, p in b.pins.items()}
    b.inputs = [
        b.pins[tag, i]
        for tag, count in (("d", width), ("wa", 3), ("ra", 3), ("we", width // 8))
        for i in range(count)
    ] + [b.pins["clk"]]
    require(
        set(b.inputs) == set(b.pins.values())
        and len(set(b.inputs)) == len(b.inputs)
        and len(b.outputs) == width
        and len(b.blocks) == sum(map(len, b.sections.values())),
        "missing pin or unaccounted physical material",
    )
    return b


class Board(common.Board):
    """Unscored 8×32 physical candidate with the immutable direct observation port."""

    def __init__(self):
        super().__init__("B")
        self.unarmed = self.fixture
        self.references = commissioned._references(self)
        late = set(self.arm) | {p for p, _, _ in self.references}
        require(len(late) == len(self.arm) + len(self.references), "aliased voltage references")
        self.fixture = replace(self.fixture, late=sorted(late))

    def _voltage(self):
        self.raw = raw = build()
        self.channels = check.extract(raw)
        self.metrics = check.characterize(raw, self.channels)
        self.clocked = actual = clock.attach(raw)
        self.control = clock.validate(actual, self.channels)
        self.inputs = list(actual.inputs)
        self.sockets = list(actual.outputs)
        self.blocks = actual.blocks.copy()
        self.outputs = common._lamps(self.blocks, self.sockets, (-1, 0, 0))
        self.drivers = [(x + 1, y, z) for x, y, z in self.sockets]
        self.core_hash = io.sha([[*p, state] for p, state in sorted(self.blocks.items())])
        self.probes = []
        self.union = {}
        for j, e in enumerate(self.channels):
            for p, record in e.eq.items():
                require(self.union.setdefault(p, record) == record, "inconsistent byte control")
            for key, p in e.taps.items():
                parts = key if isinstance(key, tuple) else (key,)
                self.electrodes[j, *parts] = p
            for k, p in enumerate(e.outputs):
                self.electrodes[j, "output", k] = p
            for r, cell in enumerate(e.cells):
                q = self.q[r, j] = common._sample(e, cell)
                ring = sorted(p for p in cell.loop if e.eq[p][0] in ("compare", "subtract"))
                require(
                    len(ring) == 4 and q in ring and cell.feedback in ring,
                    "incomplete native Q observation",
                )
                self.probes.extend(ring)
                self.arm.append(cell.write)
        require(
            len(set(self.q.values())) == len(self.q) == 64
            and len(set(self.electrodes.values())) == len(self.electrodes) == 784,
            "changed number of independent physical state bits or guard contacts",
        )
        self.delay_rt = max(e.settle_rt for e in self.channels) + 7
