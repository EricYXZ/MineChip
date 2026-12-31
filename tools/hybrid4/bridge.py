"""Clocked 32-bit bridge between binary logic and two 4-bit data channels.

The load selects an incoming word or a freshly encoded immediate. At the
receiving end the converter locks precede the Boolean network. A second
independent command publishes writeback, masked data and its nonzero flag.
"""

from __future__ import annotations

from tools.weave3_micro.meter import require
from . import wallclock
from .geometry import Tiles, BASE, E, N, S, W

PITCH = 8


class Bridge(Tiles):
    def __init__(self, width, *, variant=1, span=0):
        super().__init__()
        require(
            variant in (1, 2, 3, 4, 5)
            and type(span) is int
            and span >= 0
            and span % 2 == 0
            and (not span or variant >= 2),
            "unsupported transfer corridor",
        )
        self.variant = variant
        self.span = span
        self.dx = 0
        require(width >= 4 and not width % 4 and width <= 64, "invalid nibble width")
        self.width = width
        self.lanes = width // 4
        self.sections = {}
        self.stage = "input"
        self.published = [[], []]

    def point(self, x, z, h=0):
        return super().point(x + self.dx, z, h)

    def put(self, *args, **kwargs):
        p = super().put(*args, **kwargs)
        self.sections.setdefault(self.stage, []).append(p)
        return p

    def pack(self, j, z, name):
        """Restore every selected weight at the same effective output RT."""
        self.stage = "dac_" + name
        if self.variant >= 2:
            self.ref(-11, z)
            for i in range(4):
                x = i - 10
                side = 1 if i % 2 == 0 else -1
                lead = -1 if i < 2 else 1
                self.block(x + 2 * lead, z + side, -1)
                self.pin((name, 4 * j + i), x + 2 * lead, z + side, -1)
                self.diode(x + lead, z + side, (-lead, 0), delay=i + 1)
                self.ref(x, z + 2 * side, 1 << i)
                self.tap(("weight", name, 4 * j + i), self.diode(x, z + side, (0, -side), sub=True))
                self.diode(x, z, E, sub=True)
            self.block(-6, z)
            self.wire(-6, z, E, 2)
            self.tap(("packed", name, j), self.point(-5, z))
            return
        self.ref(-24, z)
        for i in range(4):
            x = 4 * i - 23
            self.block(x - 2, z + 3)
            self.pin((name, 4 * j + i), x - 2, z + 3)
            self.diode(x - 2, z + 2, N, delay=i + 1)
            self.block(x - 2, z + 1)
            self.diode(x - 1, z + 1, E, delay=i + 1)
            self.ref(x, z + 2, 1 << i)
            self.tap(("weight", name, 4 * j + i), self.diode(x, z + 1, N, sub=True))
            self.diode(x, z, E, sub=True)
            self.block(x + 1, z)
            self.diode(x + 2, z, E)
            self.block(x + 3, z)
        self.tap(("packed", name, j), self.point(-9, z))

    def multiplexer(self, j):
        self.stage = "selector"
        if self.variant >= 2:
            self.wire(-10, 9, N, 2, -4, bit=True)
            self.wire(-10, 7, E, 4, -4, bit=True, extra=1)
            self.rise(-6, 7, -4, 4)
            self.wire(-10, 9, E, 2, -4, bit=True, extra=2)
            self.bend_up(-8, 9, E, -4)
            self.bend_up(-7, 9, E, -3)
            self.rise(-6, 9, -2, 2)
            self.links(j, -4)
            return
        self.wire(-18, 9, N, 2, -4, bit=True)
        self.wire(-18, 7, E, 8, -4, bit=True, extra=3)
        self.rise(-10, 7, -4, 4)
        self.wire(-18, 9, E, 6, -4, bit=True, extra=4)
        self.bend_up(-12, 9, E, -4)
        self.bend_up(-11, 9, E, -3)
        self.rise(-10, 9, -2, 2)
        self.links(j, -8)

    def links(self, j, x):
        self.stage = "mux"
        for name, z, d in (("a", 0, S), ("i", 16, N)):
            self.wire(x, z, d, 6)
            u = 8 - d[1]
            self.diode(x - 1, u, E, delay=1)
            self.tap(("arm", name, j), self.diode(x, u, d, sub=True))
        self.block(x, 8)
        for z, label in ((0, "x"), (8, "t")):
            self.stage = "bus_" + label
            self.wire(x, z, E, self.span - x)
            self.tap(("bus", label, j), self.point(self.span - 1, z))

    def adc(self, j, z, v, label):
        self.stage = "adc_" + label
        for i, weight in enumerate((8, 4, 2)):
            x = 5 * i
            self.diode(x, z + v, (0, v))
            self.diode(x, z + 2 * v, (0, v))
            self.ref(x - 1, z + 3 * v, weight)
            self.diode(x, z + 3 * v, E, sub=True)
            self.diode(x + 1, z + 3 * v, E, delay=1)
            self.diode(x + 2, z + 3 * v, (0, -v), sub=True)
            self.block(x + 2, z + 2 * v)
            self.diode(x + 2, z + v, (0, -v))
            self.diode(x + 1, z, E)
            self.tap(("adc", label, j, weight), self.diode(x + 2, z, E, sub=True))
            self.block(x + 3, z)
            self.diode(x + 4, z, E)
            self.block(x + 5, z)
        self.diode(16, z, E)
        self.block(17, z)
        self.diode(17, z + v, (0, v))
        self.block(17, z + 2 * v)
        self.stage = "sample"
        for k in range(4):
            u = 5 * k + 3
            self.diode(u, z + 3 * v, (0, -v), delay=1)
            self.tap(
                ("front", label, 4 * j + 3 - k), self.diode(u, z + 2 * v, E, delay=1, late=True)
            )
            self.block(u + 1, z + 2 * v)

    def sample_lines(self):
        self.stage = "sample"
        if self.variant < 5:
            self.wire(10, 8, N, 2, -2, bit=True)
        for d in (-1, 1):
            x = 10 + d * 5
            self.wire(10, 6, (d, 0), 5, -2, bit=True)
            self.wire(x, 6, N, 2, -2, bit=True)
            for side, n in ((W, 2), (E, 3)):
                self.wire(x, 4, side, n, -2, bit=True, extra=int(n == 2))
                self.rise(x + n * side[0], 4, -2, 2)

    def logic(self, j):
        """A De Morgan product per bit, with a single shared nonzero reduction."""
        words = [[], []]
        for k in range(4):
            x = 4 + 5 * k
            self.stage = "boolean"
            self.rise(x, 2, 0, 2)
            self.rise(x, 6, 0, 4)
            self.diode(x, 3, S, 2, delay=1)
            self.diode(x, 5, N, 2, delay=1)
            self.block(x, 4, 2)
            self.tap(("and", 4 * j + 3 - k), self.rise(x, 4, 2, 2))
            self.stage = "predicate"
            self.wire(x, 4, W, 2, 4, bit=True)
            self.wire(x - 2, 4, N, 4, 4, bit=True)
            if k:
                self.wire(x - 7, 0, E, 5, 4, bit=True, end=False)
            self.stage = "commit"
            for p, z, d in ((0, 7, S), (1, 3, N)):
                delay = 3 if self.variant == 4 and p == 0 else 1
                if self.variant >= 5 and x == 9:
                    delay = 2
                self.diode(x + 1, z, W, 4, delay=delay)
                self.diode(x, z, d, 4, delay=1, late=True)
                words[p].append(self.put(x, z + d[1], "redstone_lamp", 4))
        for dest, row in zip(self.published, words, strict=True):
            dest.extend(reversed(row))
        self.stage = "predicate"
        self.wire(17, 0, E, 4, 4, bit=True, end=j == 0)
        self.tap(("any", j), self.point(21, 0, 4))
        if j + 1 < self.lanes:
            self.rise(21, 0, 4, PITCH)
        else:
            self.wire(21, 0, E, 2, 4, bit=True)
            self.stage = "commit"
            if self.variant >= 3:
                self.wire(23, 0, S, 2, 4, bit=True)
                self.diode(22, 3, E, 4, delay=1)
                self.diode(23, 3, S, 4, delay=1, late=True)
                self.flag = self.put(23, 4, "redstone_lamp", 4)
            else:
                self.diode(24, 0, E, 4, delay=1, late=True)
                self.flag = self.put(25, 0, "redstone_lamp", 4)

    def commit_lines(self, j):
        self.stage = "commit"
        if self.variant >= 5:
            self.wire(13, 7, N, 2, 2, bit=True)
            self.rise(13, 5, 2, 2)
            self.wire(13, 5, W, 2, 4, bit=True)
            self.wire(11, 5, W, 5, 4, bit=True)
            self.wire(13, 5, E, 3, 4, bit=True)
            self.wire(16, 5, E, 5, 4, bit=True)
            for x, max_delay in ((6, 1), (11, 3), (16, 3), (21, 0)):
                for direction in (N, S):
                    self.wire(x, 5, direction, 2, 4, bit=True, extra=max_delay)
            return
        if self.variant >= 3:
            common = self.variant == 4
            h = 4 if common else 2
            z = 10 if common else 7
            if common:
                self.rise(13, z, 2, 2)
            self.wire(13, z, W, 2, h, bit=True)
            self.wire(11, z, W, 5, h, bit=True)
            self.wire(13, z, E, 3, h, bit=True)
            self.wire(16, z, E, 5, h, bit=True)
            for x, extra in ((6, 1), (11, 4), (16, 3), (21, 0)):
                if common:
                    self.wire(x, z, N, 3, h, bit=True, extra=extra)
                    self.wire(x, 7, N, 4, h, bit=True)
                else:
                    # A single delay element has three spare RT. The
                    # fourth RT goes on the terminal of the short arm.
                    self.wire(x, z, N, 2, h, bit=True, extra=min(3, extra))
                    self.rise(x, 5, h, 2)
                    for direction in (N, S):
                        self.wire(x, 5, direction, 2, 4, bit=True, extra=max(0, extra - 3))
            return
        self.wire(14, 9, W, 3, 2, bit=True)
        self.wire(11, 9, W, 5, 2, bit=True)
        self.wire(14, 9, E, 2, 2, bit=True)
        self.wire(16, 9, E, 5, 2, bit=True)
        for x, extra in ((6, 2), (11, 5), (16, 6), (21, 3)):
            self.wire(x, 9, N, 4, 2, bit=True, extra=extra)
            self.rise(x, 5, 2, 2)
            for direction in (N, S):
                self.wire(x, 5, direction, 2, 4, bit=True)
        if j + 1 == self.lanes:
            self.wire(21, 9, E, 3, 2, bit=True)
            self.wire(24, 9, N, 7, 2, bit=True)
            self.rise(24, 2, 2, 2)
            self.diode(24, 1, N, 4, delay=1)

    def build(self):
        for j in range(self.lanes):
            self.y = BASE + j * PITCH
            self.dx = -self.span
            self.pack(j, 0, "a")
            self.pack(j, 16, "i")
            self.multiplexer(j)
            self.dx = 0
            self.stage = "adc_shared"
            for i, w in enumerate((8, 4, 2)):
                self.ref(5 * i + 2, 4, w)
            self.adc(j, 0, 1, "x")
            self.adc(j, 8, -1, "t")
            self.sample_lines()
            self.logic(j)
            self.commit_lines(j)
        self.y = BASE
        source = -10 - self.span if self.variant >= 2 else -18
        commit = (13, 10 if self.variant == 4 else 7) if self.variant >= 3 else (14, 9)
        for command, x, z, h in (
            ("sel", source, 13, -4),
            ("sample", 10, 10 if self.variant >= 5 else 12, -2),
            ("commit", commit[0], commit[1] + 4, 2),
        ):
            self.stage = "selector" if command == "sel" else command
            wallclock.install(self, x, z, [j * PITCH + h for j in range(self.lanes)], command)
        self.inputs = [
            self.pins[k]
            for k in [
                *((name, i) for name in ("a", "i") for i in range(self.width)),
                "sel",
                "sample",
                "commit",
            ]
        ]
        self.outputs = [*self.published[0], *self.published[1], self.flag]
        return self


def build(width=32, *, variant=1, span=0):
    return Bridge(width, variant=variant, span=span).build()
