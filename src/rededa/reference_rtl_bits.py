"""Independent bit equations for the RTL reference interpreter.

Signals and gate results have positive integer IDs. Literal strings are
reserved for constants. Words are tuples in least-significant-bit order.
The reference uses plain truth functions with no technology costs, cuts,
signed graph edges, synthesized state names or placement information.
"""

from __future__ import annotations

from functools import reduce
from graphlib import CycleError, TopologicalSorter

Bit = int | str
Word = tuple[Bit, ...]

_PINS = {"AND": "AB", "OR": "AB", "XOR": "AB", "NOT": "A", "MUX": "ABS"}


def bits(number: int, width: int) -> Word:
    return tuple("1" if (number >> i) & 1 else "0" for i in range(width))


def number(word: Word, signed=False) -> int | None:
    if not all(v in ("0", "1") for v in word):
        return None
    value = sum((v == "1") << i for i, v in enumerate(word))
    return value - (1 << len(word)) if signed and word and word[-1] == "1" else value


def resize(word, width, signed=False):
    if width <= len(word):
        return word[:width]
    return word + (word[-1] if signed and word else "0",) * (width - len(word))


class Equations:
    """Construct primitive equations, then resolve hierarchical alias chains once."""

    def __init__(self):
        self._id = 1
        self._wires = {}
        self.labels = {}
        self.ports = {}
        self.inputs = set()
        self.flops = {}
        self.gates = {}
        self._sharing = {}
        self.unknown_checks = {}

    def _allocate(self):
        self._id += 1
        if self._id > 262144:
            raise ValueError("reference bit equation limit exceeded")
        return self._id

    def wire(self, label):
        if label not in self._wires:
            i = self._allocate()
            self._wires[label] = i
            self.labels[i] = label
        return self._wires[label]

    def _emit(self, op, *terms):
        signature = op, terms
        # Two distinct out-of-range reads must not accidentally acquire the
        # same symbolic value through structural sharing of their X branch.
        if "x" in terms or "z" in terms:
            i = self._allocate()
            self.gates[i] = signature
            return i
        if signature not in self._sharing:
            i = self._allocate()
            self.gates[i] = signature
            self._sharing[signature] = i
        return self._sharing[signature]

    def drive(self, destination, source, clock=None):
        if destination in self.gates or destination in self.flops or destination in self.inputs:
            raise ValueError(f"multiple reference drivers for {self.labels[destination]}")
        if clock is None:
            self.gates[destination] = ("BUF", (source,))
        else:
            self.flops[destination] = (clock, source)

    def inv(self, a):
        if a in ("0", "1"):
            return "1" if a == "0" else "0"
        if a in self.gates and self.gates[a][0] == "NOT":
            return self.gates[a][1][0]
        return self._emit("NOT", a)

    def binary(self, op, a, b):
        if a in ("0", "1") or b in ("0", "1"):
            if b in ("0", "1"):
                a, b = b, a
            if op == "AND":
                return "0" if a == "0" else b
            if op == "OR":
                return "1" if a == "1" else b
            if op == "XOR":
                return b if a == "0" else self.inv(b)
        if isinstance(a, int) and isinstance(b, int):
            if a == b:
                return "0" if op == "XOR" else a
            if b < a:
                a, b = b, a
            if self.gates.get(b) == ("NOT", (a,)):
                return "0" if op == "AND" else "1"
        return self._emit(op, a, b)

    def choose(self, select, yes, no):
        if select == "0" or yes == no:
            return no
        if select == "1":
            return yes
        if (yes, no) == ("1", "0"):
            return select
        if (yes, no) == ("0", "1"):
            return self.inv(select)
        return self._emit("MUX", no, yes, select)

    def select(self, condition, yes, no):
        return tuple(self.choose(condition, a, b) for a, b in zip(yes, no, strict=True))

    def fold(self, op, values):
        return reduce(
            lambda a, b: self.binary(op, a, b),
            values,
            "1" if op == "AND" else "0",
        )

    def equal(self, a, b):
        return self.inv(
            self.fold("OR", (self.binary("XOR", x, y) for x, y in zip(a, b, strict=True)))
        )

    def less(self, a, b, signed):
        less = "0"
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            # A differing more significant bit overrides the previous comparison.
            less = self.choose(
                self.binary("XOR", x, y), x if signed and i == len(a) - 1 else y, less
            )
        return less

    def add(self, a, b, subtract=False):
        out = []
        carry = "1" if subtract else "0"
        for x, y in zip(a, b, strict=True):
            y = self.inv(y) if subtract else y
            xy = self.binary("XOR", x, y)
            out.append(self.binary("XOR", xy, carry))
            carry = self.choose(xy, carry, x)
        return tuple(out)

    def multiply(self, a, b):
        width = len(a)
        if width * len(b) > 262144:
            raise ValueError("reference multiplier is too large")
        value = ("0",) * width
        for i, digit in enumerate(b[:width]):
            if digit != "0":
                partial = tuple(self.binary("AND", x, digit) for x in a[: width - i])
                value = value[:i] + self.add(value[i:], partial)
        return value

    def divmod_constant(self, a, divisor):
        """Unsigned restoring division, keeping one extra bit for the trial remainder."""
        if len(a) * divisor.bit_length() > 65536:
            raise ValueError("reference divider is too large")
        size = divisor.bit_length() + 1
        d = bits(divisor, size)
        r = bits(0, size)
        quotient = []
        for digit in reversed(a):
            trial = (digit,) + r[:-1]
            use = self.inv(self.less(trial, d, False))
            r = self.select(use, self.add(trial, d, subtract=True), trial)
            quotient.append(use)
        return tuple(reversed(quotient)), resize(r, len(a))

    def shift(self, word, amount, right, arithmetic):
        width = len(word)
        pad = word[-1] if right and arithmetic else "0"
        for i, bit in enumerate(amount):
            if bit == "0":
                continue
            step = min(1 << i, width) if i < width.bit_length() else width
            shifted = word[step:] + (pad,) * step if right else ("0",) * step + word[:-step]
            word = self.select(bit, shifted, word)
        return word

    def _canonical(self):
        """Resolve aliases after all writers are known, including child outputs."""
        prior = self.gates
        self.gates, self._sharing = {}, {}
        order = TopologicalSorter({k: args for k, (_, args) in prior.items()})
        resolved = {}
        try:
            for k in order.static_order():
                if k not in prior:
                    resolved[k] = k
                    continue
                op, args = prior[k]
                values = tuple(resolved[x] for x in args)
                if op == "BUF":
                    resolved[k] = values[0]
                elif op == "NOT":
                    resolved[k] = self.inv(values[0])
                elif op == "MUX":
                    resolved[k] = self.choose(values[2], values[1], values[0])
                else:
                    resolved[k] = self.binary(op, *values)
        except CycleError as exc:
            raise ValueError("reference has a combinational cycle") from exc
        return resolved

    def check_unknowns(self, aliases):
        """Independently enumerate small guards on explicit X/Z constants.

        Each bit in a Python integer denotes one input/current-state vector.
        An unbounded or unknown-dependent condition cannot establish safety.
        This check does not use the synthesis guard solver or its decisions.
        """
        if len(self.unknown_checks) > 1024:
            raise ValueError("too many reference X/Z checks")
        for checks, where in self.unknown_checks.items():
            guards = [(aliases.get(k, k), expected) for k, expected in checks]
            if any(k in ("0", "1") and int(k) != expected for k, expected in guards):
                continue
            pending = [k for k, _ in guards]
            live = set()
            sources = set()
            while pending:
                k = pending.pop()
                if k in ("0", "1") or k in live:
                    continue
                live.add(k)
                if k in self.inputs or k in self.flops:
                    sources.add(k)
                elif k in self.gates:
                    pending.extend(self.gates[k][1])
                else:
                    raise ValueError(f"{where}: X/Z guard has an undefined operand")
                if len(sources) > 12 or len(live) > 4096:
                    raise ValueError(f"{where}: reference X/Z guard exceeds enumeration budget")
            mask = (1 << (1 << len(sources))) - 1
            values = {"0": 0, "1": mask}
            for i, key in enumerate(sorted(sources)):
                values[key] = mask // ((1 << (1 << i)) + 1)
            # _canonical emits new equation IDs in topological order.
            for key in sorted(live - sources):
                gate, pins = self.gates[key]
                operands = tuple(values[q] for q in pins)
                if gate == "NOT":
                    val = mask ^ operands[0]
                elif gate == "MUX":
                    no, yes, test = operands
                    val = (no & ~test) | (yes & test)
                elif gate == "AND":
                    val = operands[0] & operands[1]
                elif gate == "XOR":
                    val = operands[0] ^ operands[1]
                elif gate == "OR":
                    val = operands[0] | operands[1]
                else:
                    raise ValueError(f"{where}: unsupported X/Z guard operator")
                values[key] = val
            active = mask
            for key, expected in guards:
                active &= values[key] if expected else ~values[key]
            if active:
                raise ValueError(f"{where}: reachable X/Z value")

    def encode(self):
        """Export only logic and current-state bits reachable from visible outputs."""
        clocks = set()
        for raw_clock, _ in self.flops.values():
            visited = set()
            while raw_clock in self.gates:
                op, args = self.gates[raw_clock]
                if op != "BUF" or raw_clock in visited:
                    raise ValueError("reference requires a primary, ungated clock")
                visited.add(raw_clock)
                raw_clock = args[0]
            if raw_clock not in self.inputs:
                raise ValueError("reference requires a primary clock")
            clocks.add(raw_clock)
        if len(clocks) > 1:
            raise ValueError("reference does not support multiple clocks")
        aliases = self._canonical()
        if self.unknown_checks:
            self.check_unknowns(aliases)
        todo = []
        for port in self.ports.values():
            if port["direction"] == "output":
                port["bits"] = [aliases.get(k, k) for k in port["bits"]]
                todo.extend(port["bits"])
        seen = set()
        cells = {}
        names = {}
        while todo:
            key = todo.pop()
            if key in seen or not isinstance(key, int):
                continue
            seen.add(key)
            if key in clocks:
                raise ValueError("reference clock used as data")
            if key in self.inputs:
                continue
            if key in self.flops:
                _, data = self.flops[key]
                data = aliases.get(data, data)
                names[self.labels[key]] = {"bits": [key]}
                cells[f"q{key}"] = {
                    "type": "$_DFF_P_",
                    "connections": {"C": list(clocks), "D": [data], "Q": [key]},
                }
                todo.append(data)
                continue
            if key not in self.gates:
                raise ValueError(f"undriven reference signal {self.labels.get(key, key)}")
            op, args = self.gates[key]
            pins = {p: [v] for p, v in zip(_PINS[op], args, strict=True)}
            cells[f"g{key}"] = {"type": f"$_{op}_", "connections": {**pins, "Y": [key]}}
            todo.extend(args)
        return {"ports": self.ports, "cells": cells, "netnames": names}
