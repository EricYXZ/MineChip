"""End-to-end differential checks for the native, signed-DAG selection pass."""

from __future__ import annotations

import copy
import random
import shutil
from pathlib import Path

import pytest

from rededa import fabric, rtl, selection

ROOT = Path(__file__).resolve().parents[1]


def _compare(g, c, fanin=6, *, exhaustive=True):
    """Independently simulate both representations with parallel boolean lanes."""
    assert list(c.inputs) == list(g.inputs)
    assert list(c.state) == list(g.state_bits)
    assert list(c.outputs) == list(g.outputs)
    assert list(c.next) == list(g.next_bits)
    assert c.clock == g.clock
    assert not set(c.next.values()).intersection(c.outputs.values())
    assert len(set(c.next.values())) == len(c.next)
    pins = list(g.inputs) + list(g.state_bits)
    width = 1 << len(pins) if exhaustive else 512
    full = (1 << width) - 1
    rng = random.Random(0xCEA)
    values = {}
    for i, name in enumerate(pins):
        if exhaustive:
            # Set bit j iff bit i of assignment j is high.
            if width <= 8:
                value = sum(((j >> i) & 1) << j for j in range(width))
            elif i < 3:
                value = int.from_bytes(
                    bytes([(0xAA, 0xCC, 0xF0)[i]]) * (width // 8), "little"
                )
            else:
                run = 1 << (i - 3)
                value = int.from_bytes(
                    (bytes(run) + b"\xff" * run) * (width // (16 * run)), "little"
                )
        else:
            value = rng.getrandbits(width)
        values[name] = value
    rtl_vals = {1: full}

    def lit(v):
        return rtl_vals[abs(v)] ^ (full if v < 0 else 0)

    for i, (op, ins) in g.nodes.items():
        if op == "TRUE":
            continue
        if op == "IN":
            rtl_vals[i] = values[ins[0]]
        elif op == "OR":
            word = 0
            for v in ins:
                word |= lit(v)
            rtl_vals[i] = word
        else:
            assert op == "XOR"
            rtl_vals[i] = lit(ins[0]) ^ lit(ins[1])
    circuit = {v: values[k] for table in (c.inputs, c.state) for k, v in table.items()}
    circuit.update({v: full if t else 0 for v, t in c.ties.items()})
    assert len(circuit) == len(c.sources)
    for node, gate in c.gates.items():
        assert node not in circuit
        assert 1 <= len(gate.args) <= fanin
        val = full
        for v in gate.args:
            assert v >= 0 and v in circuit
            val &= circuit[v]
        circuit[node] = (full ^ val) if gate.inv else val
    for source, mapped in ((g.outputs, c.outputs), (g.next_bits, c.next)):
        for k, v in source.items():
            assert circuit[mapped[k]] == lit(v), k
    assert fabric.plan(c).depth >= 0


def _random_graph(seed, n=6, states=2, operations=38):
    r = random.Random(seed)
    g = rtl.Graph()
    g.inputs = {k: g.make("IN", k) for k in (f"x{i}" for i in range(n))}
    if states:
        g.clock = "clock_pin"
        g.state_bits = {
            k: g.make("IN", k) for k in (f"u.q[{i}]" for i in range(states))
        }
    pool = [*g.inputs.values(), *g.state_bits.values(), 1]

    def pick():
        return r.choice(pool) * r.choice((-1, 1))

    for _ in range(operations):
        op = r.choice(("AND", "OR", "XOR", "XOR"))
        arity = 2 if op == "XOR" else r.randint(2, 5)
        pool.append(g.make(op, *(pick() for _ in range(arity))))
    g.outputs = {f"z{i}": x for i, x in enumerate([*pool[-4:], pick(), 1, -1])}
    g.next_bits = {name: pick() for name in g.state_bits}
    return g


@pytest.mark.parametrize("seed", range(12))
def test_random_signed_dags_with_state(seed):
    g = _random_graph(seed, states=seed % 4)
    previous = copy.deepcopy(vars(g))
    fanin = (2, 3, 6, 8)[seed % 4]
    batch = selection.candidates(g, fanin)
    assert 1 <= len(batch) <= 5
    for mode, c in batch.items():
        assert mode in selection.MODES
        _compare(g, c, fanin)
        assert selection.cover(g, mode, fanin) == c
    assert vars(g) == previous


@pytest.mark.parametrize(
    "name",
    ["full_adder", "add2", "add4", "alu", "mux8", "compare4", "decode3x8", "prefix8"],
)
def test_same_pdk_benchmark_functions(name):
    from benchmarks.mapping.run import CASES

    g = rtl.read_design(CASES[name], name, adder="auto")
    choices = selection.candidates(g)
    assert len(choices) == 5
    for c in choices.values():
        _compare(g, c)
    if name in ("add2", "add4"):
        assert len(choices["select-parity"].gates) < len(
            fabric.cover(g, "parity").gates
        )
    if name == "compare4":
        assert len(choices["select-exclusive"].gates) < len(
            fabric.cover(g, "sop").gates
        )
    if name == "mux8":
        assert len(choices["select-kernel-care"].gates) < len(
            fabric.cover(g, "cut4d").gates
        )
    if name == "prefix8":

        def loads(c):
            return sum(map(len, fabric.plan(c).rows[1:]))

        assert loads(choices["select-cut"]) < loads(fabric.cover(g, "cut3"))


@pytest.mark.parametrize("width,adder", [(32, "ripple"), (64, "prefix")])
def test_wide_arithmetic_is_local(tmp_path, width, adder):
    source = tmp_path / "arithmetic.sv"
    source.write_text(
        f"""module arithmetic(input logic [{width - 1}:0] a,b,
                          input logic sub, output logic [{width}:0] value);
       assign value = a + (b ^ {{{width}{{sub}}}}) + sub;
    endmodule""",
        encoding="ascii",
    )
    g = rtl.read_design(source, "arithmetic", adder=adder)
    assert selection._lanes(g) is None
    for c in selection.candidates(g).values():
        _compare(g, c, exhaustive=False)


def test_preserves_dead_state_and_independent_matching_egress():
    g = rtl.Graph()
    g.inputs = {"a": g.make("IN", "a"), "unused": g.make("IN", "unused")}
    g.state_bits = {name: g.make("IN", name) for name in ("q0", "q1", "q2", "q3")}
    g.clock = "t"
    a = g.inputs["a"]
    q = g.state_bits["q0"]
    x = g.make("OR", g.make("AND", a, q), g.make("AND", a, -q))
    g.next_bits = {"q0": x, "q1": a, "q2": a, "q3": 1}
    g.outputs = {"data": a, "alt": x, "high": 1, "low": -1, "q": q}
    for c in selection.candidates(g).values():
        _compare(g, c)


def test_preconditioned_parity_and_height_preserve_signs():
    # Subtraction changes both propagate phase and the majority orientation.
    g = rtl.Graph()
    g.inputs = {k: g.make("IN", k) for k in ("x", "y", "borrow", "swap")}
    a, b, c, sel = g.inputs.values()
    p = g.make("XOR", -a, b)
    carry = g.make("OR", g.make("AND", -a, b), g.make("AND", p, -c))
    sum_bit = g.make("XOR", p, -c)
    other = g.make("XOR", -a, c)
    f = g.make("OR", g.make("AND", sel, -p), g.make("AND", -sel, other))
    g.outputs = {"r": sum_bit, "k": carry, "exclusive": -f, "a": a}
    for mode in (
        "select-outer",
        "select-guard",
        "select-unate",
        "select-kernel-care",
        "select-dual",
    ):
        _compare(g, selection.cover(g, mode))


@pytest.mark.parametrize("objective", ["balanced", "speed", "compact", "quiet"])
def test_budget_and_reproducible_order(objective):
    g = rtl.read_design(ROOT / "examples" / "alu.sv", "alu")
    all_candidates = selection.candidates(g, objective=objective)
    short = selection.candidates(g, limit=2, objective=objective)
    assert short == dict(list(all_candidates.items())[:2])
    assert selection.cover(g, objective=objective) == next(iter(short.values()))
    prices = [selection.estimate(c, objective) for c in all_candidates.values()]
    assert prices == sorted(prices)


def test_no_arbitrary_fallbacks():
    g = rtl.Graph()
    g.inputs = {"a": g.make("IN", "a")}
    g.outputs = {"q": -g.inputs["a"]}
    for k in (1, 9, True):
        with pytest.raises(ValueError, match="fanin"):
            selection.candidates(g, k)
    with pytest.raises(ValueError, match="limit"):
        selection.candidates(g, limit=0)
    with pytest.raises(ValueError, match="unknown objective"):
        selection.candidates(g, objective="wrong")
    with pytest.raises(ValueError, match="unknown selection"):
        selection.cover(g, "unregistered")
    with pytest.raises(ValueError, match="output implied"):
        selection.cover(g, "select-exclusive")
    assert len(selection.candidates(g)) == 1


def test_escaped_user_port_cannot_shadow_d_pin_during_cut_mapping():
    g = rtl.Graph()
    g.inputs = {"a": g.make("IN", "a")}
    g.state_bits = {"q": g.make("IN", "q")}
    g.clock = "tick"
    g.outputs = {"$D.q": g.state_bits["q"]}
    g.next_bits = {"q": -g.inputs["a"]}
    _compare(g, selection.cover(g, "select-cut"))


def test_single_deep_cone_uses_a_bounded_stack():
    g = rtl.Graph()
    g.inputs = {f"p{i}": g.make("IN", f"p{i}") for i in range(640)}
    pins = list(g.inputs.values())
    g.outputs = {"carry_in_to_msb": g.add(pins[:320], pins[320:])[-1]}
    for c in selection.candidates(g, limit=2).values():
        _compare(g, c, exhaustive=False)


def test_unknown_gate_rejected_before_truth_hashing():
    g = rtl.Graph()
    g.inputs = {"a": g.make("IN", "a")}
    g.outputs = {"y": g.make("unsupported", g.inputs["a"])}
    with pytest.raises(ValueError, match="signed OR/XOR"):
        selection.candidates(g)


def _equations(c):
    """Translate cells for a pre-layout logic proof, with explicit 0/1 drivers."""

    def ports(mapping):
        return {name: v + 1 for name, v in mapping.items()}

    nodes = {v + 1: ("IN", ()) for v in c.inputs.values()}
    nodes.update({v + 1: ("STATE", ()) for v in c.state.values()})
    nodes.update(
        {v + 1: ("TRUE" if truth else "FALSE", ()) for v, truth in c.ties.items()}
    )
    for v, gate in c.gates.items():
        op = "NOT" if gate.kind == "INV" else gate.kind
        nodes[v + 1] = (op, tuple(pin + 1 for pin in gate.args))
    return {
        "nodes": nodes,
        "inputs": ports(c.inputs),
        "outputs": ports(c.outputs),
        "clock": c.clock,
        "state": ports(c.state),
        "next": ports(c.next),
    }


@pytest.mark.skipif(not shutil.which("yosys"), reason="requires independent Yosys gold")
def test_serv_counter_all_state_and_output_bits_against_independent_rtl(tmp_path):
    pytest.importorskip("z3")
    from examples.board import generate as board
    from rededa import formal

    paths = board.sources()
    g = rtl.read_design(paths, "serv_counter")
    choices = selection.candidates(g)
    assert len(g.state_bits) == 200 and len(g.outputs) == 9
    for c in choices.values():
        _compare(g, c, exhaustive=False)
    c = next(iter(choices.values()))
    result = formal.prove(paths, "serv_counter", _equations(c), tmp_path)
    assert result["status"] == "PROVED", result
    assert result["checked_bits"] == 209


def test_selection_archive_native_replay_and_physical_proofs():
    pytest.importorskip("z3")
    from benchmarks.selection import run

    meta = run.verify()
    assert len(meta["cases"]) == 8
    assert all(
        c["trials"] == {"weave": 30, "abc-simple": 30, "abc-binary": 12}
        for c in meta["cases"].values()
    )
    assert meta["comparison"]["abc-best"]["ratio_geomean"]["score"] < 1
