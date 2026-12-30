"""Single-word, clock-gated register tile with an unconditionally visible read port.

One physical edge detector and a shared enable drive a balanced tree of
side locks. The data terminals are free D inputs. Unlike an SRAM macro the
tile has no address arm and no read selector along the Q path.
"""

from __future__ import annotations

from . import forest, near_bank
from .clocktree import EAST, NORTH, SOUTH, WEST
from .layout import TORCH


def control(p, site, t):
    """One-shot side lock in the same eight-by-six bank pitch as a DFF.

    A negative H-tree leaf at (1, -2, 2) takes two RT to the collector.
    Its true arm passes a wall inverter and four repeaters, arriving at
    six RT. Two more inversions and a side diode put the opening at five
    RT, coincident with the ordinary master/slave capture. The last passive
    OR is dominated by the closed clock between apertures.
    """
    x, z = site

    def point(i, j, h=-2):
        return x + i, t + h, z + j

    p.tag, p.role = "CLK.WRITE", "clock"
    p.diode(point(2, 2), EAST, "support_clock")
    p.solid(point(3, 2), "clock")
    p.diode(point(4, 2), EAST, "support_clock")
    p.solid(point(5, 2), "clock")
    p.wall_torch(point(3, 1), NORTH)
    p.diode(point(3, 0), NORTH, "support_clock")
    p.solid(point(3, -1), "clock")
    p.diode(point(4, -1), EAST, "support_clock")
    p.solid(point(5, -1), "clock")
    p.diode(point(5, 0), SOUTH, "support_clock")
    p.diode(point(5, 1), SOUTH, "support_clock")
    p.wall_torch(point(6, 2), EAST)
    p.solid(point(6, 2, -1), "clock")
    p.wall_torch(point(5, 2, -1), WEST)
    p.solid(point(5, 2, 0), "clock")
    p.diode(point(5, 1, 0), NORTH, "support_clock")
    p.role = "register"
    for y in range(p.stages[p.plan.end(p.write_sites[site])]["y"], t, 2):
        p.put((x + 4, y + 1, z + 4), TORCH)
        p.solid((x + 4, y + 2, z + 4), "register")
    p.wall_torch(point(5, 4, 0), EAST)
    p.diode(point(5, 3, 0), NORTH, "support_register")


class _WordSpec(near_bank.Plan):
    @property
    def inputs(self):
        pins = super().inputs
        # Keep the write input beside the root for every word width.
        pins["we"] = (self.sections.location - 4, self.row_y - 6, 0)
        return pins


class GatedWord(near_bank.Array):
    def __init__(self, width, *, process=None):
        base = near_bank.plan((0, 1), width)
        spec = _WordSpec((0,), width, 1, base.q_y, 0, forest.plan([9]), base.sections, base.bits)
        super().__init__(spec, process)
        del self.sram
        self.near_banks = True

    def _row(self, index, row):
        a = self.spec
        self.tag, self.role = "WRITE", "clock"
        # Two wall-restored inputs feed one negative collector, then
        # a vertical inverter opens the balanced tree exactly once.
        start = (a.sections.location - 2, a.row_y - 2, 9)
        end = (a.sections.location, a.row_y - 2, 9)
        for x, y, z in (start, end):
            self.put((x, y - 1, z), TORCH)
        self.solid(start, "join")
        self._line(start, end, "x")
        selected = self._rise(end, "clock")
        tree = a.bits[0]
        root = forest.rise(self, selected, near_bank._bit_lifts(tree) - near_bank._lifts(tree))
        near_bank._fan(self, 0, root, tree)

    def _bit(self, index, row, b):
        x, y, z = 32 + 4 * b, self.base, 9
        name = f"word[{b}]"
        self.tag, self.role = "BIT." + name, "register"
        data = self._rise(self._rise((x, y - 4, z - 1), "register"), "register")
        q = (x, y, z)
        self.diode(q, SOUTH, "support_register")
        self.solid((x, y, z + 1), "register")
        # Both Q inversions are local. The upper wire has no read decoder.
        self._rise((x, y, z + 1), "join")
        self.put((x, y + 3, z + 1), TORCH)
        self.role = "clock"
        if b % 2 == 0:
            forest.rise(self, (x + 2, y - 6, z), 3)
        lock = (x + (1 if b % 2 == 0 else -1), y, z)
        self.diode(lock, WEST if b % 2 == 0 else EAST, "support_clock")
        self.registers[name] = dict(storage="locked_repeater", q=q, slave=q, d=data, lock=lock)
        self.cells.append(dict(stage=3, id=b, pins=[], kind="DFFE", pos=q, bypass=False))
