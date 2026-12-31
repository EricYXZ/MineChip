"""A mirrored, single-copy strength file with independent write and read buses.

One DAC at the northern end feeds the two identical data trunks, one ADC
at the opposite end reads the joined sense currents. Only assigned rows
are emitted. Each omitted code literally has no retention loop. Public role
order is derived from address cubes, irrespective of the caller's labels.
"""

from __future__ import annotations

from collections import Counter

from rededa.pnr import hex_adc_balanced
from tools.weave3_micro.meter import require

from . import banked_voltage_clock, retained_edge
from .bridge import Bridge
from .geometry import BASE, E, N, S, W, Tiles
from .byte_rf_ports import Specification


def _reflect(raw):
    return (
        raw.replace("facing=east", "facing=mirrored")
        .replace("facing=west", "facing=east")
        .replace("facing=mirrored", "facing=west")
    )


def compact_station():
    """Move the feedback fork below the D/return line. No row-pitch tail."""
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
    b.line([(-4, 2), (-4, -2), (0, -2)], -2, bit=True)
    b.line([(-4, 2), (0, 2), (0, 0)], -2, bit=True)
    b.wire(0, 0, N, 2, -2, bit=True, extra=2, end=False)
    b.rise(0, -2, -2, 2)
    b.wire(0, 0, E, 2, -2, bit=True)
    # The first strong landing also bears the side diode. Its value
    # cannot replace the sole rear input of a native repeater.
    require(b.blocks.pop(b.point(2, 1, -1)) == "glass", "missing lock support")
    b.bend_up(2, 0, S, -2)
    b.bend_up(2, 1, S, -1)
    return b


def _spur(t, x, z, rows, h, extra=0):
    for lo, direction in ((min(rows), N), (max(rows), S)):
        n = (lo - z) * direction[1]
        if n > 0:
            t.wire(x, z, direction, n, h, bit=True, extra=extra)


def _socket(t, key, z, h):
    t.block(0, z, h)
    t.pins[key] = t.put(0, z, "lever[face=ceiling,facing=north]", h - 1)


def _decode(t, side, role, indices, h, first_x, target, origin):
    """Run an outgoing literal plane, then collect each row toward its contact."""
    reading = role == "ra"
    codes = t.spec.read_codes[0] if reading else t.spec.write_codes
    width = t.spec.read_bits[0] if reading else t.spec.write_bits
    row_z = {r: t.rows[r][1] + (-2 if reading else 2) for r in indices}
    probes = {r: [] for r in indices}
    for i in range(width):
        z = origin - (2 if reading else 4) * i
        x = side * (first_x + 4 * i)
        away = (side, 0)
        t.wire(0, z, away, abs(x), h - 4, bit=True)
        for polarity in (0, 1):
            rows = [r for r in indices if codes[r] >> i & 1 == polarity]
            if not rows:
                continue
            u = x + 2 * side * polarity
            if polarity:
                t.bend_up(x, z, away, h - 4)
                t.bend_up(x + side, z, away, h - 3)
            else:
                t.rise(x, z, h - 4, 2)
            # Outgoing address distribution and the outward collector
            # sum to the same X flight time. Two extra horizontal sites on
            # the positive arm exactly absorb its second inversion.
            pad = width - 1 - i if reading else 0
            _spur(t, u, z, [row_z[r] for r in rows], h - 2, pad)
            for r in rows:
                probes[r].append(u)
    for r in indices:
        z = row_z[r]
        taps = probes[r]
        require(
            len(taps) == width
            and all((u - target) * side <= 0 if reading else (u - target) * side > 0 for u in taps),
            "empty or inward literal pickup",
        )
        for x in taps:
            t.put(x, z, "redstone_torch", h - 1)
        far = max(taps, key=lambda u: abs(u - target))
        t.block(far, z, h)
        if far != target:
            t.wire(far, z, (side if reading else -side, 0), abs(far - target), h, bit=True)


