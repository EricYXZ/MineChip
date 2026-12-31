"""Folded 22-block balanced ADC, anchored at the last voltage collector.

Here the row count, edit locations, active-low decoder and strength masks
are the released ones. Only the two-block post-collector tail is reclaimed.
Each digit uses an outer analog path and a U-shaped threshold leg, both
six redstone ticks to the subtractor. The first nibble shares no constants
or signal contacts with its neighbours.
"""

from __future__ import annotations

from .hex import N, REAR, S, W
from .hex_adc import ADC

SPAN = 22
RECEIVER = "balanced22"


def build(origin=(0, 6, 2)):
    """Receive 0..15 at the last merge, return four westbound restored bits."""
    if len(origin) != 3 or not all(type(v) is int for v in origin):
        raise ValueError("expected an integer ADC input position")
    x, y, base = origin
    cells = {}
    late, thresholds, corrections, residues = [], [], [], []

    def put(u, z, state, dy=0):
        p = x - u, y + dy, base - 2 + z
        if p == tuple(origin) or p in cells:
            raise ValueError(f"ADC collision at {p}")
        cells[p] = state
        return p

    def junction(u, z):
        return put(u, z, "cyan_concrete")

    def diode(u, z, d=W, *, binary=False, subtract=False):
        put(u, z, "light_blue_stained_glass", -1)
        kind = (
            "repeater[delay=1"
            if binary
            else "comparator[mode=" + ("subtract" if subtract else "compare")
        )
        return put(u, z, kind + ",facing=" + REAR[d] + "]")

    def buffer(u, z, d=W):
        return diode(u, z, d, binary=True)

    def reference(u, z, level):
        late.append(put(u, z, f"composter[level={level}]"))

    for a, k in ((0, 8), (6, 4), (12, 2)):
        # Two northbound analog comparators, two westbound and two southbound.
        # The intervening conductors are also the three bends of the delay.
        diode(a, 1, N)
        diode(a, 0, N)
        junction(a, -1)
        diode(a + 1, -1)
        junction(a + 2, -1)
        diode(a + 3, -1)
        junction(a + 4, -1)
        diode(a + 4, 0, S)
        diode(a + 4, 1, S)
        junction(a + 4, 2)

        # x -> k-x -> 0/15 -> k-mask -> forward -> side. Both paths end
        # on a conductor before the final diode feeding the residual.
        diode(a + 1, 2)
        reference(a + 2, 1, k)
        thresholds.append(diode(a + 2, 2, S, subtract=True))
        buffer(a + 2, 3, S)
        reference(a + 1, 4, k)
        corrections.append(diode(a + 2, 4, subtract=True))
        junction(a + 3, 4)
        diode(a + 4, 4)
        junction(a + 5, 4)
        diode(a + 5, 3, N)
        residues.append(diode(a + 5, 2, subtract=True))
        junction(a + 6, 2)

    # The positive 8-bit weight bypasses the other two subtractors.
    buffer(3, 5, S)
    junction(3, 6)
    for u in range(4, 20, 2):
        buffer(u, 6)
        junction(u + 1, 6)
    buffer(20, 6)

    # Two horizontal inversions turn a binary signal through single-cell
    # corners. No inter-channel node or vertical device is required.
    put(9, 5, "redstone_wall_torch[facing=south]")
    for u in range(10, 18, 2):
        buffer(u, 5)
        junction(u + 1, 5)
    buffer(18, 5)
    buffer(19, 5)
    junction(20, 5)
    put(20, 4, "redstone_wall_torch[facing=north]")

    buffer(18, 4)
    junction(19, 4)
    buffer(19, 3, N)
    junction(19, 2)
    buffer(20, 2)
    buffer(18, 1, N)
    junction(18, 0)
    buffer(19, 0)
    junction(20, 0)
    out = tuple(buffer(SPAN - 1, z) for z in range(0, 8, 2))
    outputs = tuple(junction(SPAN, z) for z in range(0, 8, 2))
    return ADC(
        tuple(origin),
        cells,
        tuple(residues),
        out,
        outputs,
        tuple(thresholds),
        tuple(corrections),
        tuple(late),
        span=SPAN,
    )
