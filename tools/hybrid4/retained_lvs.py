"""Independent electrical extraction of the unwired 8x4 1R1W aperture experiment."""

from __future__ import annotations

from graphlib import TopologicalSorter

from rededa.pnr import signal_strength as ss
from rededa.verify.hex import _number
from rededa.verify.ticks import Device
from tools.weave3_micro.meter import require

from . import mem_extract, retained_ring as rr


class Array:
    def __init__(self, board):
        require(
            (board.depth, board.width, board.reads) == (8, 4, 1)
            and len(set(board.inputs)) == len(board.inputs) == 12
            and len(set(board.outputs)) == len(board.outputs) == 4,
            "incorrect macro interface",
        )
        self.board = board
        self.inputs, self.outputs = tuple(board.inputs), tuple(board.outputs)
        self.data, self.wa, self.ra = self.inputs[:4], self.inputs[4:7], self.inputs[7:10]
        self.we, self.clock = self.inputs[-2:]
        view = ss._Layout([(*p, s) for p, s in board.blocks.items()])
        require(view.controls == set(self.inputs), "unobserved or undeclared storage pin")
        eq = self.eq = {}
        todo = list(self.outputs)
        while todo:
            p = todo.pop()
            if p in eq:
                continue
            op, src, arg, _ = eq[p] = view.equation(p)
            if op in ("compare", "subtract"):
                require(arg < 0, "comparator override on live bus")
            if op == "max":
                require(1 <= len(src) <= 3, f"open or saturated conductor at {p}")
            todo.extend(src)
        for p in set(view.cells) - eq.keys():
            up = ss._add(p, ss._UP)
            # A floor lever can drive a neighboring diode directly. Its
            # actual support remains mandatory, without being a signal.
            floor = (up in view.controls and ss._add(up, view.at(up)[1]) == p)
            require(
                view.at(p)[0] in ("glass", "solid") and up in eq
                and (view.at(up)[0] in ss._DIODES or floor),
                f"unattached macro device at {p}",
            )
        require(set(board.probes.values()) <= eq.keys(), "unconnected internal endpoint")
        deps = self.deps = {p: item[1] for p, item in eq.items()}
        loops = [mem_extract.latch(eq, group) for group in mem_extract.components(deps)]
        raw = {cell.junction: cell for cell in loops}
        require(
            len(loops) == len(raw) == 8 and set(raw) == {board.probes["q", r] for r in range(8)},
            "duplicate or missing retention ring",
        )
        self.cells = [raw[board.probes["q", r]] for r in range(8)]
        self.cuts = {c.feedback: i for i, c in enumerate(self.cells)}
        for r, c in enumerate(self.cells):
            require(
                (c.write, c.feedback) == (board.probes["write", r], board.probes["feedback", r])
                and sum(eq[p][0] in ("compare", "subtract") for p in c.loop) == 4,
                "changed local feedback association",
            )
            deps[c.feedback] = deps[c.feedback][1:]
        self.order = tuple(TopologicalSorter(deps).static_order())
        support, arrival = {}, {}
        for p in self.order:
            support[p] = {p} if p in view.controls else set().union(*(support[q] for q in deps[p]))
            arrival[p] = eq[p][3] + max((arrival[q] for q in deps[p]), default=0)
        self.settle_rt = max(arrival.values())
        cut = {p: (op, deps[p], arg, d) for p, (op, _, arg, d) in eq.items()}
        lo, hi = mem_extract._phase_distance(cut, self.order, self.clock)
        read_delays = [mem_extract._phase_distance(cut, self.order, q) for q in self.ra]
        self.taps = dict(board.probes)
        timings = set()
        self.decode = []
        for r, c in enumerate(self.cells):
            data, wg = eq[c.write][1]
            fg = eq[c.feedback][1][1]
            sense = self.taps["read", r]
            require(
                eq[sense][0] == "subtract" and len(eq[sense][1]) == 2, "no independent sense mask"
            )
            read, rg = eq[sense][1]
            require(
                read in c.loop and support[rg] == set(self.ra),
                "crossed row or write-inhibited read",
            )
            require(
                support[wg] == support[fg] == {self.we, self.clock, *self.wa}
                and support[data] == set(self.data),
                "unqualified write or cross-domain data",
            )
            require(all(eq[p][0] == "repeater" for p in (wg, fg, rg)), "non-restoring local mask")
            require(lo[wg] + 1 == lo[fg] == hi[fg] == hi[wg] - 1, "unsafe feedback handoff")
            timings.add((lo[wg], lo[fg], hi[wg]))
            times = {t[rg] for bounds in read_delays for t in bounds}
            require(len(times) == 1, "skewed address literals at read mask")
            self.decode.append(times.pop())
            self.taps.update(
                {
                    ("write_gate", r): wg,
                    ("feedback_gate", r): fg,
                    ("sense_gate", r): rg,
                    ("din", r): data,
                    ("retained", r): c.retained,
                }
            )
        require(len(timings) == 1, "clock aperture skew across words")
        self.open_rt, self.inhibit_rt, self.close_rt = timings.pop()
        self.readout_rt = []
        for p in self.ra:
            earliest, latest = mem_extract._phase_distance(cut, self.order, p)
            bus = self.taps["bus"]
            self.readout_rt.extend((earliest[bus], latest[bus]))
        require(len(set(self.readout_rt)) == 1, "address skew on merged strength bus")

    def levels(self, pins, words):
        require(
            len(pins) == 12
            and len(words) == 8
            and all(v in (0, 1) for v in pins)
            and all(type(v) is int and 0 <= v <= 15 for v in words),
            "bad memory state or pin",
        )
        values = {p: bit * 15 for p, bit in zip(self.inputs, pins, strict=True)}
        for p in self.order:
            if p in values:
                continue
            op, _, arg, _ = self.eq[p]
            inputs = [values[src] for src in self.deps[p]]
            if p in self.cuts:
                inputs.insert(0, words[self.cuts[p]])
            values[p] = _number(op, inputs, arg)
        return values

    def devices(self, words, *, reverse=False, priority=True):
        initial = self.levels([0] * 12, words)
        devices = {}
        for p in sorted(self.order, reverse=reverse):
            op, src, _, d = self.eq[p]
            kind = {"lever": "source", "constant": "source", "max": "wire"}.get(op, op)
            split = kind in ("compare", "subtract")
            devices[p] = Device(
                kind,
                src[:1] if split else src,
                src[1:] if split else (),
                max(d, 1),
                initial[p],
                prioritize=priority and rr._priority(self.board.blocks, p),
            )
        return devices

    def describe(self):
        return dict(
            blocks=len(self.board.blocks),
            devices=len(self.order),
            settle_rt=self.settle_rt,
            state_bits=32,
            loops=len(self.cells),
            aperture_rt=[self.open_rt, self.inhibit_rt, self.close_rt],
            read_to_bus_rt=self.readout_rt[0],
            read_mask_rt=self.decode,
            rows=[
                dict(
                    junction=c.junction,
                    feedback=c.feedback,
                    write=c.write,
                    retained=c.retained,
                    loop=sorted(c.loop),
                )
                for c in self.cells
            ],
        )
