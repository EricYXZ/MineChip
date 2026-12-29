"""Single-word, clock-gated register tile with an unconditionally visible read port.

One physical edge detector and a shared enable drive a balanced tree of
side locks. The data terminals are free D inputs. Unlike an SRAM macro the
tile has no address arm and no read selector along the Q path.
"""

from __future__ import annotations

from . import forest, near_bank
from .clocktree import EAST, SOUTH, WEST
from .layout import TORCH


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
