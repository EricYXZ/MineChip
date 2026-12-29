"""Derive SS equations and a four-bit RedProof miter from unlabelled block contacts."""

from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from .. import anvil, logic, rtl, signal_strength
from ..frontend.hex import evaluate, ports, require, vectors
from ..frontend import hexflow
from .ticks import Device, Network


def _max(words, gates):
    value = logic.const(0, 4)
    for word in words:
        value = gates.choose(gates.less(value, word), word, value)
    return value


def _logic(op, pins, arg, gates):
    if op == "constant":
        return logic.const(arg, 4)
    if op == "max":
        return _max(pins, gates)
    rear = pins[0]
    if op in ("torch", "repeater"):
        high = gates.fold("OR", rear)
        return ((-high if op == "torch" else high),) * 4
    side = _max(pins[1:], gates)
    if arg >= 0:
        rear = gates.choose(gates.fold("AND", rear), rear, logic.const(arg, 4))
    if op == "compare":
        return gates.choose(gates.less(rear, side), logic.const(0, 4), rear)
    require(op == "subtract", "unrecognized physical primitive")
    diff = gates.add((*rear, -1), (*side, -1), sub=True)
    return gates.choose(diff[4], logic.const(0, 4), diff[:4])


def _number(op, pins, arg):
    if op == "constant":
        return arg
    if op == "max":
        return max(pins, default=0)
    if op == "torch":
        return 15 * int(not pins[0])
    if op == "repeater":
        return 15 * int(bool(pins[0]))
    rear = arg if arg >= 0 and pins[0] < 15 else pins[0]
    side = max(pins[1:], default=0)
    if op == "compare":
        return rear if rear >= side else 0
    return max(0, rear - side)


