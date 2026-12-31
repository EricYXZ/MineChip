"""Recover the two registered sides of a mixed-strength bridge from bare blocks.

The first bank has no external lamps. Its identity is reconstructed from the
registered dependencies of the public writeback and Boolean outputs before
checking any declared internal observation. No logic or routing graph is
accepted from the emitter.
"""

from __future__ import annotations

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from rededa.pnr import signal_strength as ss
from rededa.verify.hex import _number
from tools.weave3_micro.meter import require

from . import lab_io as io, wallclock
from .extract import _capture, _sole, _word
from .mem_extract import Extracted as Memory


def _calibration(e, p):
    """Keep even a faulty threshold observable before the restoring diode."""
    side = e.eq[p][1][1]
    weight = side
    while e.eq[weight][0] in ("compare", "max") and len(e.eq[weight][1]) == 1:
        (weight,) = e.eq[weight][1]
    require(
        e.eq[weight][0] == "subtract" and len(e.eq[weight][1]) == 2,
        "missing ADC correction selector",
    )
    bit = e.eq[weight][1][1]
    require(e.eq[bit][0] == "repeater" and len(e.eq[bit][1]) == 1, "missing ADC threshold restorer")
    (gap,) = e.eq[bit][1]
    require(
        e.eq[gap][0] in ("subtract", "compare") and len(e.eq[gap][1]) == 2,
        "missing ADC threshold contact",
    )
    return gap, side


def _lock(view, p):
    """Discover lateral repeaters on any level, including internal boundaries."""
    kind, face, delay = view.at(p)
    if kind != "repeater":
        return None
    dx, _, dz = face
    hold = []
    for direction in ((dz, 0, dx), (-dz, 0, -dx)):
        q = ss._add(p, direction)
        other, orientation, _ = view.at(q)
        if other in ss._DIODES and orientation == direction:
            require(other == "repeater", f"analog lock at {p}")
            hold.append(q)
    if not hold:
        return None
    require(len(hold) == 1 and delay == 1, f"ambiguous or slow conditional storage at {p}")
    view.support(p, ss._DOWN)
    rear = ss._add(p, face)
    op, facing, _ = view.at(rear)
    require(
        op == "solid"
        or (op in ss._DIODES and facing == face)
        or (op == "torch" and facing != ss._neg(face)),
        f"unisolated register data at {p}",
    )
    return "lock", (rear, hold[0]), -1, delay


