"""Estimate stable-value switching on a technology-mapped Boolean network.

Evaluate parallel input and state scenarios with integer bit sets. The only
inputs to this cost estimate are the mapped logic and its declared boundaries.
It is independent of placement, device delays and any measured traces.
"""

from __future__ import annotations

from collections import Counter
from random import Random

from ..synth import storage_cut


def _evaluate(c, values):
    """Gates in the mapped netlist are already in topological order."""
    for node, gate in c.gates.items():
        product = _ALL
        for pin in gate.args:
            product &= values[pin]
        values[node] = _ALL ^ product if gate.inv else product


def _decode(bits):
    """Return only addresses observed by at least one parallel scenario."""
    selected = {0: _ALL}
    for i, bit in enumerate(bits):
        rows = {}
        for code, group in selected.items():
            if low := group & ~bit:
                rows[code] = low
            if high := group & bit:
                rows[code | (1 << i)] = high
        selected = rows
    return selected


def _table(program, pins, values):
    bus = tuple(program["data"].values())
    data = [0] * len(bus)
    words = program["words"]
    for address, selected in _decode(pins[key] for key in program["address"]).items():
        if address < len(words):
            word = words[address]
            for i in range(len(bus)):
                if (word >> i) & 1:
                    data[i] |= selected
    values.update(zip(bus, data, strict=True))


class _Bank:
    """Read the current word before applying the masked write for the next edge."""

    def __init__(self, bank, c, initial):
        ports = iter(c.ingress.outputs[name] for name in bank.inputs())
        self.read, self.write, self.enable, self.data = (
            tuple(next(ports) for _ in group)
            for group in (bank.raddr, bank.waddr, bank.we, bank.din)
        )
        self.outputs = [c.read_pins[name] for name in bank.outputs()]
        self.rows = {index: [initial(name) for name in cells]
                     for index, cells in zip(bank.rows, bank.cells, strict=True)}

    def step(self, values, driver):
        data = [0] * len(self.outputs)
        for row, group in _decode(driver[n] for n in self.read).items():
            if row in self.rows:
                for i, bit in enumerate(self.rows[row]):
                    data[i] |= bit & group
        values.update(zip(self.outputs, data, strict=True))
        width = len(self.data) // len(self.enable)
        for row, group in _decode(driver[n] for n in self.write).items():
            if row in self.rows:
                word = self.rows[row]
                for i, node in enumerate(self.data):
                    active = group & driver[self.enable[i // width]]
                    word[i] = (word[i] & ~active) | (driver[node] & active)


_SAMPLES = 128
_ALL = (1 << _SAMPLES) - 1


def estimate(c, *, cycles=32):
    """Return the estimated fraction of cycles that change each node's value.

    Use three populations for synchronous logic. Half the lanes start from
    the declared reset state with parked external inputs. One quarter also
    samples other initial states, and one quarter exercises the input pins.
    A combinational netlist receives changing stimuli on every lane.
    """
    if type(cycles) is not int or cycles < 1:
        raise ValueError("switching estimate needs a positive cycle count")
    partition = getattr(c, "partition", None)
    main = getattr(partition, "main", c)
    preset = getattr(main, "initial_state", None) or {}
    program = getattr(c, "program", None)
    random = Random(0)
    quarter = (1 << (_SAMPLES // 4)) - 1
    stimulus = quarter if c.state or partition else _ALL

    def initial(name):
        default = _ALL if preset.get(name, 0) else 0
        return default ^ ((random.getrandbits(_SAMPLES) & quarter) << (_SAMPLES // 4))

    state = {name: initial(name) for name in c.state}
    banks = [_Bank(bank, c, initial) for bank in getattr(partition, "banks", ())]
    toggles = {name: initial(name) for name in getattr(partition, "toggles", ())}
    enable = getattr(c, "write_enable", {})
    previous = None
    counts = Counter()
    for _ in range(cycles + 1):
        pins = {name: random.getrandbits(_SAMPLES) & stimulus for name in c.inputs}
        pins.update(state)
        pins.update(toggles)
        values = {node: _ALL * int(bit) for node, bit in c.ties.items()}
        values.update((node, pins[name]) for name, node in c.inputs.items())
        values.update((node, state[name]) for name, node in c.state.items())
        if program:
            _table(program, pins, values)
        if banks or toggles:
            driver = {node: pins[name] for name, node in c.ingress.inputs.items()}
            driver.update((node, _ALL * int(bit)) for node, bit in c.ingress.ties.items())
            _evaluate(c.ingress, driver)
            for bank in banks:
                bank.step(values, driver)
            for name, bit in toggles.items():
                tap = storage_cut.sense(name)
                if tap in c.read_pins:
                    values[c.read_pins[tap]] = bit
                toggles[name] = bit ^ driver[c.ingress.outputs[storage_cut.enable(name)]]
        _evaluate(c, values)
        if previous is not None:
            for node, value in values.items():
                counts[node] += (value ^ previous[node]).bit_count()
        previous = values
        for name, node in c.next.items():
            bit = values[node]
            if name in enable:
                active = values[enable[name]]
                bit = (state[name] & ~active) | (bit & active)
            state[name] = bit
    return {node: total / (_SAMPLES * cycles) for node, total in counts.items()}
