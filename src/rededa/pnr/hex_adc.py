"""Four physical bit rails from one 0..15 strength on an eight-block pitch.

The caller owns the input conductor. At each threshold the positive
correction is exactly the corresponding weight or zero. Subtract it and
feed the residue to the next stage. Only restored binary levels leave
the cell. X decreases along the data path, with bit zero at the lower Z.
"""

from __future__ import annotations

from dataclasses import dataclass

from .hex import N, S, W, REAR

Point = tuple[int, int, int]


@dataclass
class ADC:
    input: Point
    blocks: dict[Point, str]
    adc: tuple[Point, ...]
    out: tuple[Point, ...]
    outputs: tuple[Point, ...]
    thresholds: tuple[Point, ...]
    corrections: tuple[Point, ...]
    late: tuple[Point, ...]
    span: int = 20
    pitch: int = 8

    @property
    def residuals(self):
        return self.adc

    @property
    def readers(self):
        return self.out


def build(origin=(0, 6, 2)):
    """Place one cell. The supplied origin is the incoming strong junction."""
    if len(origin) != 3 or not all(type(v) is int for v in origin):
        raise ValueError("expected an integer ADC input position")
    x0, h, z0 = origin
    blocks = {}
    refs = []
    thresholds = []
    corrections = []
    residuals = []

    def point(u, z, dh=0):
        return x0 - u, h + dh, z0 - 2 + z

    def put(u, z, material, dh=0):
        p = point(u, z, dh)
        if p in blocks or p == tuple(origin):
            raise ValueError(f"ADC collision at {p}")
        blocks[p] = material
        return p

    def solid(u, z):
        return put(u, z, "cyan_concrete")

    def diode(u, z, d=W, *, bit=False, sub=False):
        put(u, z, "light_blue_stained_glass", -1)
        mode = (
            "repeater[delay=1" if bit else "comparator[mode=" + ("subtract" if sub else "compare")
        )
        return put(u, z, mode + ",facing=" + REAR[d] + "]")

    def ref(u, z, weight):
        refs.append(put(u, z, f"composter[level={weight}]"))

    diode(0, 1, N)
    solid(0, 0)
    diode(1, 0)
    solid(2, 0)
    for u, weight in ((2, 8), (8, 4), (14, 2)):
        diode(u, 1, S)
        diode(u, 2, S)
        ref(u - 1, 3, weight)
        thresholds.append(diode(u, 3, sub=True))
        diode(u + 1, 3, bit=True)
        ref(u + 2, 4, weight)
        corrections.append(diode(u + 2, 3, N, sub=True))
        solid(u + 2, 2)
        diode(u + 2, 1, N)
        diode(u + 1, 0)
        residuals.append(diode(u + 2, 0, sub=True))
        solid(u + 3, 0)
        if weight > 2:
            diode(u + 4, 0)
            diode(u + 5, 0)
            solid(u + 6, 0)
        diode(u + 3, 2, bit=True)
        solid(u + 4, 2)

    # The most significant bit bypasses both following stages.
    diode(6, 3, S, bit=True)
    solid(6, 4)
    diode(6, 5, S, bit=True)
    solid(6, 6)
    for u in range(7, 19, 2):
        diode(u, 6, bit=True)
        solid(u + 1, 6)
    # Bring the next bit behind the final 2-strength reference. Two
    # horizontal inversions restore its polarity and allow a one-site turn.
    diode(12, 3, S, bit=True)
    diode(12, 4, S, bit=True)
    solid(12, 5)
    diode(13, 5, bit=True)
    solid(14, 5)
    put(15, 5, "redstone_wall_torch[facing=west]")
    diode(16, 5, bit=True)
    solid(17, 5)
    put(17, 4, "redstone_wall_torch[facing=north]")
    diode(18, 4, bit=True)
    diode(18, 0, bit=True)
    out = tuple(diode(19, z, bit=True) for z in range(0, 8, 2))
    pads = tuple(solid(20, z) for z in range(0, 8, 2))
    return ADC(
        tuple(origin),
        blocks,
        tuple(residuals),
        out,
        pads,
        tuple(thresholds),
        tuple(corrections),
        tuple(refs),
    )
