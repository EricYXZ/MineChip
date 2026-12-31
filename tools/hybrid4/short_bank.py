"""Offline short 1R1W master using two interleaved decks of real locked bits.

The two physical decks have four-block row pitch, staggered by two blocks.
Even Z holds decoder arms. Odd Z carries the clock wires, so a high-deck
side lock can rise between the low deck's X read arms and Z data tracks.
One four-RT aperture reaches a pair of rows at the same midpoint. Real
mismatch rails still decode all address bits for every stored Q.

This is a detached geometry experiment. The production placer does not
select this master. Port identities and the memory transition stay as in
the native one-copy master.
"""

from __future__ import annotations

from dataclasses import replace

from rededa.pnr import forest, near_bank
from rededa.pnr.clocktree import EAST, NORTH, SOUTH, WEST, straight
from rededa.pnr.layout import TORCH
from rededa.pnr.sram import port

RISE = 4
PITCH = 2
STAGGER = 2 * RISE
FIRST = 9


def _z(index):
    return FIRST + PITCH * index


def _postpone(node, extra):
    """Distribute a common extra delay without filtering a four-RT pulse."""
    if not extra:
        return node
    if not node.routes:
        raise ValueError("insufficient private delay before write lock")
    routes = []
    for child, delay in node.routes:
        length = abs(node.location - child.location)
        room = 3 * (length // 2) - delay
        if room < 0:
            raise ValueError("the starting clock tree already filters the write pulse")
        use = min(extra, room)
        routes.append((_postpone(child, extra - use), delay + use))
    return replace(node, routes=tuple(routes), cost=node.cost + extra)


class Plan(near_bank.Plan):
    """Keep native boundary semantics and account for the actual added gates."""

    @property
    def folded_bits(self):
        # Z offsets of a folded word overlap the neighbouring row at pitch
        # two. Keep every X subfork and its lifts strictly in its own row.
        return 0

    @property
    def spine_y(self):
        # The paired row gate changes its last inverter from standing to
        # wall-mounted. Its input is now one block higher.
        return super().spine_y + 1

    @property
    def last(self):
        return _z(len(self.rows) - 1)

    @property
    def merge(self):
        return self.last + 3

    @property
    def extent_z(self):
        return self.merge + 2

    def tap(self, bit):
        return self.read_taps[bit] if self.read_taps else None

    def landing(self, target):
        return min(target - (target - 2) % 4, _z((len(self.rows) - 1) // 2 * 2) + 1)

    def read_bounds(self, bit):
        """Wire-only upper bounds at one true output relative to read pin 0.

        An address on pin i has two additional RT per ordinal. Stored Q
        delay starts at the physical state and excludes the write window.
        Both figures are independently checked against extracted paths.
        """
        target = self.tap(bit)
        k = self.merge if target is None else self.landing(target)
        end = 1 if target is None else 2 + (target - k) // 2
        read = stored = 0
        for index in range(len(self.rows)):
            deck = index % 2
            turn = (0 if deck else RISE + (2 if target is not None else 0))
            transit = abs(_z(index) + 1 - k) // 2 + turn + end
            read = max(read, 16 + index + RISE * deck + 2 * bit + transit)
            stored = max(stored, 2 + transit)
        return read, stored

    @property
    def inputs(self):
        pins = super().inputs
        # The row centre is one block higher than an ordinary Z leaf.
        # Keep every outside socket on the old 4-block elevation lattice.
        for key in (("clk", "we") if self.early_strobe else ("clk",)):
            x, y, z = pins[key]
            pins[key] = (x, y - 1, z)
        return pins

    @property
    def outputs(self):
        return {
            port("dout", b, self.width): (
                32 + 4 * b,
                self.q_y + 4 + STAGGER + (4 if self.tap(b) is not None else 0),
                self.tap(b) if self.tap(b) is not None else self.extent_z,
            )
            for b in range(self.width)
        }

    @property
    def clock_delay_rt(self):
        # The odd approach to an even midpoint consumes an extra diode.
        # The last two diodes move in from the parallel Z spine. Four
        # compensating ticks match the upper deck's four additional lifts.
        return super().clock_delay_rt + 1 + 2 + RISE


def plan(rows, width=32, *, q_y=40, clock_pad_rt=0, read_taps=()):
    """Accept arbitrary distinct physical row order and no implicit zero row."""
    rows = tuple(rows)
    native = near_bank.plan(rows, width, 1, q_y, clock_pad_rt, south_read=True)
    if len(rows) < 8 or width < 8:
        raise ValueError("a paired bank requires at least four row pairs and four bit pairs")
    taps = tuple(read_taps)
    if taps and (len(taps) != width or any(
        t is not None and (type(t) is not int or t % 2 or not 10 <= t <= _z(len(rows) - 1) + 3)
        for t in taps
    )):
        raise ValueError("internal read tap does not land on a real row column")
    pairs = tuple(_z(i) + 1 for i in range(0, len(rows), 2))
    tree = near_bank._short_pulse(forest.plan(pairs))
    return Plan(
        rows=rows, width=width, groups=1, q_y=q_y, clock_pad_rt=clock_pad_rt,
        words=tree, sections=native.sections, bits=native.bits, south_read=True, read_taps=taps,
    )


class Array(near_bank.Array):
    def __init__(self, spec, process=None, *, packed=True, align=True, shared=False,
                 share_data=False):
        self.lower_bits = _postpone(spec.bits[0], RISE)
        self.packed_clock = packed
        self.aligned = align
        self.shared_read = shared
        self.shared_data = share_data
        if packed:
            self.upper_bits = forest.plan(spec.bits[0].leaves)
            if (
                self.upper_bits.cost != spec.bits[0].cost
                or self.upper_bits.location != spec.bits[0].location
            ):
                raise ValueError("no equal-time symmetric upper subtree")
        super().__init__(spec, process)
        self.sram.update(
            pitch=[4, 4], decks=2, stagger=[0, STAGGER, PITCH], effective_pitch=[4, PITCH]
        )
        self.stages.extend(
            dict(stage=i + 6, y=spec.q_y + STAGGER + h, axis=axis, nets=[])
            for i, (h, axis) in enumerate(((-4, "Z"), (0, "Q"), (2, "X"), (4, "Z")))
        )

    def _pulse(self):
        a = self.spec
        start = self._one_shot(a.clock_pad_rt)
        # The original 11-block approach used six diodes and two lifts.
        # Four diodes and four inversions take the same eight RT here.
        # The final three side-mounted turns account for the odd height
        # difference while preserving both external pin and pulse polarity.
        z = a.words.leaves[1] - 3
        bend = *start[:2], z
        self._line(start, bend, "clock")
        gate = self._rise(bend, "clock")
        if a.early_strobe:
            # Keep the native single gate ahead of the first Z split.
            self.tag = "IN.we"
            pin = self.inputs["we"]
            stem = *pin[:2], z
            self._line(pin, stem)
            inhibit = self._rise(self._pair(stem, EAST))
            straight(self, inhibit, gate, "x", "support_x")
        self.tag = "CLK.Z"
        start = gate
        for _ in range(3):
            start = near_bank._turn(self, start, SOUTH)
        endpoint = *start[:2], a.words.location
        self._line(start, endpoint, "clock")
        # The Z tree's final diodes must not occupy the two wall torches
        # on either side of a pair. Offset the whole tree by one bit pitch.
        x = a.sections.location
        bend = x + 4, endpoint[1], endpoint[2]
        self._line(endpoint, bend, "clock")
        self.tag = "CLK.Z"
        sites = near_bank._fan(self, 2, bend, a.words, max_delay=3)
        for z, contact in sites.items():
            self._line(contact, (x, a.row_y - 3, z), "clock")

    def _decode(self):
        a = self.spec
        self.role = "gate"
        for i in range(a.addr_bits):
            for read in (False, True):
                name = port("raddr" if read else "waddr", i, a.addr_bits)
                self.tag = "IN." + name
                pin = self.inputs[name]
                root = pin[0], pin[1], 3 - int(read)
                self._line(pin, root)
                if read:
                    root = self._rise(root)
                split = read and self.shared_read
                extra = 2 * (a.addr_bits - 1 - i) if self.aligned else 0
                if split and extra > 6:
                    # Share the launch and first two edits before the
                    # physical fork. A full 31-row address uses eight RT.
                    step = min(3, extra - 6)
                    launch = *pin[:2], 1
                    self.blocks[launch] = self.blocks[launch].replace("delay=1", f"delay={1 + step}")
                    extra -= step
                for polarity in (0, 1):
                    uses = [j for j, row in enumerate(a.rows)
                            if ((row >> i) & 1) == (polarity ^ int(read))]
                    if not uses:
                        continue
                    head = self._pair(root, EAST) if polarity else self._rise(root)
                    if split:
                        # Lift one copy per literal before the first read
                        # aperture. All upper rows use this shared Z line.
                        lo = [j for j in uses if not j % 2]
                        hi = [j for j in uses if j % 2]
                        self._line(head, (*head[:2], _z(lo[-1]) - 1 if lo else 6))
                        if hi:
                            upper = forest.rise(self, (*head[:2], 6), RISE)
                            self._line(upper, (*upper[:2], _z(hi[-1]) - 1))
                    else:
                        self._line(head, (*head[:2], _z(uses[-1]) - int(read)))
                    if self.aligned:
                        # Each less distant literal loses exactly two RT
                        # per bit index on the horizontal merge. The three
                        # real approach diodes provide nine RT of tuning.
                        remaining = extra
                        for step in ((1, 3) if split else (1, 3, 5)):
                            p = (*head[:2], head[2] + step)
                            original = self.blocks[p]
                            if not original.startswith("repeater[delay=1,"):
                                raise ValueError("address approach is not a free one-RT diode")
                            use = min(remaining, 3)
                            self.blocks[p] = original.replace("delay=1", f"delay={1 + use}")
                            remaining -= use
                        if remaining:
                            raise ValueError("address delay exceeds the physical approach")
        if not a.early_strobe:
            pin = self.inputs["we"]
            self.tag = "IN.we"
            stem = *pin[:2], 3
            self._line(pin, stem)
            head = self._pair(stem, EAST)
            self._line(head, (*head[:2], a.last))

    def _data(self):
        a = self.spec
        for b in range(a.width):
            name = port("din", b, a.width)
            self.tag, self.role = "IN." + name, "z"
            entry = self.inputs[name]
            x = entry[0]
            if self.shared_data:
                # The first trunk inverter and three input diodes feed both
                # decks. The upper four lifts retain their full true delay.
                fork = x, entry[1], _z(0) - 3
                self._line(entry, fork)
                start = self._rise(fork)
                high = forest.rise(self, start, RISE)
            else:
                start = entry
                high = forest.rise(self, entry, RISE)
            for deck, start in enumerate((start, high)):
                last_index = (len(a.rows) - 1 - deck) // 2 * 2 + deck
                if self.shared_data:
                    trunk = start
                else:
                    bend = *start[:2], _z(deck) - 3
                    self._line(start, bend)
                    trunk = self._rise(bend)
                self._line(trunk, (*trunk[:2], _z(last_index) - 1))
            out = port("dout", b, a.width)
            self.tag, self.role = "OUT." + out, "z"
            if a.tap(b) is not None:
                self._inside(x, a.tap(b), self.outputs[out])
                continue
            low = x, a.q_y + 4, _z(0) + 1
            upper = x, a.q_y + 4 + STAGGER, _z(1) + 1
            self.solid(low, "gate")
            self.solid(upper, "gate")
            base = *low[:2], a.merge
            self._line(low, base)
            shared = forest.rise(self, base, RISE)
            straight(self, upper, shared, "z", "support_z")
            # A true final repeater isolates this two-driver merge from the
            # external socket. Both internal data branches remain observable.
            self._line(shared, self.outputs[out])

    def _collect(self, point, deck):
        """Both directions approach a unique junction without a second pass."""
        x, y, z = point
        last = (len(self.spec.rows) - 1 - deck) // 2 * 2 + deck
        a, b = min(z, _z(deck) + 1), max(z, _z(last) + 1)
        for end in sorted({a, b} - {z}):
            start = x, y, end
            self.solid(start, "gate")
            straight(self, start, point, "z", "support_z")

    def _inside(self, x, target, pin):
        """Rise on the odd/odd slot between the upper D and read bitlines.

        Return on a vacant low-row track. The third turn's output is the
        actual support of the upper collector diode. There is no static
        substitution for either deck's electrical drive.
        """
        k = self.spec.landing(target)
        y = self.base
        low = x, y + 4, k
        self.solid(low, "gate")
        self._collect(low, 0)
        # Use only the projection already occupied by this low row's side
        # lock. Choosing interior taps after placement must not obstruct
        # another odd/odd through-shaft on an overlapping tier.
        bit = (x - 32) // 4
        side = 1 if bit % 2 == 0 else -1
        self.wall_torch((x + side, y + 4, k), (side, 0))
        self.solid((x + side, y + 5, k), "gate")
        self.wall_torch((x + side, y + 5, k - 1), NORTH)
        self.solid((x + side, y + 6, k - 1), "gate")
        forest.rise(self, (x + side, y + 6, k - 1), 2)
        self.wall_torch((x, y + 10, k - 1), (-side, 0))
        self.solid((x, y + 11, k - 1), "gate")
        self.wall_torch((x, y + 11, k), SOUTH)
        shared = x, y + 12, k
        self.solid(shared, "gate")
        self._collect(shared, 1)
        top = forest.rise(self, shared, 2)
        if top != pin:
            self._line(top, pin)

    def _row(self, index, row):
        a = self.spec
        z = _z(index)
        top = index % 2
        self.role = "join"
        for read in (False, True):
            self.tag = f"SEL.{'R' if read else 'W'}[{row}]"
            y = self.base + 2 + top * STAGGER if read else a.row_y - 2
            k = z - int(read)
            taps = [
                (18 if read else 16 + a.write_offset) - 4 * i + 2 * (((row >> i) & 1) ^ read)
                for i in range(a.addr_bits)
            ]
            if not read and not a.early_strobe:
                taps.append(28 + a.write_offset)
            for x in taps:
                if read and top and not self.shared_read:
                    forest.rise(self, (x, self.base, k), RISE)
                self.put((x, y - 1, k), TORCH)
            if not read:
                direction = SOUTH if top else NORTH
                self.wall_torch((a.sections.location, y - 1, k), direction)
            left = min(taps), y, k
            self.solid(left, "join")
            end = 32 + 4 * (a.width - 1) if read else a.sections.location
            self._line(left, (end, y, k), "x")
        self.tag, self.role = f"WRITE[{row}]", "clock"
        selected = self._rise((a.sections.location, a.row_y - 2, z), "clock")
        tree = a.bits[0] if top else self.lower_bits
        if self.packed_clock:
            tree = self.upper_bits if top else tree
            # Rise before splitting. The upper tree must jump across the
            # lower D rails at Y-2. Every intervening shaft is between
            # adjacent bit columns, never in a restored Z data rail.
            y = self.base
            levels = (y + 2, y, y - 4, y - 6) if top else (y - 4, y - 6, y - 8, y - 10)
            lead = forest.rise(self, selected, (levels[tree.height - 1] - selected[1]) // 2)
            planes = {i: levels[i - 1] for i in range(1, tree.height)}
            forest.fan(self, 0, lead, tree, set(tree.leaves), planes, max_delay=3)
        else:
            lead = forest.rise(self, selected,
                               near_bank._bit_lifts(tree) - near_bank._lifts(tree) + 1)
            near_bank._fan(self, 0, lead, tree, max_delay=3)

    def _bit(self, index, row, b):
        x, y, z = 32 + 4 * b, self.base + STAGGER * (index % 2), _z(index)
        name = f"mem[{row}][{b}]"
        self.tag, self.role = "BIT." + name, "register"
        data = self._rise((x, y - 2, z - 1), "register")
        q = x, y, z
        self.diode(q, SOUTH, "support_register")
        self.solid((x, y, z + 1), "register")
        self.role = "clock"
        if b % 2 == 0:
            origin = self.base + 2 if self.packed_clock and index % 2 else self.base - 4
            forest.rise(self, (x + 2, origin, z), (y - origin) // 2)
        lock = x + (1 if b % 2 == 0 else -1), y, z
        self.diode(lock, WEST if b % 2 == 0 else EAST, "support_clock")
        self.registers[name] = dict(storage="locked_repeater", q=q, slave=q, d=data, lock=lock)
        self.cells.append(dict(stage=3 + 4 * (index % 2), id=index * self.spec.width + b,
                               pins=[], kind="SRAM", pos=q, bypass=False))
        self.role = "join"
        self._rise((x, y, z + 1), "join")
        self.diode((x, y + 2, z), SOUTH, "support_x")
        self.put((x, y + 3, z + 1), TORCH)


def make(rows, width=32, *, q_y=40, clock_pad_rt=0, process=None, packed=True, read_taps=(),
         align=True, shared=False, share_data=False):
    spec = plan(rows, width, q_y=q_y, clock_pad_rt=clock_pad_rt, read_taps=read_taps)
    return Array(spec, process, packed=packed, align=align, shared=shared, share_data=share_data)
