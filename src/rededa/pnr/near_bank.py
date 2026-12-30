"""A folded, single-copy 1R1W array with balanced, gated write trees.

The four-block bit and row pitch follows the native static word cell. A
common write enable can suppress the entire Z pulse tree before its first
fork. Each row admits a short positive-edge pulse only at the
address match. Optional byte gates split the row tree before its final
forks. Every path to a physical side lock has the same integer delay.
Unselected rows keep the entire local clock tree at rest.

The generator emits no procedural storage. The detachable test boundary
can be extracted directly by the original static word-cell LVS as well as
the mixed compute/array extractor.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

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


def _fan(p, axis, start, tree, *, max_delay=4):
    # The first level absorbs any extra inversion. Every later level has
    # one inversion and each leaf ends on a conductor, ready for a via.
    end = start[1] + 2 * _lifts(tree)
    planes = {h: end - 2 * (h - 1) for h in range(1, tree.height)}
    return forest.fan(p, axis, start, tree, set(tree.leaves), planes, max_delay=max_delay)


@lru_cache(maxsize=128)
def _pulse_trees(tree):
    """Shortest physical forks for every realizable root and arrival.

    Preserve the binary partitions and vertical levels of a word. A four-RT
    opening must cross repeaters set to at most three RT. Off-centre forks
    can then shorten the wire on the level directly above each split.
    """
    if not tree.routes:
        return ((0, tree),)
    (left, _), (right, _) = tree.routes
    choices = {}
    for wa, a in _pulse_trees(left):
        for wb, b in _pulse_trees(right):
            wire = wa + wb + b.location - a.location
            for root in range(a.location + 2, b.location, 2):
                l, r = (root - a.location) // 2, (b.location - root) // 2
                cost = max(a.cost + l, b.cost + r)
                if cost > min(a.cost + 3 * l, b.cost + 3 * r):
                    continue
                key = root, cost
                if key in choices and choices[key][0] <= wire:
                    continue
                routes = ((a, cost - a.cost), (b, cost - b.cost))
                choices[key] = wire, forest.Fork(root, tree.leaves, tree.height, cost, routes)
    return tuple(choices.values())


def _short_pulse(tree):
    """Keep the existing strobe and the exact opening time on every Q."""
    return next(t for _, t in _pulse_trees(tree)
                if (t.location, t.cost) == (tree.location, tree.cost))


def _turn(p, point, direction):
    x, y, z = point
    x, z = x + direction[0], z + direction[1]
    p.wall_torch((x, y, z), direction)
    p.solid((x, y + 1, z), "clock")
    return x, y + 1, z


def _two_forks(p, start, tree, *, sections):
    """Run the two X splits on neighbouring rows of the same cell.

    Keep one clear Z channel for each level. The first turn moves west.
    Bring both children one block inward to keep their return torches
    beyond the last diode of the first fork. All leaf sockets stay fixed.
    """
    outward, back = (NORTH, SOUTH) if sections else (SOUTH, NORTH)
    lead = _turn(p, _turn(p, start, WEST), outward)
    points = {}
    for node, delay in tree.routes:
        sign = 1 if node.location < tree.location else -1
        child = node.location + sign, lead[1], lead[2]
        forest.segment(p, lead, child, delay, max_delay=3)
        fan = child if sections else forest.rise(p, child)
        end = _turn(p, _turn(p, fan, (-sign, 0)), back)
        for leaf, cost in node.routes:
            pos = leaf.location, end[1], end[2]
            forest.segment(p, end, pos, cost, max_delay=3)
            points[leaf.location] = pos
    return points


def _four_forks(p, start, tree):
    """Fold the first two splits below the word and the last two above them.

    Only the four quarter-word drivers cross between the two pairs. Their
    five vertical inversions plus four side inverters give the same phase
    at the existing paired locks. Every path has four extra RT.
    """
    def connect(point, node):
        if node.height == 2:
            point = forest.rise(p, point, 5)
        direction = NORTH if node.height in (4, 1) else SOUTH
        root = _turn(p, point, direction)
        for child, cost in node.routes:
            pos = child.location, root[1], root[2]
            forest.segment(p, root, pos, cost, max_delay=3)
            if child.routes:
                connect(pos, child)

    connect(start, tree)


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
    south_read: bool = False
    south_data: bool = False
    read_taps: tuple[int | None, ...] = ()

    @property
    def addr_bits(self):
        return max(self.rows).bit_length()

    @property
    def early_strobe(self):
        """Fit an isolated mask before the Z fork on a common write port.

        Keep the second row for the shared mask and a complete buffered
        segment to the fork. A folded clock-compensation lead already uses
        the approach needed by this socket.
        """
        return (self.south_read and self.groups == 1 and self.clock_pad_rt < 4
                and len(self.rows) > 1 and self.words.location >= self.words.leaves[1] + 2)

    @property
    def write_offset(self):
        """Place write literals next to the gated row root on a folded tile."""
        if not self.south_read:
            return 0
        # A common strobe ends at x=28. A grouped strobe instead gates
        # the leaf section, leaving the high literal rail at x=18.
        last = 28 if self.groups == 1 and not self.early_strobe else 18
        return max(0, (self.sections.location - last - 2) // 4 * 4)

    @property
    def folded_bits(self):
        """Number of fork levels supported by a complete row-folding cell."""
        height = self.bits[0].height
        return height if self.south_read and height in (2, 4) else 0

    @property
    def folded_sections(self):
        return self.south_read and self.sections.height == 2

    @property
    def channel_drop(self):
        return 4 if self.folded_bits == 4 else 0

    @property
    def section_y(self):
        return self.q_y - 6 - 2 * _bit_lifts(self.bits[0]) - self.channel_drop

    @property
    def row_y(self):
        return self.section_y - (4 + 2 * _lifts(self.sections) if self.groups > 1 else 0)

    @property
    def spine_y(self):
        return self.row_y - 4 - 2 * _lifts(self.words)

    @property
    def clock_delay_rt(self):
        # One-shot, approach, two risers, Z, row gate, optional group
        # gates, last X forks, one shared and two local inverters, side lock.
        bits = self.bits[0]
        return (
            self.clock_pad_rt
            + self.folded_bits
            + 2 * int(self.folded_sections)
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
        if self.early_strobe:
            p["we"] = (self.sections.location - 4, self.spine_y - 6, 0)
        elif self.groups == 1:
            p["we"] = (26 + self.write_offset, self.row_y - 6, 0)
        else:
            for i, section in enumerate(self.bits):
                p[port("we", i, self.groups)] = (section.location + 4, self.section_y - 6, 0)
        for i in range(self.addr_bits):
            p[port("waddr", i, self.addr_bits)] = (16 + self.write_offset - 4 * i, self.row_y - 6, 0)
        data_z = self.words.leaves[-1] + 3 if self.south_data else 0
        for b in range(self.width):
            p[port("din", b, self.width)] = (32 + 4 * b, self.q_y - 4, data_z)
        for i in range(self.addr_bits):
            p[port("raddr", i, self.addr_bits)] = (18 - 4 * i, self.q_y - 4, 0)
        pad = 4 if self.clock_pad_rt >= 4 else 0
        p["clk"] = (self.sections.location + 2, self.spine_y - 6 - pad, 0)
        return p

    @property
    def outputs(self):
        z = self.words.leaves[-1] + 3 if self.south_read else 4
        outputs = {}
        for b in range(self.width):
            tap = self.read_taps[b] if self.read_taps else None
            y, end = (self.q_y + 8, tap) if tap is not None else (self.q_y + 4, z)
            outputs[port("dout", b, self.width)] = 32 + 4 * b, y, end
        return outputs


def plan(rows, width=32, groups=1, q_y=40, clock_pad_rt=0, *, south_read=False,
         south_data=False, read_taps=()):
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
    if south_read:
        bits = tuple(_short_pulse(t) for t in bits)
    sections = forest.plan(b.location for b in bits)
    words = forest.plan(9 + 4 * i for i in range(len(rows)))
    if clock_pad_rt > 2 + 4 * (sections.location + 2):
        raise ValueError("clock compensation exceeds the available folded approach")
    if type(south_read) is not bool or type(south_data) is not bool:
        raise ValueError("expected directed memory-port selections")
    read_taps = tuple(read_taps)
    if read_taps and (len(read_taps) != width or any(
        t is not None and (type(t) is not int or t % 2 or not 10 <= t <= words.leaves[-1] + 1)
        for t in read_taps
    )):
        raise ValueError("read tap outside the bitline")
    return Plan(rows, width, groups, q_y, clock_pad_rt, words, sections, bits, south_read,
                south_data, read_taps)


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
        if a.early_strobe:
            # Move the two existing spine inversions ahead of the long
            # approach. The first inversion is high except during the
            # verified aperture. A high /WE therefore forces the second
            # one low for the entire cycle, including all idle transitions.
            z = a.words.leaves[1]
            bend = *start[:2], z
            self._line(start, bend, "clock")
            gate = self._rise(bend, "clock")
            self.tag = "IN.we"
            pin = self.inputs["we"]
            stem = *pin[:2], z
            self._line(pin, stem)
            inhibit = self._rise(self._pair(stem, EAST))
            straight(self, inhibit, gate, "x", "support_x")
            self.tag = "CLK.Z"
            start = self._rise(gate, "clock")
        end = *start[:2], a.words.location
        self._line(start, end, "clock")
        bend = a.sections.location, end[1], end[2]
        self._line(end, bend, "clock")
        self.tag = "CLK.Z"
        _fan(self, 2, bend if a.early_strobe else forest.rise(self, bend, 2), a.words)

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
        if a.early_strobe:
            return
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
            # Factor the first inverter out of every word. One shared
            # complementary data line, then one local torch at each D,
            # preserves polarity, setup and hold with fewer active devices.
            start = self.inputs[name]
            if len(a.rows) > 1:
                # Single-word strips have no common fanout. For an array
                # rise in the last clear pitch before the first D tap.
                head = a.words.leaves[-1] + 1 if a.south_data else a.words.leaves[0] - 3
                bend = *start[:2], head
                self._line(start, bend)
                start = self._rise(bend)
            self._line(start, (*start[:2], a.words.leaves[0 if a.south_data else -1] - 1))
            name = port("dout", b, a.width)
            self.tag, self.role = "OUT." + name, "z"
            end = self.outputs[name]
            if a.read_taps and a.read_taps[b] is not None:
                # Collect both halves at the actual vertical exit. Two
                # inverters isolate the wired OR and restore its polarity
                # before the bare boundary. No full-length return track.
                point = end[0], self.base + 4, end[2]
                self.solid(point, "gate")
                for word in (a.words.leaves[0], a.words.leaves[-1]):
                    start = *point[:2], word + 1
                    if start != point:
                        self.solid(start, "gate")
                        straight(self, start, point, "z", "support_z")
                self._rise(self._rise(point))
                continue
            # A southbound OR collector converts the row-dependent round
            # trip into a single pass: a longer address leg has exactly
            # the same number of fewer output diodes. Keep one buffer
            # after the last row so the exposed socket has one driver.
            start = *end[:2], a.words.leaves[0 if a.south_read else -1] + 1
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
                (18 if read else 16 + a.write_offset) - 4 * i + 2 * (((row >> i) & 1) ^ read)
                for i in range(a.addr_bits)
            ]
            if not read:
                if a.groups == 1 and not a.early_strobe:
                    taps.append(28 + a.write_offset)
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
            leaves = (_two_forks(self, selected, a.sections, sections=True)
                      if a.folded_sections else _fan(self, 0, selected, a.sections))
        for g, tree in enumerate(a.bits):
            self.tag = f"WRITE[{row}][{g}]"
            if a.groups > 1:
                mask = self._rise(leaves[tree.location], "clock")
                self.diode((tree.location + 1, mask[1], z), WEST, "support_clock")
                selected = self._rise(mask, "clock")
            if a.folded_bits == 2:
                _two_forks(self, selected, tree, sections=False)
                continue
            if a.folded_bits == 4:
                _four_forks(self, selected, tree)
                continue
            # Put the first inverter before the fork instead of repeating
            # it at every bit pair. The remaining two sit below their lock.
            selected = forest.rise(self, selected, _bit_lifts(tree) - _lifts(tree) + 1)
            _fan(self, 0, selected, tree, max_delay=3 if a.south_read else 4)

    def _bit(self, index, row, b):
        a = self.spec
        x, y, z = 32 + 4 * b, self.base, 9 + 4 * index
        name = f"mem[{row}][{b}]"
        self.tag, self.role = "BIT." + name, "register"
        data = self._rise((x, y - 2, z - 1), "register")
        q = x, y, z
        self.diode(q, SOUTH, "support_register")
        self.solid((x, y, z + 1), "register")
        self.role = "clock"
        # Neighbouring bits share a central strong clock contact. The two
        # independent side drivers face away from each other and each still
        # locks exactly one Q. A disabled pair has no moving hardware.
        if b % 2 == 0:
            forest.rise(self, (x + 2, y - 4, z), 2)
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


def make(rows, width=32, groups=1, q_y=40, clock_pad_rt=0, *, process=None, south_read=False,
         south_data=False, read_taps=()):
    """Emit a bare array. The north input and top read sockets are conductors."""
    return Array(plan(rows, width, groups, q_y, clock_pad_rt, south_read=south_read,
                      south_data=south_data, read_taps=read_taps), process)


def reflect(master, axis):
    """Move the address decoder to the opposite edge of a newly built tile.

    The local body, every diode, every probe and every Q landing are
    reflected together. The boundary prover receives the actual new body.
    """
    from .macrogen import rotate

    def point(p):
        return axis - p[0], p[1], p[2]

    material = {raw: rotate(raw, mirror=True) for raw in set(master.blocks.values())}
    master.blocks = {point(q): material[raw] for q, raw in master.blocks.items()}
    master.tags = {point(q): tag for q, tag in master.tags.items()}
    master.classes = {point(q): role for q, role in master.classes.items()}
    master.inputs = {name: point(q) for name, q in master.inputs.items()}
    master.outputs = {name: point(q) for name, q in master.outputs.items()}
    master.pulse = point(master.pulse)
    master.registers = {
        name: {k: point(v) if isinstance(v, tuple) else v for k, v in reg.items()}
        for name, reg in master.registers.items()
    }
    master.cells = [dict(cell, pos=point(cell["pos"])) for cell in master.cells]
    master.refresh()
    return master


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
        face = "south" if socket[2] else "north"
        pin = *socket[:2], socket[2] + (1 if socket[2] else -1)
        p.put(pin, f"lever[face=wall,facing={face}]")
        p.inputs[name] = pin
        pad(p, name, "clock" if name == master.clock else "input", pin, socket, face)
    for name, socket in master.outputs.items():
        p.tag, p.role = "OUT." + name, "pad_out"
        south = getattr(getattr(master, "spec", None), "south_read", False)
        direction = SOUTH if south else NORTH
        lamp = *socket[:2], socket[2] + 2 * direction[1]
        p.diode((*socket[:2], socket[2] + direction[1]), direction, "support_io")
        p.put(lamp, LAMP)
        p.outputs[name] = lamp
        pad(p, name, "output", lamp, lamp, "south" if south else "north")
    p.refresh()
    return p
