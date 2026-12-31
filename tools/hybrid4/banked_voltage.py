"""Eight independently addressed words with shared decoding and byte write masks.

This is an isolated physical candidate, never a default macro. One pair
of nibbles shares the same byte enable. A column relays the active-low
selected-row waveform to multiple byte levels. Each word arm compensates
for the real row and byte height before either storage loop may open.
"""

from __future__ import annotations

from rededa.pnr import hex_adc_balanced
from tools.weave3_micro.meter import require

from . import retained_edge, retained_macro
from .geometry import Tiles, BASE, E, W, S


def _columns(b, rows, groups):
    center = (rows[0] + rows[-1]) // 2
    # Use a real literal plane under the byte qualifiers. All mismatches
    # converge on this layer, before feeding any individual byte.
    b.y = BASE - 8
    b.block(-30, center, -6)
    b.pins["clk"] = b.put(-30, center, "lever[face=ceiling,facing=north]", -7)
    retained_macro._rail(b, -30, center, rows)
    taps = retained_macro._literals(b, "wa", rows, center, (-28, -24, -20))
    for i, z in enumerate(rows):
        for x in (-30, *taps[i]):
            b.put(x, z, "redstone_torch", -5)
        b.block(-30, z, -4)
        pad = (max(rows) - center - abs(z - center)) // 2
        b.wire(-30, z, E, 14, -4, bit=True, extra=pad)
        b.rise(-16, z, -4, 8 * groups)
    for g in range(groups):
        b.y = BASE + 8 * g
        b.block(-12, center, -6)
        b.pins["we", g] = b.put(-12, center, "lever[face=ceiling,facing=north]", -7)
        retained_macro._rail(b, -12, center, rows)
        for z in rows:
            b.put(-12, z, "redstone_torch", -5)
            b.wire(-16, z, E, 10, -4, bit=True, end=False, extra=4 * (groups - g - 1))
            # The lower station supplies the first half of the lift.
            b.put(-6, z, "redstone_torch", -1)
    b.y = BASE


def _read_select(b, rows, lanes):
    taps = retained_macro._literals(b, "ra", rows, -10, (6, 10, 14))
    for i, z in enumerate(rows):
        for x in taps[i]:
            b.put(x, z, "redstone_torch", -5)
        far = max(taps[i])
        b.block(far, z, -4)
        b.wire(far, z, W, far - 4, -4, bit=True)
        b.rise(4, z, -4, 4 * lanes)


def _lane(b, lane, rows, template, aligned):
    b.y = BASE + 4 * lane
    if aligned:
        # Translate the separately characterized compact M3 encoder. Its
        # last solid is at x=-4 before translation. The read ADC is unchanged.
        b.dx = 3
        b.pack(lane, -8, "d")
        b.dx = 0
    else:
        b.dac(-1, -8, E, "d", 4 * lane)
    b.wire(-1, -8, S, 8 + rows[-1])
    taps = {}
    for k in range(4):
        taps["weight", "d", k] = b.probes["weight", "d", 4 * lane + k]
    for row, z in enumerate(rows):
        for (x, y, u), raw in template.blocks.items():
            if not lane % 2 and (x, y-BASE, u) == (-5, -2, 2):
                # The upper station is two inversions further away.
                require(raw.startswith("repeater[delay=1,"), "changed equalizer")
                raw = raw.replace("delay=1", "delay=3")
            b.put(x, z + u, raw, y - BASE)
        for tag, (x, y, u) in template.probes.items():
            taps[tag, row] = b.point(x, z + u, y - BASE)
        b.diode(4, z - 1, S, delay=1)
        taps["read", row] = b.diode(4, z, E, sub=True)
    end = rows[-1] + 8
    b.block(5, 0)
    b.wire(5, 0, S, end)
    bus = taps["bus"] = b.wire(5, end, W, 2)
    adc = hex_adc_balanced.build(bus)
    for (x, y, z), state in adc.blocks.items():
        b.put(x, z, state, y - b.y)
    for tag, points in (("residual", adc.adc), ("threshold", adc.thresholds),
                        ("correction", adc.corrections)):
        for weight, p in zip((8, 4, 2), points, strict=True):
            taps[tag, weight] = p
    b.outputs.extend(adc.outputs)
    b.probes.update({(lane, key): p for key, p in taps.items()})
    b.lane_probes.append(taps)
    b.y = BASE


def build(width=32, *, aligned=False):
    require(type(width) is int and width in (8, 16, 24, 32),
            "a word must occupy one to four complete byte slices")
    if aligned:
        from .bridge import Bridge
        b = Bridge(width, variant=5)
    else:
        b = Tiles()
    b.depth, b.width, b.reads = 8, width, 1
    rows = [8 * i for i in range(b.depth)]
    b.lane_probes, b.outputs = [], []
    _columns(b, [z + 2 for z in rows], width // 8)
    _read_select(b, [z - 2 for z in rows], width // 4)
    template = retained_edge.station()
    for lane in range(width // 4):
        _lane(b, lane, rows, template, aligned)
    b.inputs = [b.pins[tag, i] for tag, count in
                (("d", width), ("wa", 3), ("ra", 3), ("we", width // 8))
                for i in range(count)] + [b.pins["clk"]]
    require(len(b.pins) == len(b.inputs) == len(set(b.inputs)) and len(b.outputs) == width,
            "missing byte or control contact")
    return b
