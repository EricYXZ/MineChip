"""Recover every independent four-bit feedback cut from the mirrored macro.

No transfer is assigned to a bitwise equivalent circuit for size accounting.
The decoder checks cover all address and control combinations. Unary
transport and physical max merges are verified at the actual row contacts.
"""

from __future__ import annotations

from collections import Counter
from graphlib import TopologicalSorter
from itertools import product

from rededa.pnr import signal_strength as ss
from rededa.verify.hex import _number
from rededa.verify.ticks import Device
from tools.weave3_micro.meter import require

from . import lab_io as io, mem_extract, retained_ring


def _back(eq, start, cut):
    """All ancestors through the sources at which this proof will be split."""
    todo = [start]
    seen = set()
    roots = set()
    while todo:
        q = todo.pop()
        if q in seen:
            continue
        seen.add(q)
        if q in cut:
            roots.add(q)
        else:
            todo.extend(eq[q][1])
    return seen, roots


def _bits(n, width):
    return [(n >> i) & 1 for i in range(width)]


def _assert_plateau(eq, p, cut):
    seen, roots = _back(eq, p, cut)
    for q in seen - cut:
        kind, parents, _, _ = eq[q]
        require(
            (kind == "max" and 1 <= len(parents) <= 3) or (kind == "compare" and len(parents) == 1),
            "unproved strength transform on shared bus",
        )
    require(roots == cut, "unshared, foreign or omitted signal source")
    return seen


