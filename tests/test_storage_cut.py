"""Arbitrary-state checks for the 1R1W partition before physical proof."""

from copy import copy
import random

import pytest

from examples.picorv32 import firmware, simulate
from rededa.pnr import near_rom
from rededa.synth import storage_cut


@pytest.fixture(scope="module")
def parts():
    g = near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP, adder="auto")
    count = len(g.nodes)
    p = storage_cut.split(g, toggles=False)
    assert len(g.nodes) == count
    return g, p


def test_all_arrays_and_ports_survive_the_cut(parts):
    g, p = parts
    assert {b.name: (len(b.rows), b.width, len(b.we)) for b in p.banks} == {
        "cpu.cpuregs": (31, 32, 1), "ram": (8, 32, 4)
    }
    assert len(p.main.state_bits) == 531 and len(p.ingress.inputs) == 234
    assert p.state_order == tuple(g.state_bits)
    assert len(p.ingress.outputs) == 85
    assert len(p.main.program_rom["words"]) == 64
    other = copy(g)
    other.next_bits = dict(g.next_bits)
    other.next_bits["ram[0][0]"] = g.next_bits["ram[0][1]"]
    assert all(b.name != "ram" for b in storage_cut.arrays(other))


def test_excitation_is_synthesized_from_the_update_equation(parts):
    g, _ = parts
    p = storage_cut.split(g)
    assert p.toggles == ("cursor[0]",)
    assert len(p.main.state_bits) == 530
    assert storage_cut.sense("cursor[0]") in p.main.inputs
    assert storage_cut.enable("cursor[0]") in p.ingress.outputs
    for q in (0, 1):
        for run in (0, 1):
            assert q ^ (q | run) == (1 - q) & run


def test_reconnected_arbitrary_memory_transitions(parts):
    """Exercise arbitrary Q, strobes, read-during-write and 32 free firmware pins."""
    g, cut = parts
    count = 2048
    rng = random.Random(477)
    full = (1 << count) - 1
    pi = {k: rng.getrandbits(count) for k in (*g.inputs, *g.state_bits)}
    # Concentrate a subset on short byte addresses and valid stores.
    focus = (1 << (count // 2)) - 1
    for i in range(5, 32):
        pi[f"cpu.mem_addr[{i}]"] &= ~focus
    pi["cpu.mem_addr[8]"] |= focus
    for k in ("reset", "stall", "cpu.mem_instr"):
        pi[k] &= ~focus
    for k in ("started", "cpu.mem_valid"):
        pi[k] |= focus

    def evaluate(graph):
        values = {v: pi[name] for name, v in {**graph.inputs, **graph.state_bits}.items()}
        values[1] = full

        def value(v):
            return values[abs(v)] ^ (full if v < 0 else 0)

        for n, (op, args) in graph.nodes.items():
            if op == "XOR":
                values[n] = value(args[0]) ^ value(args[1])
            elif op == "OR":
                values[n] = 0
                for v in args:
                    values[n] |= value(v)
        return {k: value(v) for k, v in {**graph.next_bits, **graph.outputs}.items()}

    reference = evaluate(g)
    pins = evaluate(cut.ingress)
    actual = {}
    for b in cut.banks:
        def at(port, bit):
            return pins[b.pin(f"{port}[{bit}]" if len(getattr(b, port)) > 1 else port)]

        def selected(port, row):
            valid = full
            for bit in range(len(getattr(b, port))):
                valid &= at(port, bit) ^ (0 if row & (1 << bit) else full)
            return valid

        for k in b.outputs():
            pi[k] = 0
        for row, cells in zip(b.rows, b.cells, strict=True):
            read, write = (selected(port, row) for port in ("raddr", "waddr"))
            for bit, name in enumerate(cells):
                gate = write & at("we", bit // (b.width // len(b.we)))
                pi[b.pin(f"dout[{bit}]")] |= read & pi[name]
                actual[name] = (pi[name] & ~gate) | (at("din", bit) & gate)
    actual.update(evaluate(cut.main))
    assert actual == reference
