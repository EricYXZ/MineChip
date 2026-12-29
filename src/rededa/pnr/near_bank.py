"""A folded, single-copy 1R1W array with balanced, gated write trees.

The four-block bit and row pitch follows the native static word cell. One
short positive-edge pulse fans out in Z. Each row admits it only at the
address match. Optional byte gates split the row tree before its final
forks. Every path to a physical side lock has the same integer delay.
Unselected rows keep the entire local clock tree at rest.

The generator emits no procedural storage. The detachable test boundary
can be extracted directly by the original static word-cell LVS as well as
the mixed compute/array extractor.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import forest
from .clocktree import EAST, NORTH, SOUTH, WEST, pad, straight
from .die import Geometry
from .layout import LAMP, TORCH
from .near_bank_proof import prove as prove, replay as replay
from .sram import port


def _power_of_two(n):
    return type(n) is int and n > 0 and n & (n - 1) == 0


def _lifts(tree):
    """Use an even number of inversions between a fork and its leaves."""
    return tree.height // 2 * 2


def _bit_lifts(tree):
    # Half as many leaves as cells. Preserve the data/clock contact
    # heights and add an inverter pair at the root when necessary.
    return (tree.height + 1) // 2 * 2


def _fan(p, axis, start, tree):
    # The first level absorbs any extra inversion. Every later level has
    # one inversion and each leaf ends on a conductor, ready for a via.
    end = start[1] + 2 * _lifts(tree)
    planes = {h: end - 2 * (h - 1) for h in range(1, tree.height)}
    return forest.fan(p, axis, start, tree, set(tree.leaves), planes)


@dataclass(frozen=True)
class Plan:
    rows: tuple[int, ...]
    width: int
    groups: int
    q_y: int
    clock_pad_rt: int
    words: forest.Fork
    sections: forest.Fork
    bits: tuple[forest.Fork, ...]

    @property
    def addr_bits(self):
        return max(self.rows).bit_length()

    @property
    def section_y(self):
        return self.q_y - 6 - 2 * _bit_lifts(self.bits[0])

    @property
    def row_y(self):
        return self.section_y - (4 + 2 * _lifts(self.sections) if self.groups > 1 else 0)

    @property
    def spine_y(self):
        return self.row_y - 4 - 2 * _lifts(self.words)

    @property
    def clock_delay_rt(self):
        # One-shot, approach, two risers, Z, row gate, optional group
        # gates, last X forks, three vertical inverters and one side lock.
        bits = self.bits[0]
        return (
            self.clock_pad_rt
            + 3
            + (self.words.location - 3) // 2
            + 1  # offset from the clock pin to the paired leaf-tree centre
            + 2
            + self.words.cost
            + _lifts(self.words)
            + 2
            + (self.sections.cost + _lifts(self.sections) + 2 if self.groups > 1 else 0)
            + bits.cost
            + _bit_lifts(bits)
            + 4
        )

    @property
    def inputs(self):
        p = {}
        if self.groups == 1:
            p["we"] = (26, self.row_y - 6, 0)
        else:
            for i, section in enumerate(self.bits):
                p[port("we", i, self.groups)] = (section.location + 4, self.section_y - 6, 0)
        for i in range(self.addr_bits):
            p[port("waddr", i, self.addr_bits)] = (16 - 4 * i, self.row_y - 6, 0)
        for b in range(self.width):
            p[port("din", b, self.width)] = (32 + 4 * b, self.q_y - 4, 0)
        for i in range(self.addr_bits):
            p[port("raddr", i, self.addr_bits)] = (18 - 4 * i, self.q_y - 4, 0)
        pad = 4 if self.clock_pad_rt >= 4 else 0
        p["clk"] = (self.sections.location + 2, self.spine_y - 6 - pad, 0)
        return p

    @property
    def outputs(self):
        return {
            port("dout", b, self.width): (32 + 4 * b, self.q_y + 4, 4) for b in range(self.width)
        }


def plan(rows, width=32, groups=1, q_y=40, clock_pad_rt=0):
    """Plan the real contact positions and clock delay without emitting blocks.

    Rows are *logical addresses* in their physical Z order. For example,
    range(1, 32) omits x0 completely. Its reads return zero and its writes
    reach no cell. Groups are contiguous, equally sized, independent strobes.
    """
    rows = tuple(rows)
    if (
        not 2 <= len(rows) <= 32
        or any(type(i) is not int or not 0 <= i < 32 for i in rows)
        or len(rows) != len(set(rows))
    ):
        raise ValueError("expected distinct 5-bit row addresses")
    if not _power_of_two(width) or not 2 <= width <= 32:
        raise ValueError("bit width must be a power of two from 2 through 32")
    if not _power_of_two(groups) or groups > width // 2:
        raise ValueError("expected power-of-two write groups of at least two bits")
    if type(q_y) is not int or type(clock_pad_rt) is not int or clock_pad_rt < 0:
        raise ValueError("invalid array level or clock compensation")
    size = width // groups
    bits = tuple(
        forest.plan(34 + 4 * (g * size + j) for j in range(0, size, 2)) for g in range(groups)
    )
    sections = forest.plan(b.location for b in bits)
    words = forest.plan(9 + 4 * i for i in range(len(rows)))
    if clock_pad_rt > 2 + 4 * (sections.location + 2):
        raise ValueError("clock compensation exceeds the available folded approach")
    return Plan(rows, width, groups, q_y, clock_pad_rt, words, sections, bits)


class _PulseGeometry(Geometry):
    def _rise(self, point, material="gate"):
        x, y, z = point
        self.put((x, y + 1, z), TORCH)
        end = x, y + 2, z
        self.solid(end, material)
        return end

    def _one_shot(self, extra):
        self.tag, self.role = "CLK.IN", "clock"
        x, y, z = self.inputs[self.clock]
        if extra >= 4:
            # Fold an adjustable lead under the one-shot. Its two vertical
            # inversions cancel and both directions stay on the north face.
            n = (extra - 2 + 7) // 8
            bend = x - 2 * n, y, z
            half = (extra - 2) // 2
            forest.segment(self, (x, y, z), bend, half)
            back = forest.rise(self, bend, 2)
            y += 4
            forest.segment(self, back, (x, y, z), extra - 2 - half)
            extra = 0
        # With the input stable, (~CLK | delayed CLK) is high. Only the
        # rising edge creates a low gap, bounded by the two physical arms.
        self.tag = "CLK.ONE_SHOT"
        self.wall_torch((x, y, 1), SOUTH)
        self.diode((x, y, 2), SOUTH, "support_clock", delay=1 + extra)
        self.diode((x + 1, y, 0), EAST, "support_clock", delay=1 + extra)
        self.solid((x + 2, y, 0), "clock")
        for p in (1, 2):
            self.diode((x + 2, y, p), SOUTH, "support_clock", delay=2)
        self.solid((x + 2, y, 3), "clock")
        self.diode((x + 1, y, 3), WEST, "support_clock")
        self.solid((x, y, 3), "clock")
        self.pulse = x, y + 1, 3
        return self._rise((x, y, 3), "clock")


class Array(_PulseGeometry):
    def __init__(self, spec, process):
        super().__init__(clock="clk", base=spec.q_y, pdk=process)
        self.spec = spec
        self.inputs, self.outputs = spec.inputs, spec.outputs
        self.clock_delay_rt = spec.clock_delay_rt
        self.write_width_rt = 4
        self.sram = dict(
            mode="1R1W",
            words=len(spec.rows),
            bits=spec.width,
            groups=spec.groups,
            rows=list(spec.rows),
            storage="locked_repeater",
            sense="asynchronous",
            write="balanced_positive_aperture",
            pitch=[4, 4],
        )
        for name, point in self.inputs.items():
            self.tag = "IN." + name
            self.role = kind = "clock" if name == self.clock else "input"
            self.solid(point, kind)
        self._pulse()
        self._decode()
        self._data()
        for index, row in enumerate(spec.rows):
            self._row(index, row)
            for b in range(spec.width):
                self._bit(index, row, b)
        self.plan.c.inputs = dict.fromkeys(n for n in self.inputs if n != self.clock)
        self.plan.c.outputs = dict.fromkeys(self.outputs)
        self.plan.c.state = dict.fromkeys(self.registers)
        self.stages = [
            dict(stage=i, y=y, axis=axis, nets=[])
            for i, (y, axis) in enumerate(
                (
                    (spec.spine_y, "Z"),
                    (spec.row_y, "X"),
                    (self.base - 4, "Z"),
                    (self.base, "Q"),
                    (self.base + 2, "X"),
                    (self.base + 4, "Z"),
                )
            )
        ]
        self.refresh()

    def _line(self, start, end, material="z"):
        self.solid(end, material)
        straight(self, start, end, material, "support_" + material)

    def _pair(self, point, direction):
        x, y, z = point
        for _ in range(2):
            x, z = x + direction[0], z + direction[1]
            self.wall_torch((x, y, z), direction)
            y += 1
            self.solid((x, y, z), "gate")
        return x, y, z

    def _pulse(self):
        a = self.spec
        start = self._one_shot(a.clock_pad_rt)
        end = *start[:2], a.words.location
        self._line(start, end, "clock")
        bend = a.sections.location, end[1], end[2]
        self._line(end, bend, "clock")
        self.tag = "CLK.Z"
        _fan(self, 2, forest.rise(self, bend, 2), a.words)

    def _decode(self):
        a = self.spec
        self.role = "gate"
        for i in range(a.addr_bits):
            for bus, row_z in (("waddr", 9), ("raddr", 8)):
                name = port(bus, i, a.addr_bits)
                self.tag = "IN." + name
                pin = self.inputs[name]
                root = pin[0], pin[1], row_z - 6
                self._line(pin, root)
                # The read contacts sit one inversion lower. Exchange
                # their literal rails to preserve active-high pin polarity.
                inv = bus == "raddr"
                if inv:
                    root = self._rise(root)
                for sign, start in enumerate((self._rise(root), self._pair(root, EAST))):
                    taps = [r for r, row in enumerate(a.rows) if ((row >> i) & 1) == sign ^ inv]
                    if taps:
                        self._line(start, (*start[:2], row_z + 4 * taps[-1]))
        last = a.words.leaves[-1]
        for g in range(a.groups):
            name = port("we", g, a.groups)
            self.tag = "IN." + name
            pin = self.inputs[name]
            stem = pin[0], pin[1], 3
            self._line(pin, stem)
            if a.groups == 1:
                start = self._pair(stem, EAST)
            else:
                start = self._rise(self._pair(stem, WEST))
            self._line(start, (*start[:2], last))

    def _data(self):
        a = self.spec
        for b in range(a.width):
            name = port("din", b, a.width)
            self.tag, self.role = "IN." + name, "z"
            start = self.inputs[name]
            self._line(start, (*start[:2], a.words.leaves[-1] - 1))
            name = port("dout", b, a.width)
            self.tag, self.role = "OUT." + name, "z"
            end = self.outputs[name]
            start = *end[:2], a.words.leaves[-1] + 1
            self.solid(start, "gate")
            self._line(start, end)

    def _row(self, index, row):
        a = self.spec
        z = 9 + 4 * index
        self.role = "join"
        for read in (False, True):
            self.tag = f"SEL.{'R' if read else 'W'}[{row}]"
            y = self.base + 2 if read else a.row_y - 2
            k = z - int(read)
            taps = [
                (18 if read else 16) - 4 * i + 2 * (((row >> i) & 1) ^ read)
                for i in range(a.addr_bits)
            ]
            if not read:
                if a.groups == 1:
                    taps.append(28)
                taps.append(a.sections.location)
            for x in taps:
                self.put((x, y - 1, k), TORCH)
            start = min(taps), y, k
            self.solid(start, "join")
            end = 32 + 4 * (a.width - 1) if read else a.sections.location
            self._line(start, (end, y, k), "x")

        self.tag, self.role = f"WRITE[{row}]", "clock"
        selected = self._rise((a.sections.location, a.row_y - 2, z), "clock")
        if a.groups > 1:
            leaves = _fan(self, 0, selected, a.sections)
        for g, tree in enumerate(a.bits):
            self.tag = f"WRITE[{row}][{g}]"
            if a.groups > 1:
                mask = self._rise(leaves[tree.location], "clock")
                self.diode((tree.location + 1, mask[1], z), WEST, "support_clock")
                selected = self._rise(mask, "clock")
            selected = forest.rise(self, selected, _bit_lifts(tree) - _lifts(tree))
            _fan(self, 0, selected, tree)

    def _bit(self, index, row, b):
        a = self.spec
        x, y, z = 32 + 4 * b, self.base, 9 + 4 * index
        name = f"mem[{row}][{b}]"
        self.tag, self.role = "BIT." + name, "register"
        data = self._rise(self._rise((x, y - 4, z - 1), "register"), "register")
        q = x, y, z
        self.diode(q, SOUTH, "support_register")
        self.solid((x, y, z + 1), "register")
        self.role = "clock"
        # Neighbouring bits share a central strong clock contact. The two
        # independent side drivers face away from each other and each still
        # locks exactly one Q. A disabled pair has no moving hardware.
        if b % 2 == 0:
            forest.rise(self, (x + 2, y - 6, z), 3)
        lock = x + (1 if b % 2 == 0 else -1), y, z
        self.diode(lock, WEST if b % 2 == 0 else EAST, "support_clock")
        self.registers[name] = dict(storage="locked_repeater", q=q, slave=q, d=data, lock=lock)
        self.cells.append(
            dict(stage=3, id=index * a.width + b, pins=[], kind="SRAM", pos=q, bypass=False)
        )
        self.role = "join"
        self._rise((x, y, z + 1), "join")
        self.diode((x, y + 2, z), SOUTH, "support_x")
        self.put((x, y + 3, z + 1), TORCH)


def make(rows, width=32, groups=1, q_y=40, clock_pad_rt=0, *, process=None):
    """Emit a bare array. The north input and top read sockets are conductors."""
    return Array(plan(rows, width, groups, q_y, clock_pad_rt), process)


def make_toggle(q_y=40, clock_pad_rt=0, *, process=None):
    """Emit a copper TFFE. A positive-edge pulse is suppressed when toggle=0."""
    if type(q_y) is not int or type(clock_pad_rt) is not int or clock_pad_rt < 0:
        raise ValueError("invalid toggle height or clock compensation")
    p = _PulseGeometry(clock="clk", base=q_y, pdk=process)
    x = 2 * ((clock_pad_rt - 2 + 7) // 8) if clock_pad_rt >= 4 else 0
    y = q_y
    p.inputs = dict(toggle=(x + 4, y - 2, 0), clk=(x, y - (6 if x else 2), 0))
    p.clock_delay_rt = 6 + clock_pad_rt
    p.write_width_rt = 4
    p.tag, p.role = "CLK", "clock"
    p.solid(p.inputs["clk"], "clock")
    p._one_shot(clock_pad_rt)
    p.diode((x, y, 4), SOUTH, "support_clock")
    p.solid((x, y, 5), "clock")
    p.diode((x, y, 6), SOUTH, "support_clock")
    p.tag, p.role = "IN.toggle", "gate"
    p.solid(p.inputs["toggle"], "input")
    end = x + 4, y - 2, 7
    p.solid(end, "gate")
    straight(p, p.inputs["toggle"], end, "z", "support_z")
    p._rise(end)
    p.diode((x + 3, y, 7), WEST)
    p.solid((x + 2, y, 7), "gate")
    p.diode((x + 1, y, 7), WEST)
    p.tag, p.role = "TOGGLE", "register"
    gate, q, read = ((x, y, z) for z in (7, 8, 9))
    p.solid((x, y - 1, 7), "support_register")
    p.put(gate, "comparator[facing=north,mode=subtract]")
    p.put(q, "waxed_copper_bulb")
    p.diode(read, SOUTH, "support_register", comparator=True)
    p.solid((x, y, 10), "register")
    p.outputs["dout"] = p.up((x, y, 10), 4, "register")
    p.registers["q"] = dict(storage="copper_bulb", q=q, gate=gate, read=read)
    # The Q tap reads the bulb itself. Probe the restored read level as a
    # separate internal device for the ordinary settled-probe audit.
    p.cells.append(
        dict(stage=1, id=0, kind="TFFE_BULB", pins=["toggle"], pos=(x, y + 3, 10), bypass=False)
    )
    p.stages = [dict(stage=i, axis="Z", y=h, nets=[]) for i, h in enumerate((y - 2, y, y + 4))]
    p.plan.c.inputs = dict(toggle=None)
    p.plan.c.outputs = dict(dout=None)
    p.plan.c.state = dict(q=None)
    p.refresh()
    return p


def fixture(master):
    """Attach real levers and lamps to the bare master without touching its cells."""
    p = Geometry(clock=master.clock, base=master.base, pdk=master.pdk)
    for attr in ("blocks", "tags", "classes", "registers", "cells", "stages"):
        setattr(p, attr, getattr(master, attr).copy())
    if hasattr(master, "sram"):
        p.sram = master.sram.copy()
    else:
        p.near_banks = True
    p.plan = master.plan
    for name, socket in master.inputs.items():
        p.tag = "IN." + name
        p.role = "clock" if name == master.clock else "pad_in"
        pin = *socket[:2], -1
        p.put(pin, "lever[face=wall,facing=north]")
        p.inputs[name] = pin
        pad(p, name, "clock" if name == master.clock else "input", pin, socket, "north")
    for name, socket in master.outputs.items():
        p.tag, p.role = "OUT." + name, "pad_out"
        lamp = *socket[:2], socket[2] - 2
        p.diode((*socket[:2], socket[2] - 1), NORTH, "support_io")
        p.put(lamp, LAMP)
        p.outputs[name] = lamp
        pad(p, name, "output", lamp, lamp, "north")
    p.refresh()
    return p
