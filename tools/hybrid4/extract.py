"""Trace a mixed-strength capture bank from voxels and physical ports.

No netlist, rail identity, simulator state or emitter tags enter the extraction.
The caller's internal probes are resolved only after the connected logic cone
has been recovered from the lamps.
"""
from __future__ import annotations

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256
import json

from rededa.export import anvil
from rededa.pnr import signal_strength as ss
from rededa.verify.hex import _number
from tools.weave3_micro.meter import require


def _sole(points, issue):
    points = list(points)
    require(len(points) == 1, issue)
    return points[0]


def _capture(view, lamp):
    """Allow exactly one data driver and one isolated, full-swing lock."""
    data = _sole(view.drivers(lamp), f"missing or ambiguous output driver at {lamp}")
    for d in ss._DIRECTIONS:
        q = ss._add(lamp, d)
        require(view.at(q)[0] not in {"solid", "power", "lever", "torch"},
                f"possible external lamp drive at {q}")
    kind, rear, delay = view.at(data)
    require(kind == "repeater" and delay == 1, "expected a one-RT capture repeater")
    view.support(data, ss._DOWN)
    pin = ss._add(data, rear)
    require(view.at(pin)[0] == "solid", f"unisolated capture input at {pin}")
    dx, _, dz = rear
    locks = []
    for d in ((dz, 0, dx), (-dz, 0, -dx)):
        p = ss._add(data, d)
        side, orientation, _ = view.at(p)
        if side in ss._DIODES and orientation == d:
            require(side == "repeater", f"nonbinary lock at {p}")
            locks.append(p)
    lock = _sole(locks, f"ambiguous lock input at {data}")
    return data, ("lock", (pin, lock), -1, delay)


def _word(value, count):
    require(isinstance(value, str) and len(value) == count and set(value) <= {"0", "1"},
            "invalid interface width or symbol")
    return [15 * int(c) for c in value]


