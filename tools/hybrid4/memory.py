"""Two-bank nibble memory with explicit level storage and independent word selectors.

Four bits travel on one physical comparator channel. In a two-read array
the first sense line is also the forward-only write bus during WE. The
enable is asserted before CLK and held across the complete write aperture.
"""

from __future__ import annotations

from tools.weave3_micro.meter import require
from .geometry import BASE, Tiles, E, W, N, S
from . import wallclock


def _transpose(b):
    """Exchange the X/Z axes to bring all capture drops to a common orientation."""

    def pos(p):
        return p[2], p[1], p[0]

    def turn(s):
        kind, sep, attrs = s.partition("[")
        if not sep:
            return s
        face = {
            "east": "south",
            "west": "north",
            "south": "east",
            "north": "west",
            "up": "up",
            "down": "down",
        }
        tokens = attrs[:-1].split(",")
        return (
            kind
            + "["
            + ",".join(("facing=" + face[x[7:]] if x.startswith("facing=") else x) for x in tokens)
            + "]"
        )

    b.blocks = {pos(p): turn(s) for p, s in b.blocks.items()}
    b.late = list(map(pos, b.late))
    b.pins = {key: pos(p) for key, p in b.pins.items()}
    b.probes = {key: pos(p) for key, p in b.probes.items()}
    b.outputs = list(map(pos, b.outputs))