class Extracted:
    def __init__(self, layout, blocks=None):
        self.inputs = {k: tuple(v) for k, v in layout["inputs"].items()}
        self.outputs = {k: tuple(v) for k, v in layout["outputs"].items()}
        self.binary_outputs = layout.get("binary_outputs", [])
        rows = layout["blocks"] if blocks is None else [(*p, raw) for p, raw in blocks.items()]
        model = signal_strength._Layout(rows, barrels=self.inputs.values())
        self.model = model
        self.source = {p: k for k, p in self.inputs.items()}
        self.cut = tuple(layout["latch"]["held"]) if layout.get("latch") else None
        self.flow = "latches" in layout
        latches = layout["latches"] if self.flow else ({"": layout["latch"]} if self.cut else {})
        self.cuts = {name: tuple(details["held"]) for name, details in latches.items()}
        cuts = set(self.cuts.values())
        require(len(cuts) == len(latches), "two latches share a return")
        self.widths = {k: 1 if model.at(p)[0] == "lever" else 4 for k, p in self.inputs.items()}
        self.compare = sorted(p for p in model.cells if model.at(p)[0] in ("compare", "subtract"))
        require(
            len(self.source) == len(self.inputs)
            and set(self.source)
            == {p for p in model.cells if model.at(p)[0] in ("barrel", "lever")},
            "ports differ from controls",
        )
        require(
            set(self.outputs.values()) <= set(self.compare), "output must be a physical comparator"
        )
        for name, latch in latches.items():
            require(self.cuts[name] in self.compare, "missing latch return")
            require(self.widths.get(latch["enable"]) == 1, "missing latch control")
            for key in ("write", "feedback"):
                require(
                    model.at(tuple(latch[key]))[0] == "subtract",
                    "latch requires two subtractor gates",
                )
        pending = list(self.outputs.values()) + list(self.cuts.values())
        equations = {}
        while pending:
            p = pending.pop()
            if p in equations:
                continue
            eq = model.equation(p)
            equations[p] = eq
            pending.extend(eq[1])
        for p in model.cells:
            kind = model.at(p)[0]
            if kind not in ("glass", "solid"):
                require(p in equations, f"unconnected {kind} at {p}")
            elif p not in equations:
                x, y, z = p
                require(
                    model.at((x, y + 1, z))[0] in ("repeater", "compare", "subtract"),
                    f"unused support or junction at {p}",
                )
        depend = {p: tuple(s for s in eq[1] if s not in cuts) for p, eq in equations.items()}
        try:
            self.order = list(TopologicalSorter(depend).static_order())
        except CycleError as exc:
            raise ValueError("Hex: feedback outside the storage cut") from exc
        self.eq = equations
        self.arr = {}
        for p in self.order:
            op, src, arg, delay = equations[p]
            if op in ("compare", "subtract"):
                require(arg < 0, f"unexpected container override at {p}")
            self.arr[p] = delay + max((self.arr[s] for s in depend[p]), default=0)
        self.delay = max(self.arr.values())
        # A full latch traversal must settle before closing the write window.
        self.period = max(48, 2 * self.delay + 32)
        self.graph = self.binary()
        self.graph["strength"] = [
            dict(
                pos=p,
                op=equations[p][0],
                drivers=equations[p][1],
                arg=equations[p][2],
                delay_rt=equations[p][3],
                arrival_rt=self.arr[p],
            )
            for p in self.order
        ]
        self.graph["held_at"] = self.cuts if self.flow else self.cut

    def binary(self):
        g = rtl.Graph()
        gates = logic.Logic(g, "ripple")
        positions = {}

        def word(name, width, p):
            bits = []
            for i in range(width):
                key = f"{name}[{i}]" if width > 1 else name
                index = len(g.nodes) + 1
                g.nodes[index] = ("IN", ())
                g.inputs[key] = index
                positions[index] = p
                bits.append(index)
            return tuple(bits) if width > 1 else (bits[0],) * 4

        values = {p: word(name, self.widths[name], p) for name, p in self.inputs.items()}
        held = {p: word(hexflow.cut("held", k), 4, p) for k, p in self.cuts.items()}
        for p in self.order:
            if p in values:
                continue
            op, src, arg, _ = self.eq[p]
            start = len(g.nodes) + 1
            pins = [held[q] if q in held else values[q] for q in src]
            values[p] = _logic(op, pins, arg, gates)
            positions.update(dict.fromkeys(range(start, len(g.nodes) + 1), p))
        ends = dict(self.outputs)
        ends.update({hexflow.cut("stored", k): p for k, p in self.cuts.items()})
        results = {}
        for key, p in ends.items():
            if key in self.binary_outputs:
                results[key] = values[p][0]
                key = hexflow.cut("logic", key)
            results.update({f"{key}[{i}]": v for i, v in enumerate(values[p])})
        return dict(
            inputs=g.inputs,
            outputs=results,
            nodes=g.nodes,
            positions=positions,
            state={},
            next={},
            clock=None,
        )

    def settle(self, inputs, held=0):
        if self.flow:
            state = hexflow.retained(self.cuts, held)
            old = {p: state[k] for k, p in self.cuts.items()}
        else:
            require(
                type(held) is int and 0 <= held < 16 and (self.cut or held == 0),
                "invalid stored level",
            )
            old = {self.cut: held} if self.cut else {}
        require(
            inputs.keys() == self.widths.keys()
            and all(type(v) is int and 0 <= v < (1 << self.widths[k]) for k, v in inputs.items()),
            "incorrect strength input",
        )
        values = {p: inputs[k] * (15 if self.widths[k] == 1 else 1) for k, p in self.inputs.items()}
        for p in self.order:
            if p not in values:
                op, src, arg, _ = self.eq[p]
                values[p] = _number(op, [old[q] if q in old else values[q] for q in src], arg)
        q_next = (
            {k: values[p] for k, p in self.cuts.items()} if self.flow else values.get(self.cut, 0)
        )
        return {n: values[q] for n, q in self.outputs.items()}, q_next, values

    def parked(self):
        _, _, values = self.settle(dict.fromkeys(self.inputs, 0))
        table = {p: anvil._state(*anvil._parse(raw)) for p, raw in self.model.cells.items()}
        for p, v in values.items():
            op = self.eq[p][0]
            if op not in ("torch", "compare", "subtract", "repeater", "lever"):
                continue
            kind, attributes = anvil._parse(table[p])
            flags = attributes.copy()
            flags["lit" if op == "torch" else "powered"] = "true" if v else "false"
            table[p] = anvil._state(kind, flags)
        return table, {p: values[p] for p in self.compare}

    def waveform(self, rows, *, held=0, watch=None):
        """Reinsert the analog feedback edge. There is no per-vector reset."""
        _, _, idle = self.settle(dict.fromkeys(self.inputs, 0), held)
        devices = {}
        for p in self.order:
            op, src, arg, delay = self.eq[p]
            k = {"max": "wire", "constant": "source", "barrel": "source", "lever": "source"}.get(
                op, op
            )
            split = k in ("subtract", "compare")
            devices[p] = Device(
                k, src[:1] if split else src, src[1:] if split else (), max(delay, 1), idle[p]
            )
        changes = []
        for i, row in enumerate(rows):
            for k, p in self.inputs.items():
                changes.append(
                    (i * self.period + 1, p, row[k] * (15 if self.widths[k] == 1 else 1))
                )
        probes = {**self.outputs, **(watch or {})}
        probes.update({hexflow.cut("stored", k): p for k, p in self.cuts.items()})
        network = Network(
            devices,
            probes=probes,
            trace_limit=min(100000, max(16, 1 + len(rows) * 64)),
            event_limit=10000000,
        )
        return network.run(changes, len(rows) * self.period)

    def check(self, spec):
        require(self.widths == ports(spec), "pin types differ from the declared interface")
        rows = list(vectors(spec))
        evidence = self.waveform(rows)
        require(
            not evidence["pending"] and not (set(evidence["warning_counts"]) - {"GLITCH"}),
            "unstable output or incomplete transient trace",
        )
        cases = []
        held = 0
        index = 0
        frames = evidence["samples"]
        for i, inputs in enumerate(rows):
            expected, q = evaluate(spec, inputs, held)
            actual, next_q, values = self.settle(inputs, held)
            require(expected == actual and q == next_q, f"strength mismatch in vector {i}")
            while index + 1 < len(frames) and frames[index + 1]["gt"] <= (i + 1) * self.period:
                index += 1
            sample = frames[index]["signals"]
            stored = (
                {k: sample[hexflow.cut("stored", k)] for k in self.cuts}
                if self.flow
                else sample.get("stored", 0)
            )
            require(
                all(sample[k] == v for k, v in expected.items()) and stored == q,
                f"latch or transient mismatch in vector {i}",
            )
            held = q
            cases.append(
                dict(
                    drive="".join(format(inputs[k], "x") for k in self.inputs),
                    observed="".join(format(expected[k], "x") for k in self.outputs),
                    probes="".join(format(values[p], "x") for p in self.compare),
                )
            )
        return cases, evidence
