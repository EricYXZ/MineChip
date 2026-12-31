"""Balanced two-branch strong-signal nibble converter on pitch eight.

The three subtractors remove 8, 4 and 2. Their correction junctions feed
the restored upper bits as well as the next residual. No dust, movable
blocks, clocks or programmable inputs are introduced by this receiver.
"""

from __future__ import annotations

from .hex import N, S, W, REAR
from .hex_adc import ADC

SPAN = 30


def build(origin=(0, 6, 2)):
    """The caller supplies the input strong junction. Return west-facing rails."""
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

    # The first reference occupies the free site next to the incoming
    # comparator, one column east of the junction and two rows south.
    for start, k in ((0, 8), (10, 4), (20, 2)):
        # The delayed data approaches the subtractor from the east.
        diode(start, 1, N)
        junction(start, 0)
        for j in range(1, 7):
            diode(start + j, 0)
        # Saturate max(0, k - input) to a binary level. The second
        # subtractor then sends exactly zero or k to both consumers.
        diode(start, 3, S)
        reference(start - 1, 4, k)
        thresholds.append(diode(start, 4, subtract=True))
        for j in (1, 3, 5):
            buffer(start + j, 4)
            junction(start + j + 1, 4)
        buffer(start + 6, 3, N)
        reference(start + 5, 2, k)
        corrections.append(diode(start + 6, 2, subtract=True))
        junction(start + 7, 2)
        diode(start + 7, 1, N)
        residues.append(diode(start + 7, 0, subtract=True))
        if k > 2:
            junction(start + 8, 0)
            diode(start + 8, 1, S)
            junction(start + 8, 2)
            diode(start + 9, 2)
            junction(start + 10, 2)

    # MSB and the next-highest bit bypass subsequent stages together.
    buffer(7, 3, S)
    junction(7, 4)
    buffer(7, 5, S)
    junction(7, 6)
    for u in range(8, 28, 2):
        buffer(u, 6)
        junction(u + 1, 6)
    buffer(28, 6)
    buffer(17, 3, S)
    buffer(17, 4, S)
    junction(17, 5)
    for u in range(18, 26, 2):
        buffer(u, 5)
        junction(u + 1, 5)
    put(26, 5, "redstone_wall_torch[facing=west]")
    buffer(27, 5)
    junction(28, 5)
    put(28, 4, "redstone_wall_torch[facing=north]")
    buffer(28, 2)
    # Every residual drives an ordinary conductor first. This gives the
    # side correction priority over the subtractor even at the last digit.
    junction(28, 0)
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
