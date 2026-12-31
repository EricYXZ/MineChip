"""A dual-return memory with a common sampling tree and aligned address fronts.

The two ADC data paths face each other. Only the fixed weight references
and the four capture drivers per nibble are shared between the ports.
"""

from __future__ import annotations
from tools.weave3_micro.meter import require
from .geometry import BASE, E, N, S, W
from .memory import Memory
from . import wallclock


class Compact(Memory):
    def __init__(self, depth=16, width=32, *, starts=(-12, -6), join=-7):
        super().__init__(depth, width, 2, variant=7)
        self.starts = starts
        self.join = join
        self.feed = None

    def _middle(self):
        return super()._middle() if self.feed is None else self.feed

    def decoder(self, bus, output_height, dz, off, *, write=False, share=False):
        if not write:
            self.feed = self.starts[int(off > 1)] - dz
        super().decoder(bus, output_height, dz, off, write=write, share=share)
        self.feed = None

    def digit(self, j):
        self.y = BASE + self.PITCH * j
        self.dac(0, -16, E, "d", 4 * j)
        self.tap(("data", j), self.point(-1, -16))
        self.wire(0, -16, S, 4, end=False)
        self.diode(1, -12, W, delay=1)
        self.tap(("inlet", j), self.diode(0, -12, S, sub=True))
        self.block(0, -11)
        self.wire(0, -11, S, 3)
        a, b = self.tail + 6, self.tail + 18
        for bank, s in enumerate((-1, 1)):
            inner, outer = self.OFFSET * s, (self.OFFSET + 6 + self.spacer) * s
            self.wire(0, -8, (s, 0), self.OFFSET)
            self.wire(inner, -8, S, a + 8)
            self.wire(inner, a, (-s, 0), abs(inner - self.join), end=s < 0)
            self.block(outer, 0)
            self.wire(outer, 0, S, b)
            self.wire(outer, b, (-s, 0), abs(outer - self.join), end=s < 0)
            for i in range(self.rows):
                self.cell(self.rows * bank + i, j, s, i * self.STRIDE)
        mid = (a + b) // 2
        for i, weight in enumerate((8, 4, 2)):
            self.ref(self.join + 5 * i + 2, mid, weight)
        ports = [
            self.receiver_pair(j, port, start, step)
            for port, start, step in ((0, a, 1), (1, b, -1))
        ]
        x = self.join + 10
        self.wire(x, mid + 4, N, 2, -2, bit=True)
        for s in (-1, 1):
            u = x + s * 5
            self.wire(x, mid + 2, (s, 0), 5, -2, bit=True)
            self.wire(u, mid + 2, N, 2, -2, bit=True)
            for side, n in ((W, 2), (E, 3)):
                self.wire(u, mid, side, n, -2, bit=True, extra=int(n == 2))
                self.rise(u + n * side[0], mid, -2, 2)
        return ports

    def receiver_pair(self, j, port, base, step):
        x, z = self.join, base + 2 * step
        inward, outward = (0, step), (0, -step)
        self.wire(x, base, inward, 2)
        self.tap(("bus", port, j), self.point(x, base + step))
        for i, w in enumerate((8, 4, 2)):
            u = x + 5 * i
            self.diode(u, z + step, inward)
            self.diode(u, z + 2 * step, inward)
            self.ref(u - 1, z + 3 * step, w)
            self.diode(u, z + 3 * step, E, sub=True)
            self.diode(u + 1, z + 3 * step, E, delay=1)
            self.diode(u + 2, z + 3 * step, outward, sub=True)
            self.block(u + 2, z + 2 * step)
            self.diode(u + 2, z + step, outward)
            self.diode(u + 1, z, E)
            self.tap(("adc", port, j, w), self.diode(u + 2, z, E, sub=True))
            self.block(u + 3, z)
            self.diode(u + 4, z, E)
            self.block(u + 5, z)
        self.diode(x + 16, z, E)
        self.block(x + 17, z)
        self.diode(x + 17, z + step, inward)
        self.block(x + 17, z + 2 * step)
        lights = []
        for i in range(4):
            u = x + 3 + 5 * i
            self.diode(u, z + 3 * step, outward, delay=1)
            self.diode(u, z + 2 * step, E, delay=1, late=True)
            lights.append(self.put(u + 1, z + 2 * step, "redstone_lamp"))
        return list(reversed(lights))

    def build(self, *, align=True):
        self.controls()
        outputs = [[], []]
        for j in range(self.lanes):
            for row, lamp in zip(outputs, self.digit(j), strict=True):
                row.extend(lamp)
        self.outputs = sum(outputs, [])
        self.y = BASE
        wallclock.install(self, self.join + 10, self.tail + 20, self.capture_levels)
        keys = [("d", i) for i in range(self.width)]
        for port in ("wa", "r0", "r1"):
            keys.extend((port, i) for i in range(self.aw))
        self.inputs = [self.pins[k] for k in [*keys, "we", "clk", "capture"]]
        if align:
            from .rf_balance import balance

            balance(self, starts=self.starts, transposed=False)
        return self


def build(depth=16, width=32, reads=2, *, starts=(-12, -6), join=-7, align=True):
    require(reads == 2, "two dedicated output sets required")
    return Compact(depth, width, starts=starts, join=join).build(align=align)
