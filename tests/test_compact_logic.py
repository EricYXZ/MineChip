"""Check compact mapping against all assignments of small RTL graphs."""

from collections import Counter
from copy import deepcopy
from random import Random

import pytest

from rededa import fabric, rtl
from rededa.frontend.logic import Logic
from rededa.synth import compact_logic


def _inputs(n):
    g = rtl.Graph()
    g.inputs = {k: g.make("IN", k) for k in (f"pin[{j}]" for j in range(n))}
    return g, tuple(g.inputs.values())


def _check(g, c, fanin):
    """Two independent bit-parallel evaluators, with every PI/Q vector represented."""
    pins = [*g.inputs.values(), *g.state_bits.values()]
    assert len(pins) <= 14
    full = (1 << (1 << len(pins))) - 1
    words = {p: full // ((1 << (1 << j)) + 1) for j, p in enumerate(pins)}
    rtl_values = {1: full, **words}

    def signed(v):
        return rtl_values[abs(v)] ^ (full if v < 0 else 0)

    for n, (kind, args) in g.nodes.items():
        if kind == "OR":
            value = 0
            for x in args:
                value |= signed(x)
            rtl_values[n] = value
        elif kind == "XOR":
            rtl_values[n] = signed(args[0]) ^ signed(args[1])

    assert c.inputs == g.inputs and c.state == g.state_bits and c.clock == g.clock
    assert len(set(c.next.values())) == len(g.next_bits)
    assert set(c.next.values()).isdisjoint(c.outputs.values())
    values = {**words, **{x: full if b else 0 for x, b in c.ties.items()}}
    for node, gate in c.gates.items():
        assert node not in values and 1 <= len(gate.args) <= fanin
        value = full
        for x in gate.args:
            assert x >= 0 and x in values
            value &= values[x]
        values[node] = full ^ value if gate.inv else value
    for expected, actual in ((g.outputs, c.outputs), (g.next_bits, c.next)):
        assert list(actual) == list(expected)
        assert all(values[actual[k]] == signed(v) for k, v in expected.items())
    for source, contacts in c.boundary_nodes.items():
        assert contacts
        assert all(values[x] in (signed(source), signed(-source)) for x in contacts)


@pytest.mark.parametrize("style,fanin", [("ripple", 2), ("prefix", 3), ("kogge-stone", 6)])
def test_all_signed_arithmetic_cases_and_carry_in(style, fanin):
    g, pins = _inputs(13)
    a, b, cin = pins[:6], pins[6:12], pins[-1]
    logic = Logic(g, style)
    bits = (
        *logic.add(a, b, cin=cin),
        *logic.add(a, b, sub=True),
        logic.less(a, b),
        logic.less(a, b, signed=True),
        logic.equal(a, b),
    )
    g.outputs = {f"out[{i}]": v for i, v in enumerate(bits)}
    _check(g, fabric.cover(g, "compact", fanin), fanin)


def test_six_bit_rom_includes_defaults_and_both_polarities():
    g, address = _inputs(6)
    words = [
        g.make("AND", *(x if code >> i & 1 else -x for i, x in enumerate(address)))
        for code in range(64)
    ]
    dense = g.make("OR", *words[11:])
    g.outputs = {
        "dense": dense,
        "inverse": -dense,
        "sparse": g.make("OR", *words[:11]),
        "all": g.make("OR", *words),
        "irregular": g.make("OR", *words[2:58:5]),
    }
    c = compact_logic.cover(g)
    _check(g, c, 6)
    assert len(c.gates) < len(fabric.cover(g, "parity").gates) // 2


@pytest.mark.parametrize("inverted", [False, True])
def test_predecode_preserves_the_zero_address_and_mixed_polarities(inverted):
    g, pins = _inputs(10)
    a, b, select, permit = pins[:3], pins[3:6], pins[6], pins[7]
    logic = Logic(g, "auto")
    index = logic.choose(-select if inverted else select, a, (-b[0], b[1], -b[2]))
    disabled = g.make("OR", -permit, -g.make("OR", *a))
    for code in range(8):

        def mismatch(bits):
            return g.make("OR", *(-x if code >> j & 1 else x for j, x in enumerate(bits)))

        read = mismatch(index)
        write = g.make("OR", disabled, mismatch(a))
        # A common mux and a nonzero guard are both heavily shared. Address
        # zero must still be suppressed when the explicit write test fails.
        for j, pin in enumerate(pins):
            g.outputs[f"r{code}.{j}"] = g.make("AND", -read, pin)
            g.outputs[f"w{code}.{j}"] = g.make("AND", -write, pin)
    _check(g, compact_logic.cover(g), 6)


def test_signed_mux_tree_and_shared_register_egress_are_replayable():
    g, pins = _inputs(9)
    g.clock = "rising"
    g.state_bits = {name: g.make("IN", name) for name in ("unit.x", "unit.y", "unit.z")}
    value = next(iter(g.state_bits.values()))
    logic = Logic(g, "auto")
    for i in range(4):
        value = logic.mux(pins[2 * i], -pins[2 * i + 1], value)
    g.net_names = {"bus": value, "unit.bus": value}
    g.next_bits = dict.fromkeys(g.state_bits, value)
    g.outputs = {"pin": value, "flip": -value, "tie": -1, **g.state_bits}
    before = deepcopy(vars(g))
    first = compact_logic.cover(g)
    _check(g, first, 6)
    assert len(first.boundary_nodes[abs(value)]) == 2
    assert first.as_dict() == compact_logic.cover(g).as_dict()
    assert vars(g) == before


def test_random_boolean_dags_preserve_the_full_interface():
    for fanin in range(2, 9):
        rng = Random(453 + fanin)
        g, pins = _inputs(6)
        pool = [1, *pins]
        for _ in range(64):
            op = rng.choice(("AND", "OR", "XOR"))
            count = 2 if op == "XOR" else rng.randrange(2, 9)
            args = [rng.choice(pool) * rng.choice((-1, 1)) for _ in range(count)]
            pool.append(g.make(op, *args))
        g.outputs = {f"q{i}": v for i, v in enumerate(pool[-14:])}
        _check(g, compact_logic.cover(g, fanin), fanin)


@pytest.mark.parametrize("fanin", [True, 1, 3.5, 9])
def test_fanin_must_match_the_weave_process(fanin):
    with pytest.raises(ValueError, match="fanin"):
        compact_logic.cover(rtl.Graph(), fanin)


def test_no_guessing_when_an_unsupported_gate_is_seen():
    g, pins = _inputs(2)
    g.outputs = {"invalid": g.make("unsupported", *pins)}
    with pytest.raises(ValueError, match="unsupported"):
        compact_logic.cover(g)


def test_pico_is_shallower_and_the_hierarchy_cut_contains_only_cpu_inputs():
    from examples.picorv32.simulate import graph

    g = graph()
    base = fabric.cover(g, "parity")
    c = compact_logic.cover(g)
    assert c.inputs == base.inputs and c.state == base.state
    assert c.outputs == base.outputs and list(c.next) == list(base.next)
    assert len(c.gates) < 0.9 * len(base.gates)
    assert sum(len(s.args) for s in c.gates.values()) < sum(
        len(s.args) for s in base.gates.values()
    )
    old, new = fabric.plan(base), fabric.plan(c)
    assert new.depth * 2 <= old.depth
    assert sum(map(len, new.rows)) < 0.65 * sum(map(len, old.rows))
    registers = [v for k, v in c.state.items() if k.startswith("cpu.cpuregs[")]
    assert len(registers) == 31 * 32
    assert all(len(new.uses[x]) == 2 for x in registers)
    assert max(new.level[n] for x in registers for n in new.uses[x]) <= 6

    ports = {"cpu.resetn", "cpu.mem_ready", *(f"cpu.mem_rdata[{x}]" for x in range(32))}
    boundary = {
        physical: port for port in ports for physical in c.boundary_nodes[abs(g.net_names[port])]
    }
    cpu = {k: v for k, v in c.state.items() if k.startswith("cpu.")}
    todo = [c.next[k] for k in cpu]
    seen, hits = set(), Counter()
    allowed = set(cpu.values()) | set(c.ties)
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        if n in boundary:
            hits[boundary[n]] += 1
        elif n in c.gates:
            todo.extend(c.gates[n].args)
        else:
            assert n in allowed
    assert set(hits) == ports