class Extracted:
    def __init__(self, board):
        self.inputs, self.outputs = list(board.inputs), list(board.outputs)
        self.width = board.width
        self.lanes = self.width // 4
        self.probes = dict(board.probes)
        require(
            4 <= self.width <= 64
            and not self.width % 4
            and len(set(self.inputs)) == len(self.inputs) == 2 * self.width + 3
            and len(set(self.outputs)) == len(self.outputs) == 2 * self.width + 1,
            "wrong or duplicated bridge terminals",
        )
        self.select, self.sample, self.commit = self.inputs[-3:]
        self.blocks = dict(board.blocks)
        self._contacts()
        self._partition()
        self._observe()
        self._channels(board)
        require(
            len(set(board.late)) == len(board.late)
            and set(self.locks) <= set(board.late) <= board.blocks.keys(),
            "bridge storage must be armed after command stabilization",
        )
        self.digest = io.sha(
            [
                sorted(board.blocks.items()),
                self.inputs,
                self.outputs,
                sorted((repr(k), p) for k, p in self.probes.items()),
                sorted(self.eq.items()),
                self.front,
                self.back,
            ]
        )

    def _contacts(self):
        links = {}
        self.walls = {}
        if any(raw.partition("[")[0] == wallclock.WALL for raw in self.blocks.values()):
            self.blocks, links, self.walls = wallclock.recover_many(self.blocks, self.inputs[-3:])
            require(
                set(links.values()) == self.walls.keys() and self.walls,
                "unbound bridge command shaft",
            )
        lamps = {p for p, s in self.blocks.items() if s == "redstone_lamp"}
        require(lamps == set(self.outputs), "extra or missing bridge lamp")
        require(
            not any(
                "powered=true" in s or "locked=true" in s or "lit=false" in s
                for s in self.blocks.values()
            ),
            "invalid power-on fixture",
        )
        view = ss._Layout(
            [(*p, "cyan_concrete" if p in lamps else raw) for p, raw in self.blocks.items()]
        )
        require(view.controls == set(self.inputs), "bridge levers differ from physical interface")
        registered = {p: eq for p in self.blocks if (eq := _lock(view, p)) is not None}
        outputs = dict(_capture(view, p) for p in self.outputs)
        require(
            len(outputs) == len(lamps)
            and all(registered.get(q) == eq for q, eq in outputs.items()),
            "missing or aliased public register",
        )
        self.back = tuple(outputs)
        self.eq, self.fanout = {}, defaultdict(set)
        pending = list(reversed(self.outputs))
        while pending:
            p = pending.pop()
            if p in self.eq:
                continue
            if p in registered:
                eq = registered[p]
            elif p in lamps:
                eq = "lamp", tuple(view.drivers(p)), -1, 0
            elif p in links:
                require(view.at(p)[0] == "compare", "missing wall receiver")
                view.support(p, ss._DOWN)
                eq = "repeater", (links[p],), -1, 3
            else:
                eq = view.equation(p)
            kind, parents, arg, _ = self.eq[p] = eq
            if kind == "max":
                require(1 <= len(parents) <= 4, f"undriven or ambiguous conductor at {p}")
            if kind in ("subtract", "compare"):
                require(arg < 0, f"unexpected comparator override at {p}")
            for q in parents:
                self.fanout[q].add(p)
            pending.extend(parents)
        supports = {ss._add(p, view.at(p)[1]): p for p in self.walls}
        require(len(supports) == len(self.walls), "shared wall support")
        direct_inputs = 0
        for pin in self.inputs[:-3]:
            base = ss._add(pin, ss._DOWN)
            if view.at(pin)[1] == ss._DOWN and base not in self.eq:
                direct = _sole(self.fanout[pin], "unbound or shared input switch")
                require(
                    self.eq[direct][:2] == ("repeater", (pin,)) and base not in supports,
                    "unisolated direct DAC lever",
                )
                supports[base] = pin
                direct_inputs += 1
        require(direct_inputs in (0, 2 * self.width), "partly direct bridge operand interface")
        self.compact_inputs = bool(direct_inputs)
        for p in view.cells.keys() - self.eq.keys():
            if p in supports:
                require(
                    view.at(p)[0] == "solid" and set(view.drivers(p)) == {supports[p]},
                    "shorted bridge command or DAC lever attachment",
                )
                continue
            above = ss._add(p, ss._UP)
            require(
                view.at(p)[0] in ("solid", "glass")
                and above in self.eq
                and view.at(above)[0] in ss._DIODES,
                f"unconnected bridge component {p}",
            )
        require(
            set(self.inputs) | set(links) | set(registered) | set(self.probes.values())
            <= self.eq.keys(),
            "unconnected lock, input, transport, or observation",
        )
        require(
            len(registered) == 4 * self.width + 1, "wrong number of independently detected locks"
        )
        self.deps = {p: eq[1] for p, eq in self.eq.items()}
        try:
            self.order = tuple(TopologicalSorter(self.deps).static_order())
        except CycleError as exc:
            raise ValueError("feedback across a bridge boundary") from exc
        self.comparators = sorted(
            p for p, (kind, *_) in self.eq.items() if kind in ("subtract", "compare") or p in links
        )
        self.arr, self.support, self.boundary = {}, {}, {}
        for p in self.order:
            kind, parents, _, delay = self.eq[p]
            self.arr[p] = delay + max((self.arr[q] for q in parents), default=0)
            self.support[p] = (
                {p} if kind == "lever" else set().union(*(self.support[q] for q in parents))
            )
            self.boundary[p] = (
                {p}
                if kind in ("lever", "lock")
                else set().union(*(self.boundary[q] for q in parents))
            )
        self.delay = max(self.arr.values())

    def _aperture(self, bank, control):
        arrivals = set()
        for p in bank:
            _, (data, hold), _, delay = self.eq[p]
            require(
                control not in self.support[data] and self.support[hold] == {control},
                f"mixed data or aperture control at {p}",
            )
            arrivals.add(self.arr[hold] + delay)
            polarity, q = 0, hold
            while q != control:
                kind, parents, _, _ = self.eq[q]
                require(
                    kind in ("max", "repeater", "torch") and len(parents) == 1,
                    "non-monotone bridge aperture",
                )
                polarity ^= int(kind == "torch")
                (q,) = parents
            require(polarity == 1, "capture must hold when low")
        return _sole(arrivals, "skewed bridge aperture")

    def _partition(self):
        first = {p for p, (kind, *_) in self.eq.items() if kind == "lock"} - set(self.back)
        require(len(first) == 2 * self.width, "missing intermediate register")
        x, t = [], []
        for i in range(self.width):
            write = self.eq[self.back[i]][1][0]
            boolean = self.eq[self.back[self.width + i]][1][0]
            selected = _sole(self.boundary[write], "writeback bypasses the first bank")
            require(
                selected in first
                and selected in self.boundary[boolean]
                and self.boundary[boolean] <= first,
                "Boolean logic bypasses the first bank",
            )
            other = _sole(self.boundary[boolean] - {selected}, "missing or crossed Boolean operand")
            t.append(selected)
            x.append(other)
        self.front = tuple(x + t)
        require(set(self.front) == first, "duplicated, misplaced or unused bridge bit")
        branch = self.eq[self.back[-1]][1][0]
        require(self.boundary[branch] == first, "branch is not reduced from the sampled operands")
        self.locks = {p: self.eq[p] for p in (*self.front, *self.back)}
        self.sample_rt = self._aperture(self.front, self.sample)
        self.capture_rt = self._aperture(self.back, self.commit)
        for port, order in (("x", x), ("t", t)):
            for i, p in enumerate(order):
                require(
                    self.probes.get(("front", port, i)) == p,
                    "front register declaration disagrees with metal",
                )
                bit = 4 * (i // 4)
                sources = set(self.inputs[bit : bit + 4])
                if port == "t":
                    sources.update(self.inputs[self.width + bit : self.width + bit + 4])
                    sources.add(self.select)
                require(
                    self.support[self.eq[p][1][0]] == sources,
                    f"uncalibrated or cross-lane converter at {p}",
                )

    def _observe(self):
        extra = {}
        for lane in range(self.lanes):
            for port in ("a", "i"):
                arm = self.probes["arm", port, lane]
                kind, parents, _, _ = self.eq[arm]
                require(
                    kind in ("compare", "subtract") and len(parents) == 2,
                    "missing physical mux mask",
                )
                require(self.support[parents[1]] == {self.select}, "mux control depends on data")
                extra["inhibit", port, lane] = parents[1]
                for i in range(4 * lane, 4 * lane + 4):
                    weight = self.probes["weight", port, i]
                    partial = _sole(
                        (
                            q
                            for q in self.fanout[weight]
                            if self.eq[q][0] in ("subtract", "compare")
                            and weight in self.eq[q][1][1:]
                        ),
                        "disconnected DAC suppression",
                    )
                    extra["partial", port, i] = partial
            for port in ("x", "t"):
                for weight in (8, 4, 2):
                    q = self.probes["adc", port, lane, weight]
                    require(
                        self.eq[q][0] == "subtract" and len(self.eq[q][1]) == 2,
                        "missing physical ADC correction",
                    )
                    gap, side = _calibration(self, q)
                    extra["gap", port, lane, weight] = gap
                    extra["correction", port, lane, weight] = side
        require(not (extra.keys() & self.probes.keys()), "aliased bridge observation names")
        self.points = {**self.probes, **extra}

    def _channels(self, board):
        """Walk receiver-to-source, independently of section tags or declared distance."""
        routes = []
        occupied = set()
        conductor = set()
        for j in range(self.lanes):
            for port in ("x", "t"):
                tap = self.probes["bus", port, j]
                out = _sole(self.fanout[tap], "tapped or missing ADC input")
                step = tuple(x - y for x, y in zip(out, tap, strict=True))
                require(
                    step in ss._FACING.values() and self.eq[out][:2] == ("max", (tap,)),
                    "not a single directed ADC endpoint",
                )
                direction = ss._neg(step)
                chain = [out]
                at = out
                while True:
                    diode = ss._add(at, direction)
                    previous = ss._add(diode, direction)
                    require(
                        self.eq[at][:2] == ("max", (diode,))
                        and self.eq[diode] == ("compare", (previous,), -1, 1)
                        and self.fanout[diode] == {at},
                        "non-unary or bent strength corridor",
                    )
                    chain.extend((diode, previous))
                    conductor.add(ss._add(diode, ss._DOWN))
                    at = previous
                    kind, parents, _, _ = self.eq[at]
                    require(kind == "max", "missing corridor conductor")
                    if len(parents) != 1 or len(self.fanout[at]) != 1:
                        break
                if port == "x":
                    require(
                        parents == (self.probes["packed", "a", j],) and len(self.fanout[at]) == 2,
                        "direct transfer does not start at the operand fork",
                    )
                else:
                    require(
                        set(parents) == {self.probes["arm", k, j] for k in ("a", "i")}
                        and len(self.fanout[at]) == 1,
                        "selected transfer bypasses the physical mux",
                    )
                require(occupied.isdisjoint(chain), "aliased strength tracks")
                occupied.update(chain)
                routes.append(
                    dict(
                        port=port,
                        lane=j,
                        start=at,
                        end=out,
                        step=step,
                        blocks=len(chain) - 1,
                        diodes=(len(chain) - 1) // 2,
                    )
                )
        self.channel_length = _sole({r["blocks"] for r in routes}, "unequal strength track lengths")
        step = _sole({r["step"] for r in routes}, "nonparallel transport")
        axis = next(k for k, v in enumerate(step) if v)
        start = _sole({r["start"][axis] for r in routes}, "staggered transport boundary")
        # Original wide input packers needed eight fixed approach cells. The
        # direct four-subtractor packer uses four and leaves the rest open.
        self.span = self.channel_length - (4 if self.compact_inputs else 8)
        requested = getattr(board, "span", self.span)
        require(
            type(requested) is int and requested == self.span >= 0,
            "claimed span differs from channels",
        )
        actual = {q for q in board.blocks if 1 <= (q[axis] - start) * step[axis] <= self.span}
        require(
            actual <= (occupied | conductor) and len(actual) == 3 * len(routes) * self.span // 2,
            "a foreign device or missing support crosses the transfer corridor",
        )
        self.channels = routes
        self.tracks = self.data_tracks = len(routes)
        self.corridor_rt = self.span // 2
        self.corridor_blocks = len(actual)
        self.corridor_endpoints = [
            [
                r["start"],
                tuple(x + d * self.span for x, d in zip(r["start"], r["step"], strict=True)),
            ]
            for r in routes
        ]

    def levels(self, drive, held, front):
        """Use the supplied settled values as the retained state on closed locks."""
        values = dict(zip(self.inputs, _word(drive, len(self.inputs)), strict=True))
        saved = dict(zip(self.front, _word(front, len(self.front)), strict=True))
        saved.update(zip(self.back, _word(held, len(self.back)), strict=True))
        for p in self.order:
            if p in values:
                continue
            kind, parents, arg, _ = self.eq[p]
            if kind == "lock":
                data, hold = parents
                level = saved[p] if values[hold] else int(bool(values[data])) * 15
                require(level == saved[p], f"settled bridge register disagrees at {p}")
            elif kind == "lamp":
                level = values[parents[0]]
            else:
                level = _number(kind, [values[q] for q in parents], arg)
            values[p] = level
        return values

    def image(self, drive, held, front):
        return Memory._image(self, drive, self.levels(drive, held, front))
