"""Open, reprogrammable word socket. No bit in the placement depends on its image."""

from __future__ import annotations

from .geometry import BASE, S
from .memory import Memory, _transpose
from . import wallclock


class Rom(Memory):
    def __init__(self, depth, width):
        super().__init__(depth, width, 1, variant=4)
        self.STRIDE = 4
        self.tail = (self.rows - 1) * self.STRIDE
        self.cells = [[] for _ in range(self.depth)]

    def build(self):
        self.y = BASE
        self.decoder("address", -4, -2, 1)
        span = self.OFFSET + 2
        for row in range(self.rows):
            z = self.STRIDE * row
            for side in (-1, 1):
                self.rise((span - 1) * side, z - 2, -4, 4 + (self.lanes - 1) * self.PITCH)
        self.outputs = []
        end = self.tail + 4
        for j in range(self.lanes):
            self.y = BASE + self.PITCH * j
            for bank, side in enumerate((-1, 1)):
                x = span * side
                self.block(x, 0)
                self.wire(x, 0, S, end)
                self.wire(x, end, (-side, 0), span, end=side < 0)
                for i in range(self.rows):
                    z = i * self.STRIDE
                    row = bank * self.rows + i
                    cell = self.put(x - 3 * side, z, "barrel[facing=up,open=false]")
                    self.cells[row].append((cell[2], cell[1], cell[0]))
                    self.diode(x - 2 * side, z, (side, 0))
                    self.diode(x - side, z - 1, S, delay=1)
                    self.tap(("read", row, j), self.diode(x - side, z, (side, 0), sub=True))
            self.wire(0, end, S, 2)
            self.outputs.extend(self.receiver(end + 2, 1, 0, j))
        self.probes = {
            (k[0], *k[2:]) if k[0] in ("adc", "bus") else k: v for k, v in self.probes.items()
        }
        _transpose(self)
        self.y = BASE
        wallclock.install(self, end + 12, 10, self.capture_levels)
        self.inputs = [self.pins["address", i] for i in range(self.aw)] + [self.pins["capture"]]
        self.cells = tuple(map(tuple, self.cells))
        return self


def build(depth=16, width=32, *, aligned=False):
    layout = Rom(depth, width)
    if not aligned:
        return layout.build()
    from .rf_balance import balance

    layout.read_origin = -4
    return balance(layout.build())