class Extracted:
    """Unlabelled contact equations and their settled, phase-level semantics."""

    def __init__(self, board):
        original = dict(board.blocks)
        self.blocks = original
        self.inputs = list(board.inputs)
        self.outputs = list(board.outputs)
        self.probes = dict(board.probes)
        self.width = len(self.outputs) - 4
        require(self.width >= 4 and self.width % 4 == 0
                and len(self.inputs) == len(set(self.inputs)) == 2*self.width + 3,
                "wrong ALU interface")
        self.wall_descriptor = None
        links = {}
        if any(raw.split("[")[0] == "deepslate_brick_wall" for raw in original.values()):
            from . import wallclock
            self.blocks, links, self.wall_descriptor = wallclock.recover(original, self.inputs[-1])
            require(links and set(links.values()) == {self.inputs[-1]}
                    and self.wall_descriptor is not None, "unbound downward capture link")
        lamps = {q for q, raw in self.blocks.items() if raw == "redstone_lamp"}
        require(lamps == set(self.outputs) and len(lamps) == len(self.outputs),
                "missing, duplicated or extra lamp")
        require(not any("powered=true" in raw or "locked=true" in raw or "lit=false" in raw
                        for raw in self.blocks.values()), "unexpected power-on override")
        view = ss._Layout([(*p, "cyan_concrete" if p in lamps else s)
                           for p, s in self.blocks.items()])
        require(view.controls == set(self.inputs), "missing or surplus external lever")
        self.locks = dict(_capture(view, lamp) for lamp in self.outputs)
        require(len(self.locks) == len(lamps), "shared output latch")
        self.eq = {}
        self.fanout = defaultdict(set)
        todo = list(reversed(self.outputs))
        while todo:
            p = todo.pop()
            if p in self.eq:
                continue
            if p in self.locks:
                equation = self.locks[p]
            elif p in lamps:
                equation = ("lamp", tuple(view.drivers(p)), -1, 0)
            elif p in links:
                require(original[p].split("[")[0] == "comparator"
                        and original[p] == self.blocks[p], "missing capture readout")
                view.support(p,ss._DOWN)
                equation = ("repeater", (links[p],), -1, 3)
            else:
                equation = view.equation(p)
            op, src, arg, _ = self.eq[p] = equation
            if op in ("compare", "subtract"):
                require(arg < 0, f"hidden container contact at {p}")
            if op == "max":
                require(1 <= len(src) <= 2, f"missing or ambiguous source at {p}")
            for q in src:
                self.fanout[q].add(p)
            todo.extend(src)
        for p in view.cells.keys() - self.eq.keys():
            above = ss._add(p, ss._UP)
            if links and p == ss._add(self.inputs[-1], view.at(self.inputs[-1])[1]):
                require(view.at(p)[0] == "solid" and not list(set(view.drivers(p)) - {self.inputs[-1]}),
                        "unisolated capture lever support")
                continue
            require(view.at(p)[0] in ("solid", "glass") and above in self.eq
                    and view.at(above)[0] in ss._DIODES,
                    f"orphan device {p} {self.blocks[p]}")
        require(set(links) <= self.eq.keys(), "unused capture transport")
        require(set(self.probes.values()) <= self.eq.keys(), "detached interior observation")
        try:
            self.order = tuple(TopologicalSorter({q: eq[1] for q, eq in self.eq.items()}).static_order())
        except CycleError as exc:
            raise ValueError(f"combinational cycle at {exc.args[1][0]}") from exc
        self.arr, self.support = {}, {}
        for p in self.order:
            op, parents, _, delay = self.eq[p]
            self.arr[p] = delay + max((self.arr[src] for src in parents), default=0)
            self.support[p] = {p} if op == "lever" else set().union(
                *(self.support[q] for q in parents))
        self.delay = max(self.arr.values())
        self.capture_arrivals = []
        capture = self.inputs[-1]
        for p, (_, (data, lock), _, delay) in self.locks.items():
            require(capture not in self.support[data] and self.support[lock] == {capture},
                    "unisolated data or aperture")
            self.capture_arrivals.append(self.arr[lock] + delay)
            polarity, q = 0, lock
            while q != capture:
                op, drivers, _, _ = self.eq[q]
                require(op in {"max", "repeater", "torch"} and len(drivers) == 1,
                        "non-unary lock tree")
                polarity ^= int(op == "torch")
                q, = drivers
            require(polarity == 1, "expected low capture to hold")
        require(len(set(self.capture_arrivals)) == 1, f"capture skew: {self.capture_arrivals}")
        self.capture_rt = self.capture_arrivals[0]
        self.comparators = sorted(q for q, eq in self.eq.items()
                                  if eq[0] in ("compare", "subtract") or q in links)
        self.digest = sha256(json.dumps([
            sorted(original.items()), self.inputs, self.outputs,
            sorted((repr(k), p) for k, p in self.probes.items()), sorted(self.eq.items())
        ], separators=(",", ":")).encode()).hexdigest()

    def levels(self, drive, held):
        """Recompute every value. Held is the retained or newly captured word."""
        values = dict(zip(self.inputs, _word(drive, len(self.inputs)), strict=True))
        saved = dict(zip(self.locks, _word(held, len(self.outputs)), strict=True))
        for p in self.order:
            if p in values:
                continue
            kind, deps, arg, _ = self.eq[p]
            if kind == "lock":
                level = saved[p] if values[deps[1]] else 15 * int(bool(values[deps[0]]))
                require(level == saved[p], f"captured data disagrees at {p}")
            elif kind == "lamp":
                level = values[deps[0]]
            else:
                level = _number(kind, [values[q] for q in deps], arg)
            values[p] = level
        return values

    def image(self, drive, held):
        values = self.levels(drive, held)
        states = {}
        for p, raw in self.blocks.items():
            kind, properties = anvil._parse(raw)
            attrs = properties.copy()
            if kind in ("repeater", "comparator", "lever"):
                attrs["powered"] = str(bool(values[p])).lower()
                if kind == "repeater":
                    attrs["locked"] = str(p in self.locks and bool(values[self.eq[p][1][1]])).lower()
            elif kind in ("redstone_torch", "redstone_wall_torch", "redstone_lamp"):
                attrs["lit"] = str(bool(values[p])).lower()
            states[p] = anvil._state(kind, attrs)
        if self.wall_descriptor is not None:
            from . import wallclock
            wallclock.expand(self.wall_descriptor, drive[-1] == "1", states)
        return states, {p: values[p] for p in self.comparators}