class Memory(Tiles):
    STRIDE = 8
    PITCH = 8
    OFFSET = 9

    def __init__(self, depth, width, reads, variant=2, *, read_origin=None):
        super().__init__()
        require(variant in (1, 2, 3, 4, 5, 6, 7), "unknown physical array variant")
        self.variant = variant
        self.read_origin = read_origin
        if variant >= 3:
            self.PITCH = 4
        if variant >= 4:
            self.STRIDE = 6
        require(
            depth == 16 and width in (4, 8, 16, 32) and reads in (1, 2), "unsupported memory frame"
        )
        self.depth, self.width, self.reads = depth, width, reads
        self.spacer = 2 if variant >= 4 and reads == 2 else 0
        self.wall_we = variant in (5, 6) and reads == 2
        self.read_blank = variant >= 6 and reads == 2
        self.aw = (depth - 1).bit_length()
        self.lanes = width // 4
        self.rows = depth // 2
        self.tail = (self.rows - 1) * self.STRIDE
        self.capture_levels = [
            j * self.PITCH + (-2 if variant >= 3 else 2) for j in range(self.lanes)
        ]

    def _rail(self, x, z, h, lo, hi):
        """Drive only as far as the first and last real row on this polarity."""
        if lo < z:
            self.wire(x, z, N, z - lo, h, bit=True)
        if hi > z:
            self.wire(x, z, S, hi - z, h, bit=True)

    def _ceiling_pin(self, key, x, z, h):
        require(key not in self.pins, "duplicate center drive")
        self.pins[key] = self.put(x, z, "lever[face=ceiling,facing=north]", h - 1)

    def _we_source(self):
        if self.variant == 1:
            return -8
        if self.wall_we:
            return -10
        if self.spacer:
            return -4
        return self._middle() + (2 if self.reads == 1 else -4)

    def _middle(self):
        return self.tail // 4 * 2

    def decoder(self, bus, output_height, dz, off, *, write=False, share=False):
        """Collect low-bit mismatches once and add the high literal at each fork."""
        rail = output_height - 6
        center = self.variant >= 2
        start = self._middle() + dz if center else -8
        if not write and self.read_origin is not None:
            start = self.read_origin
        lines = {}
        for i, x in enumerate((-6, -2, 2)):
            self.block(x, start, rail - 2)
            if center:
                self._ceiling_pin((bus, i), x, start, rail - 2)
            else:
                self.pin((bus, i), x, start, rail - 2, side=N)
            self.rise(x, start, rail - 2, 2)
            self.bend_up(x, start, E, rail - 2)
            self.bend_up(x + 1, start, E, rail - 1)
            for polarity in (0, 1):
                a = x + 2 * polarity
                lines[i, polarity] = a
                taps = [k * self.STRIDE + dz for k in range(self.rows) if k >> i & 1 == polarity]
                self._rail(a, start, rail, min(taps), max(taps))
        extras = []
        if write:
            self.block(-8, start, rail)
            if center:
                self._ceiling_pin("clk", -8, start, rail)
            else:
                self.pin("clk", -8, start, rail, side=N)
            extras.append(-8)
        if write or share:
            self._rail(6, self._we_source(), rail, dz, self.tail + dz)
            extras.append(6)
        if write:
            self._rail(-8, start, rail, dz, self.tail + dz)
        # The two high address literals feed opposite halves of the array.
        front = start if center else start - 4
        h = rail + 2
        self.block(0, front, h)
        self.pin((bus, 3), 0, front, h, side=N)
        self.wire(0, front, W, 8, h, bit=True)
        self.rise(-8, front, h, 2)
        self.wire(0, front, E, 6, h, bit=True)
        self.bend_up(6, front, E, h)
        self.bend_up(7, front, E, h + 1)
        for s in (-1, 1):
            self._rail(s * 8, front, h + 2, dz, self.tail + dz)
        for row in range(self.rows):
            z = row * self.STRIDE + dz
            cols = [lines[i, row >> i & 1] for i in range(3)] + extras
            for x in cols:
                self.put(x, z, "redstone_torch", rail + 1)
            self.block(0, z, h)
            for x in (min(cols), max(cols)):
                self.block(x, z, h)
                self.wire(x, z, W if x > 0 else E, abs(x), h, bit=True, end=False)
            self.rise(0, z, h, 4)
            for s in (-1, 1):
                self.put(8 * s, z, "redstone_torch", h + 3)
                self.wire(0, z, (s, 0), self.OFFSET + off, output_height, bit=True)

    def controls(self):
        self.y = BASE
        we_z = self._we_source()
        dual = self.reads == 2
        near_h, far_h = (-20, -28) if self.spacer else (-28, -20)
        we_h = (far_h - 8 if self.read_blank else near_h - 8) if dual else -16
        if self.wall_we:
            # One independent receiver per data plane. The lower two taps
            # qualify the write port and inhibit the first read port.
            self.rise(6, we_z, near_h - 8, 2)
            if self.read_blank:
                self.rise(6, we_z, far_h - 8, 2)
            self.decoder("r0", near_h, 4, 1, share=True)
            for y in self.capture_levels:
                self.line([(6, we_z), (6, -12), (2, -12)], y, bit=True)
                self.rise(2, -12, y, 2)
        else:
            self.block(6, we_z, we_h)
            if self.variant >= 2:
                self._ceiling_pin("we", 6, we_z, we_h)
            else:
                self.pin("we", 6, we_z, we_h, side=N)
        if dual and not self.wall_we:
            self.rise(6, we_z, we_h, -16 - we_h)
            self.decoder("r0", near_h, 4, 1, share=True)
            # D is admitted on WE, not on the later word aperture.
            if self.spacer:
                self.wire(6, we_z, N, 8 + we_z, -16, bit=True)
            elif self.variant >= 2:
                self.wire(6, 2, N, 10, -16, bit=True)
            self.rise(6, -8, -16, 12)
            self.line([(6, -8), (6, -12), (4, -12)], -4, bit=True)
            self.bend_up(4, -12, W, -4)
            self.bend_up(3, -12, W, -3)
            self.rise(2, -12, -2, 2 + (self.lanes - 1) * self.PITCH)
        self.decoder("r" + str(self.reads - 1), far_h, -2, 5 + self.spacer, share=self.read_blank)
        self.decoder("wa", -10, 2, 3 + self.spacer, write=True)
        highest = (self.lanes - 1) * self.PITCH
        for row in range(self.rows):
            z = row * self.STRIDE
            for s in (-1, 1):
                x = (self.OFFSET + 1 + self.spacer) * s
                # Both controls are descendants of the same word line.
                # Feedback reconnects before the slower data-side inhibit.
                self.wire(x, z + 2, N, 2, -10, bit=True)
                self.bend_up(x, z, N, -10)
                self.bend_up(x, z - 1, N, -9)
                self.rise(x, z - 2, -8, highest + 8)
                self.rise(x + 2 * s, z + 2, -10, highest + 10)
                self.rise(x + 4 * s, z - 2, far_h, highest - far_h)
                if self.reads == 2:
                    self.rise(x - s * self.spacer, z + 4, near_h, highest - near_h)

    def cell(self, row, j, s, z):
        """One strong junction and a four-comparator feedback loop."""

        def x(k):
            return s * (self.OFFSET + k + self.spacer)

        if self.spacer:
            self.wire(x(-self.spacer), z, (s, 0), self.spacer)
        self.diode(x(1), z - 1, S, delay=4)
        self.tap(("write", row, j), self.diode(x(1), z, (s, 0), sub=True))
        self.tap(("q", row, j), self.block(x(2), z))
        self.diode(x(3), z + 1, N, delay=1)
        self.tap(("feedback", row, j), self.diode(x(3), z, (-s, 0), sub=True))
        self.line([(x(2), z), (x(2), z - 2), (x(4), z - 2), (x(4), z)])
        self.diode(x(5), z - 1, S, delay=1)
        self.tap(("read", self.reads - 1, row, j), self.diode(x(5), z, (s, 0), sub=True))
        if self.reads == 2:
            self.wire(x(2), z, S, 2)
            if self.spacer:
                self.wire(x(2), z + 2, (-s, 0), self.spacer)
            self.diode(x(1 - self.spacer), z + 3, N, delay=1)
            self.tap(("read", 0, row, j), self.diode(x(1 - self.spacer), z + 2, (-s, 0), sub=True))

    def digit(self, j):
        self.y = BASE + j * self.PITCH
        self.dac(0, -16, E, "d", 4 * j)
        self.tap(("data", j), self.point(-1, -16))
        if self.reads == 2:
            self.wire(0, -16, S, 4, end=False)
            self.diode(1, -12, W, delay=1)
            self.tap(("inlet", j), self.diode(0, -12, S, sub=True))
            self.block(0, -11)
            self.wire(0, -11, S, 3)
        else:
            self.wire(0, -16, S, 8)
        for bank, s in enumerate((-1, 1)):
            inner, outer = s * self.OFFSET, s * (self.OFFSET + 6 + self.spacer)
            self.wire(0, -8, (s, 0), self.OFFSET)
            self.wire(inner, -8, S, 8 + self.tail + (6 if self.reads == 2 else 0))
            if self.reads == 2:
                self.wire(inner, self.tail + 6, (-s, 0), abs(inner), end=s < 0)
            # The input for the return track is the first active sense gate.
            self.block(outer, 0)
            length = self.tail + (14 if self.reads == 2 else 6)
            self.wire(outer, 0, S, length)
            self.wire(outer, length, (-s, 0), abs(outer), end=s < 0)
            for i in range(self.rows):
                self.cell(bank * self.rows + i, j, s, i * self.STRIDE)
        output = []
        if self.reads == 2:
            self.wire(0, self.tail + 6, N, 2)
            output.append(self.receiver(self.tail + 4, -1, 0, j))
        self.wire(0, length, S, 2)
        output.append(self.receiver(length + 2, 1, self.reads - 1, j))
        return output

    def receiver(self, start, d, port, lane):
        """Take four successive residues, then synchronously sample one word."""
        forward = (0, d)
        flat = self.variant >= 3
        step = 5 if flat else 4
        self.tap(("bus", port, lane), self.point(0, start - d))
        for idx, weight in enumerate((8, 4, 2)):
            z = start + d * step * idx
            self.diode(1, z, E)
            self.diode(2, z, E)
            self.ref(3, z - d, weight)
            self.diode(3, z, forward, sub=True)
            self.diode(3, z + d, forward, delay=1)
            self.ref(4, z + 2 * d, weight)
            self.diode(3, z + 2 * d, W, sub=True)
            self.block(2, z + 2 * d)
            self.diode(1, z + 2 * d, W)
            self.diode(0, z + d, forward)
            self.tap(("adc", port, lane, weight), self.diode(0, z + 2 * d, forward, sub=True))
            if flat:
                self.block(0, z + 3 * d)
                self.diode(0, z + 4 * d, forward)
            else:
                self.diode(0, z + 3 * d, forward)
            self.block(0, z + step * d)
        end = start + step * 3 * d
        self.diode(0, end + d, forward)
        self.block(0, end + 2 * d)
        self.diode(1, end + 2 * d, E)
        self.block(2, end + 2 * d)
        if flat:
            return self.flat_locks(start, d)
        center = start + 6 * d
        for side in (N, S):
            self.wire(3, center, side, 6, 2, bit=True)
        outputs = []
        for k in range(4):
            z = start + 4 * k * d
            self.rise(2, z + 2 * d, 0, 4)
            self.rise(3, z, 2, 2)
            self.diode(3, z + d, forward, 4, delay=4 - abs(z - center) // 2)
            self.diode(3, z + 2 * d, E, 4, delay=1, late=True)
            outputs.append(self.put(4, z + 2 * d, "redstone_lamp", 4))
        return list(reversed(outputs))

    def flat_locks(self, start, d):
        """Fit the data and four output locks into a four-block layer pitch."""
        outputs = []
        for shift in (5, 15):
            z = start + shift * d
            self.wire(6, start + 10 * d, (0, d if shift == 15 else -d), 5, -2, bit=True)
            self.wire(6, z, W, 2, -2, bit=True)
            for side, n in ((-d, 2), (d, 3)):
                self.wire(4, z, (0, side), n, -2, bit=True, extra=int(n == 2))
                u = z + side * n
                self.rise(4, u, -2, 2)
                self.diode(3, u, W, delay=1)
                self.diode(2, u, (0, d), delay=1, late=True)
                outputs.append(self.put(2, u + d, "redstone_lamp"))
        return list(reversed(outputs))

    def build(self):
        self.controls()
        outputs = [[] for _ in range(self.reads)]
        for j in range(self.lanes):
            for port, row in enumerate(self.digit(j)):
                outputs[port].extend(row)
            if self.reads == 2:
                for s in (-1, 1):
                    z = self.tail + 10
                    if self.variant >= 3:
                        self.line([(8, z), (8, z + s * 16), (6, z + s * 16)], -2, bit=True)
                    else:
                        self.line([(5, z), (5, z + s * 12), (3, z + s * 12)], 2, bit=True)
        self.outputs = sum(outputs, [])
        _transpose(self)
        self.y = BASE
        if self.wall_we:
            bank_taps = [-36] if self.read_blank else []
            wallclock.install(
                self, self._we_source(), 10, [*bank_taps, -28, -16, *self.capture_levels], "we"
            )
        if self.variant >= 3:
            if self.reads == 1:
                wallclock.install(self, self.tail + 18, 10, self.capture_levels)
            else:
                wallclock.install(self, self.tail + 10, 12, self.capture_levels)
        elif self.reads == 1:
            wallclock.install(self, self.tail + 14, 7, self.capture_levels)
        else:
            wallclock.install(self, self.tail + 10, 9, self.capture_levels)
        keys = [("d", i) for i in range(self.width)]
        for port in ["wa", *("r" + str(i) for i in range(self.reads))]:
            keys.extend((port, i) for i in range(self.aw))
        self.inputs = [self.pins[k] for k in [*keys, "we", "clk", "capture"]]
        return self


def build(depth=16, width=8, reads=1, *, variant=2):
    if variant == 10:
        from .rf_balance import balance

        require(reads == 1, "one independent return required")
        return balance(Memory(depth, width, reads, 4, read_origin=-4).build())
    if variant in (8, 9):
        from . import rf_compact
        from .rf_balance import equalize_banks

        layout = rf_compact.build(depth, width, reads)
        return equalize_banks(layout) if variant == 9 else layout
    return Memory(depth, width, reads, variant).build()