def _read(t):
    t.stage = "read_decode"
    for bit in range(t.spec.read_bits[0]):
        _socket(t, ("ra", bit), -10 - 2 * bit, -8)
    for side, indices in t.wings.items():
        x = (t.trunk + 5) * side
        _decode(t, side, "ra", indices, -4, abs(x) - 4 * t.spec.read_bits[0] + 2, x, -10)
        for r in indices:
            _, z = t.rows[r]
            t.rise(x, z - 2, -4, 4 * t.lanes)


def _write(t):
    t.stage = "write_decode"
    n = t.branch_length
    spans = [(0, n)] if n <= 8 else [(0, n // 2), (n // 2, n)]
    centers = [2 + ((a + b - 1) * t.pitch // 8) * 4 for a, b in spans]
    center = (centers[0] + centers[-1]) // 2
    _socket(t, "clk", center, -10)
    if len(centers) > 1:
        _spur(t, 0, center, centers, -10)
    _socket(t, "we", -8, -10)
    for bit in range(t.spec.write_bits):
        _socket(t, ("wa", bit), -12 - 4 * bit, -12)
    radius = max(
        abs(2 + t.pitch * i - z)
        for (a, b), z in zip(spans, centers, strict=True)
        for i in range(a, b)
    )
    for side, indices in t.wings.items():
        taps = [t.rows[r][1] + 2 for r in indices]
        clk = 13 * side
        we = 27 * side
        landing = {}
        for (a, b), z in zip(spans, centers, strict=True):
            for tap in taps[a:b]:
                landing[tap] = z
            require(taps[a:b], "empty clock fork")
            t.wire(0, z, (side, 0), abs(clk), -10, bit=True)
            _spur(t, clk, z, taps[a:b], -10)
        t.wire(0, -8, (side, 0), abs(we), -10, bit=True)
        _spur(t, we, -8, taps, -10)
        for tap in taps:
            t.put(clk, tap, "redstone_torch", -9)
            t.put(we, tap, "redstone_torch", -9)
        _decode(t, side, "wa", indices, -8, 31, clk, -12)
        for z in taps:
            extra = (radius - abs(z - landing[z])) // 2
            require(0 <= extra <= 15, "unsupported write skew")
            t.wire(clk, z, (-side, 0), abs(clk) - 3, -8, bit=True, extra=extra)
            t.rise(3 * side, z, -8, 4 * t.lanes)
            for j in range(t.lanes):
                # A higher layer consumes two extra inverter stages in its
                # service column. Lower branches pay the same time in repeaters.
                t.wire(
                    3 * side,
                    z,
                    (side, 0),
                    t.trunk - 8,
                    4 * j - 4,
                    bit=True,
                    extra=2 * (t.lanes - 1 - j),
                )


def _station(t, template, side, z, r, j):
    origin = (t.trunk + 1) * side
    for (x, y, u), raw in template.blocks.items():
        a, h, k = origin + x * side, y - BASE, z + u
        if (x, h, u) == (-6, -4, 2):
            require(t.blocks[t.point(a, k, h)] == raw, "wrong write landing")
        else:
            t.put(a, k, raw if side > 0 else _reflect(raw), h)
    for tag, (x, y, u) in template.probes.items():
        t.tap((j, tag, r), t.point(origin + x * side, z + u, y - BASE))
    t.diode(origin + 4 * side, z - 1, S, delay=1)
    t.tap((j, "read", r), t.diode(origin + 4 * side, z, (side, 0), sub=True))


def _slice(t, j, template):
    t.y = BASE + 4 * j
    t.dx = 4
    t.pack(j, -12, "d")
    t.dx = 0
    t.stage = "data"
    t.wire(0, -12, S, 6)
    end = t.pitch * (t.branch_length - 1) + 4
    for side, indices in t.wings.items():
        x = side * t.trunk
        t.stage = "data"
        t.wire(0, -6, (side, 0), abs(x))
        t.wire(x, -6, S, t.rows[indices[-1]][1] + 6)
        t.stage = "retained"
        for r in indices:
            _station(t, template, side, t.rows[r][1], r, j)
        t.stage = "sense"
        outer = x + 6 * side
        t.block(outer, 0)
        t.wire(outer, 0, S, end)
        t.wire(outer, end, (-side, 0), abs(outer), end=side < 0)
    t.wire(0, end, S, 4)
    bus = t.tap((j, "bus"), t.wire(0, end + 4, W, 2))
    t.stage = "adc"
    adc = hex_adc_balanced.build(bus)
    for (x, y, z), raw in adc.blocks.items():
        t.put(x, z, raw, y - t.y)
    for role, points in (
        ("threshold", adc.thresholds),
        ("residual", adc.adc),
        ("correction", adc.corrections),
    ):
        for weight, p in zip((8, 4, 2), points, strict=True):
            t.tap((j, role, weight), p)
    t.outputs.extend(adc.outputs)
    t.y = BASE


def build(spec, *, pitch=8):
    """Emit a true 1R1W master. Storage and port counts are never padded."""
    require(
        isinstance(spec, Specification)
        and spec.decision() == "mirror_1r1w"
        and 2 <= spec.depth <= 32
        and spec.lanes <= 8
        and spec.write_bits <= 5
        and spec.read_bits[0] <= 5,
        "unimplemented plane size, masks or read contract",
    )
    t = Bridge(spec.width, variant=5)
    require(type(pitch) is int and pitch in (6, 8), "unsupported physical station")
    t.pitch = pitch
    t.spec = spec
    t.depth, t.reads = spec.depth, spec.read_ports
    t.outputs = []
    # The shortest even fanout carrying up to 2*(lanes-1) RT of compensation.
    t.trunk = max(4 * spec.read_bits[0] - 2, 8 + 2 * max(1, (2 * (t.lanes - 1) + 2) // 3))
    t.branch_length = (spec.depth + 1) // 2
    # Position codes independently of RTL names. One outlet on each flank
    # per physical row and never a cell at an absent logical address.
    logical = sorted(range(spec.depth), key=lambda r: (spec.read_codes[0][r], spec.write_codes[r]))
    t.wings = {-1: tuple(logical[: t.branch_length]), 1: tuple(logical[t.branch_length :])}
    t.rows = {
        r: (side, index * pitch) for side, rows in t.wings.items() for index, r in enumerate(rows)
    }
    _read(t)
    _write(t)
    template = retained_edge.station() if pitch == 8 else compact_station()
    for j in range(t.lanes):
        _slice(t, j, template)
    t.inputs = [
        t.pins[k, i]
        for k, n in (("d", spec.width), ("wa", spec.write_bits), ("ra", spec.read_bits[0]))
        for i in range(n)
    ] + [t.pins["we"], t.pins["clk"]]
    require(
        set(t.inputs) == set(t.pins.values())
        and len(t.inputs) == len(t.pins)
        and len(t.outputs) == spec.width
        and len(t.rows) == spec.depth,
        "incomplete physical ports",
    )
    return t


def attach(t):
    stage = t.stage
    try:
        t.stage = "clock"
        out = banked_voltage_clock.attach(t)
    finally:
        t.stage = stage
    # The old clock lever position is now the pulse torch. The physical
    # output is charged once, to the strobe rather than the removed lever.
    out.sections["write_decode"].remove(out.pulse)
    return out


def footprint(t):
    items = Counter({k: len(points) for k, points in t.sections.items()})
    require(
        sum(items.values()) == len(t.blocks)
        and {p for ps in t.sections.values() for p in ps} == t.blocks.keys(),
        "duplicated or undeclared physical block",
    )
    return dict(
        blocks=len(t.blocks),
        materials=dict(Counter(s.partition("[")[0] for s in t.blocks.values())),
        sections=dict(items),
        shape=[max(axis) - min(axis) + 1 for axis in zip(*t.blocks, strict=True)],
        inputs=len(t.inputs),
        outputs=len(t.outputs),
        retention_loops=t.spec.rings,
        free_q=t.spec.state_bits,
        dacs=t.spec.lanes,
        adcs=t.spec.lanes,
        rows_per_branch=[len(r) for r in t.wings.values()],
    )