class Bank:
    def __init__(self, board):
        self.spec = s = board.spec
        self.inputs = tuple(board.inputs)
        self.outputs = tuple(board.outputs)
        self.b = board.blocks
        self.taps = dict(board.probes)
        require(
            s.read_ports == 1
            and s.groups == 1
            and len(self.inputs) == s.width + s.write_bits + s.read_bits[0] + 2
            and len(set(self.inputs)) == len(self.inputs)
            and len(set(self.outputs)) == len(self.outputs) == s.width,
            "unsupported or aliased 1R1W interface",
        )
        self.we, self.clock = self.inputs[-2:]
        self.data = self.inputs[: s.width]
        self.wa = self.inputs[s.width : s.width + s.write_bits]
        self.ra = self.inputs[s.width + s.write_bits : -2]
        self._extract()
        self._split()
        self._bind()
        self.metrics = self._timing()
        self.digest = io.sha(
            [
                sorted(self.b.items()),
                self.inputs,
                self.outputs,
                sorted(self.eq.items()),
                sorted(self.cuts.items()),
                sorted(self.sample.items()),
            ]
        )

    def _extract(self):
        view = ss._Layout([(*p, raw) for p, raw in self.b.items()])
        require(view.controls == set(self.inputs), "unknown lever or missing physical control")
        eq = {}
        queue = list(self.outputs)
        while queue:
            p = queue.pop()
            if p in eq:
                continue
            kind, parents, arg, _ = eq[p] = view.equation(p)
            if kind in {"compare", "subtract"}:
                require(arg < 0, "foreign container on a real strength line")
            if kind == "max":
                require(1 <= len(parents) <= 3, f"unpowered or overdriven conductor {p}")
            queue.extend(parents)
        for p in self.b.keys() - eq.keys():
            above = ss._add(p, ss._UP)
            attached = above in view.controls and ss._add(above, view.at(above)[1]) == p
            require(
                view.at(p)[0] in {"solid", "glass"}
                and above in eq
                and (view.at(above)[0] in ss._DIODES or attached),
                f"unattached device at {p}",
            )
        require(
            set(self.inputs) <= eq.keys() and set(self.taps.values()) <= eq.keys(),
            "unattached public control or diagnostic electrode",
        )
        self.eq = eq

    def _split(self):
        deps = {p: record[1] for p, record in self.eq.items()}
        rings = [mem_extract.latch(self.eq, group) for group in mem_extract.components(deps)]
        by_point = {c.junction: c for c in rings}
        self.cells = {}
        self.cuts = {}
        self.sample = {}
        for r, j in product(range(self.spec.depth), range(self.spec.lanes)):
            point = self.taps[j, "q", r]
            require(point in by_point, "read label is not an independent memory junction")
            cell = by_point.pop(point)
            require(
                sum(self.eq[p][0] in ("compare", "subtract") for p in cell.loop) == 4,
                "expected one compact four-RT retention loop",
            )
            self.cells[r, j] = cell
            self.cuts[cell.feedback] = (r, j)
            require(
                deps[cell.feedback][0] == cell.retained
                and self.taps[j, "feedback", r] == cell.feedback
                and self.taps[j, "write", r] == cell.write,
                "write or retention mask misassociated",
            )
            deps[cell.feedback] = deps[cell.feedback][1:]
            q = cell.retained
            while self.eq[q][0] == "max" and len(self.eq[q][1]) == 1:
                (q,) = self.eq[q][1]
            require(q in cell.loop and self.eq[q][0] == "compare", "no native retained amplitude")
            self.sample[r, j] = q
        require(
            not by_point
            and len(rings) == len(self.cuts) == len(set(self.sample.values())) == self.spec.rings,
            "duplicate, phantom or missing four-bit state",
        )
        self.deps = deps
        self.order = tuple(TopologicalSorter(deps).static_order())
        self.cut = {p: (op, deps[p], arg, d) for p, (op, _, arg, d) in self.eq.items()}
        self.support = {}
        self.upstream = {}
        self.arr = {}
        external = set(self.inputs)
        for p in self.order:
            parents = self.deps[p]
            self.arr[p] = self.eq[p][3] + max((self.arr[q] for q in parents), default=0)
            self.support[p] = (
                {p} if p in external else set().union(*(self.support[q] for q in parents))
            )
            self.upstream[p] = (
                {self.cuts[p]}
                if p in self.cuts
                else set().union(*(self.upstream[q] for q in parents))
            )

    def _bind(self):
        self.masks = {}
        self.source = {}
        self.junctions = {}
        self.write_drive = {}
        self.read_drive = {}
        used = set()
        for (r, j), cell in self.cells.items():
            w, wgate = self.eq[cell.write][1]
            fgate = self.eq[cell.feedback][1][1]
            p = self.taps[j, "read", r]
            kind, parents, _, _ = self.eq[p]
            require(
                kind == "subtract" and len(parents) == 2 and parents[0] in cell.loop,
                "foreign state entering an isolated read mask",
            )
            rg = parents[1]
            self.masks[r, j] = {"write": wgate, "feedback": fgate, "read": rg}
            for node, control in (
                (wgate, {self.we, self.clock, *self.wa}),
                (fgate, {self.we, self.clock, *self.wa}),
                (rg, set(self.ra)),
            ):
                require(
                    self.eq[node][0] == "repeater"
                    and self.support[node] == control
                    and not self.upstream[node],
                    "foreign input at a physical mask",
                )
            target = self.data[4 * j : 4 * j + 4]
            require(
                self.support[w] == set(target) and not self.upstream[w],
                "crossed data or retained data alias",
            )
            source = self.taps["packed", "d", j]
            self.source[j] = source
            used.update(_assert_plateau(self.eq, w, {source}))
            self.write_drive[r, j] = w
            self.read_drive[r, j] = p
        for j in range(self.spec.lanes):
            q = self.taps[j, "bus"]
            self.junctions[j] = q
            cuts = {self.read_drive[r, j] for r in range(self.spec.depth)}
            require(len(cuts) == self.spec.depth, "two rows claim one read transistor")
            _assert_plateau(self.eq, q, cuts)
            require(
                self.upstream[q] == {(r, j) for r in range(self.spec.depth)},
                "unbound physical read merge",
            )
            for p in self.outputs[4 * j : 4 * j + 4]:
                cone, roots = _back(self.eq, p, {q})
                require(
                    roots == {q} and not (set(self.inputs) | set(self.cuts)).intersection(cone),
                    "secondary data source in physical ADC",
                )
        self.distribution_devices = len(used)

    def _timing(self):
        lo, hi = mem_extract._phase_distance(self.cut, self.order, self.clock)
        windows = {
            (lo[m["write"]], lo[m["feedback"]], hi[m["feedback"]], hi[m["write"]])
            for m in self.masks.values()
        }
        require(len(windows) == 1, f"skewed word pulses {sorted(windows)}")
        a, b, c, d = next(iter(windows))
        require(a + 1 == b == c == d - 1, "unsafe handoff of a 4 RT write pulse")
        arrivals = [set() for _ in range(self.spec.lanes)]
        for root in self.ra:
            early, late = mem_extract._phase_distance(self.cut, self.order, root)
            for j, p in self.junctions.items():
                arrivals[j].update((early[p], late[p]))
        require(
            all(len(times) == 1 for times in arrivals),
            f"unbalanced address propagation {list(map(sorted, arrivals))}",
        )
        return dict(
            aperture_rt=[a, b, d],
            write_skew_rt=0,
            address_to_bus_rt=[next(iter(x)) for x in arrivals],
            conservative_settle_rt=max(self.arr.values()),
            clock_to_read_rt=max(hi[p] for p in self.outputs),
            data_to_mask_rt=max(self.arr[p] for p in self.write_drive.values()),
            active_pulse_width_rt=4,
            one_shot_included=False,
        )

    def control(self):
        """All address/enable/strobe cases on unreduced selector contacts."""
        result = {}
        for mode, pins, tags in (
            ("read", self.ra, ("read",)),
            ("write", (*self.wa, self.we, self.clock), ("write", "feedback")),
        ):
            n = 1 << len(pins)
            mask = (1 << n) - 1
            values = {p: sum(1 << k for k in range(n) if k >> i & 1) for i, p in enumerate(pins)}
            wanted = set()
            for controls in self.masks.values():
                for tag in tags:
                    cone, boundary = _back(self.eq, controls[tag], set(pins))
                    require(boundary == set(pins), "nonlocal enable or address source")
                    wanted.update(cone)
            for p in self.order:
                if p not in wanted or p in values:
                    continue
                op, parents, _, _ = self.eq[p]
                require(
                    op in {"torch", "max", "repeater"} and (op == "max" or len(parents) == 1),
                    "magnitude logic in a binary control cone",
                )
                merged = 0
                for q in parents:
                    merged |= values[q]
                values[p] = mask ^ merged if op == "torch" else merged
            for (r, j), controls in self.masks.items():
                if mode == "read":
                    selected = 1 << self.spec.read_codes[0][r]
                else:
                    code = self.spec.write_codes[r]
                    selected = 1 << (code | (3 << self.spec.write_bits))
                for tag in tags:
                    expected = selected if tag == "feedback" else mask ^ selected
                    require(
                        values[controls[tag]] == expected,
                        f"unselected or wrong active mask {tag} at row {r} lane {j}",
                    )
            result[mode] = dict(
                patterns=n,
                terminals=len(self.cells) * len(tags),
                devices=len(wanted),
                truth_sha256=io.sha(sorted(values.items())),
            )
        return result

    def conversion(self):
        """Exhaust the finite conversion boundaries independently of arbitrary Q."""
        samples = []
        for value in range(16):
            levels = {p: 15 * int(value >> (i % 4) & 1) for i, p in enumerate(self.data)}
            levels.update(dict.fromkeys(self.junctions.values(), value))
            for p in self.order:
                if p in levels or p in self.cuts:
                    continue
                op, parents, arg, _ = self.eq[p]
                if op != "lever" and all(k in levels for k in parents):
                    levels[p] = _number(op, [levels[k] for k in parents], arg)
            digits = [levels[self.source[j]] for j in range(self.spec.lanes)]
            outputs = [levels[p] for p in self.outputs]
            require(
                digits == [value] * self.spec.lanes
                and outputs == [15 * int(value >> (j % 4) & 1) for j in range(self.spec.width)],
                "incorrect DAC weight or ADC residual",
            )
            samples.append((digits, outputs))
        return dict(
            levels_per_contact=16,
            dacs=self.spec.lanes,
            adcs=self.spec.lanes,
            truth_sha256=io.sha(samples),
        )

    def levels(self, data, wa, ra, we, clk, memory):
        s = self.spec
        require(
            all(
                type(v) is int and 0 <= v < 1 << w
                for v, w in (
                    (data, s.width),
                    (wa, s.write_bits),
                    (ra, s.read_bits[0]),
                    (we, 1),
                    (clk, 1),
                )
            )
            and len(memory) == s.depth
            and all(type(x) is int and 0 <= x < 1 << s.width for x in memory),
            "outside open-state physical register domain",
        )
        drive = (
            *_bits(data, s.width),
            *_bits(wa, s.write_bits),
            *_bits(ra, s.read_bits[0]),
            we,
            clk,
        )
        states = dict(zip(self.inputs, (15 * x for x in drive), strict=True))
        for p in self.order:
            if p in states:
                continue
            op, _, arg, _ = self.eq[p]
            parents = [states[q] for q in self.deps[p]]
            if p in self.cuts:
                r, j = self.cuts[p]
                parents.insert(0, memory[r] >> (j * 4) & 15)
            states[p] = _number(op, parents, arg)
        after = tuple(
            data if we and clk and code == wa else memory[r] for r, code in enumerate(s.write_codes)
        )
        expected = dict(zip(s.read_codes[0], after, strict=True)).get(ra, 0)
        require(
            all(states[p] == after[r] >> (4 * j) & 15 for (r, j), p in self.sample.items())
            and all(states[p] == 15 * int(expected >> i & 1) for i, p in enumerate(self.outputs)),
            "wrong physical read, write or retained amplitude",
        )
        return states

    def devices(self, memory):
        values = self.levels(0, 0, 0, 0, 0, memory)
        result = {}
        for p in self.order:
            k, src, _, d = self.eq[p]
            kind = {"lever": "source", "constant": "source", "max": "wire"}.get(k, k)
            split = kind in ("compare", "subtract")
            result[p] = Device(
                kind,
                src[:1] if split else src,
                src[1:] if split else (),
                max(1, d),
                values[p],
                prioritize=retained_ring._priority(self.b, p),
            )
        return result

    def inventory(self):
        return dict(
            status="SCREENED",
            scored=False,
            admission="DEFER",
            contacts_sha256=self.digest,
            physical_sites=len(self.b),
            drivers=len(self.eq),
            active_devices=dict(Counter(k for k, _, _, _ in self.eq.values())),
            timing=self.metrics,
            data_transport=self.distribution_devices,
            independent_state_bits=4 * len(self.sample),
            retention_sites=len(self.sample),
            mask_checks=self.control(),
            conversion=self.conversion(),
        )
