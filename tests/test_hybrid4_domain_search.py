"""All structure tests use anonymous gate semantics and arbitrarily named endpoints."""

from dataclasses import replace
from itertools import product

import pytest

from rededa import gold
from tools.hybrid4 import domain_search_graph as dg, domain_search_regions as ds
from tools.hybrid4 import domain_search_verify as check, domain_search_cost as pricing
from tools.hybrid4 import domain_search_masks as masks


class Builder:
    def __init__(self):
        self.n = 1
        self.inputs = {}
        self.q = {}
        self.d = {}
        self.gates = []
        self.out = []

    def port(self, n=1, state=False):
        result = []
        for _ in range(n):
            self.n += 1
            (self.q if state else self.inputs)[f"anonymous_{self.n}"] = self.n
            result.append(self.n)
        return tuple(result)

    def primitive(self, op, *args):
        self.n += 1
        self.gates.append((self.n, op, tuple(args)))
        return self.n

    def mux(self, s, yes, no):
        return self.primitive("MUX", no, yes, s)

    def word(self, wires, values, enable):
        for q, v in zip(wires, values, strict=True):
            self.d[q] = self.mux(enable, v, q)

    def read(self):
        ref = gold.Reference(
            inputs=self.inputs,
            outputs={f"wire_{i}": q for i, q in enumerate(self.out)},
            state=self.q,
            next_state={k: self.d[v] for k, v in self.q.items()},
            clock="edge",
            gates=self.gates,
            source_digest="",
            tool="fixture",
            alias_matches={},
        )
        ref = dg.renumber(ref)
        graph = dg.anonymous(ref)
        check.validate(graph, ref, trials=8)
        return graph, ref


def _store(*, n=4, masked=False, split=False, corrupt=False, guard=False):
    b = Builder()
    source = b.port(4)
    enabled, byte = b.port(2)
    r = b.port(2)
    w = b.port(2) if split else r
    rows = [b.port(4, state=True) for _ in range(n)]

    def select(address, row):
        return b.primitive(
            "AND", *(x if row >> i & 1 else b.primitive("NOT", x) for i, x in enumerate(address))
        )

    bus = ["x"] * 4
    for row, q in enumerate(rows):
        active = select(r, row)
        bus = [
            b.mux(active, q[1] if corrupt and row == 2 and j == 0 else q[j], old)
            for j, old in enumerate(bus)
        ]
    data = [b.mux(byte, d, v) for d, v in zip(source, bus, strict=True)] if masked else source
    for row, q in enumerate(rows):
        b.word(q, data, b.primitive("AND", enabled, select(w, row)))
    if guard:
        invalid = select(r, n)
        bus = [b.mux(invalid, "0", v) for v in bus]
    b.out = bus
    return b.read()


def test_anonymous_array_recovers_real_reads_and_all_undef_occurrences():
    g, ref = _store()
    (store,) = dg.storage(g)
    (port,) = store.ports
    assert (store.width, store.depth) == (4, 4) and len(g.unknown) == 4
    assert dg.cubes(g, port.controls)["uncovered"] == 0
    assert dg.masked_missing(g, port, dg.cubes(g, port.controls))
    assert check.rename(ref, g)["graph_sha256"] == g.digest()
    remapped = replace(ref, state={k: v for k, v in reversed(list(ref.state.items()))})
    other = dg.anonymous(remapped)
    assert dg.storage(other)[0].width == 4
    module = {
        "cells": {
            i: {"type": "$_DFF_P_", "connections": {"Q": [q]}}
            for i, q in enumerate(ref.state.values())
        }
    }
    assert dg.renumber(dg.independent_order(remapped, module)) == ref
    assert dg.storage(_store(corrupt=True)[0])[0].ports == ()


def test_incomplete_address_space_requires_proved_suppression():
    for guard in (False, True):
        g, _ = _store(n=3, guard=guard)
        (port,) = dg.storage(g)[0].ports
        decoded = dg.cubes(g, port.controls)
        assert decoded["uncovered"] == 1
        assert dg.masked_missing(g, port, decoded) is guard


def test_mask_move_requires_same_old_word_for_every_disabled_write():
    for independent in (False, True):
        g, _ = _store(masked=True, split=independent)
        (store,) = dg.storage(g)
        assert len(ds.write_masks(g, store, tuple(range(4)))) == int(not independent)
        atoms, entries = ds.anchors(g)
        assert entries[0]["read_ports"][0]["same_write_address"] != independent
        assert atoms[0].kind == "array" and len(atoms[0].storage) == 4
        moved = masks.audit(g, atoms, entries, _prices())
        assert len(moved) == int(not independent)
        if moved:
            assert moved[0]["d_endpoints"] == 16 and moved[0]["moved_lanes"] == [0]
            assert not moved[0]["externally_used_intermediate"]


def _ripple(n, invert=False, leak=False):
    b = Builder()
    a, y = b.port(n), b.port(n)
    carry = "1" if invert else "0"
    for i, (x, z) in enumerate(zip(a, y, strict=True)):
        ybit = b.primitive("NOT", z) if invert else z
        p = b.primitive("XOR", x, ybit)
        value = b.primitive("XOR", p, carry) if i else b.primitive("NOT", p) if invert else p
        b.out.append(value)
        if i + 1 < n:
            carry = b.mux(p, carry, x)
            if leak and i == 2:
                b.out.append(carry)
    return b.read()[0]


@pytest.mark.parametrize("subtract", [True, False])
def test_propagate_mux_carry_partial_tail_and_unexported_taps(subtract):
    for n in (8, 11):
        g = _ripple(n, subtract)
        (found,) = dg.carry_runs(g)
        assert found.mode == ("subtract" if subtract else "add")
        assert len(found.sum) == n
        atoms, entries = ds.anchors(g)
        assert len(atoms) == 1 and entries[0]["tail"] == n % 4
        cut = ds.boundary(g, atoms)
        assert len(cut["adc"]) == 2 and len(cut["dac"]) == 4
        assert not cut["unexported_bits"]
    leaked = _ripple(8, subtract, True)
    assert ds.boundary(leaked, ds.anchors(leaked)[0])["unexported_bits"]


def _cascade(*, tap=False):
    b = Builder()
    ena, enb, sel = b.port(3)
    data, immediate = b.port(4), b.port(4)
    q, r = b.port(4, True), b.port(4, True)
    b.word(q, data, ena)
    mux = [b.mux(sel, a, k) for a, k in zip(q, immediate, strict=True)]
    b.word(r, mux, enb)
    b.out = [*r, *([q[0]] if tap else [])]
    return b.read()[0]


def _prices():
    rows = {
        key: dict(calls=v, blocks=v / 2)
        for key, v in (("dac", 60), ("adc", 200), ("mux", 31), ("selector", 300), ("sample", 75))
    }
    return dict(local=rows, complete_boards={}, conversion_rt={"adc": 26, "dac": 7})


def test_consumer_bundle_reuse_and_single_bit_escape_charge_whole_adc():
    for leak in (False, True):
        g = _cascade(tap=leak)
        atoms, entries = ds.discover(g)
        ids = next(ids for ids in ds.alternatives(atoms) if len(ids) == 3 and 0 in ids and 1 in ids)
        result = pricing.cost(g, atoms, entries, _prices(), ids)
        assert result["operations"] == {"register": 2, "mux": 1}
        assert result["typed_q"]["dac"] == 2 and result["typed_q"]["adc"] == 1 + int(leak)
        assert result["independent_q"]["adc"] == 2
        assert result["decision"] == "DEFER" and not result["emits_physical_changes"]
        assert len(result["interfaces"]["internal"]) == 2
        assert len(result["interfaces"]["across_components"]) == 2
        prices = _prices()
        prices["corridor"] = dict(span=96, saved_per_lane=dict(calls=100, blocks=400))
        target = pricing.cost(g, atoms, entries, prices, ids)["typed_q"]["corridor_sensitivity"]
        assert target["channels"] == 2 and target["minimum_even_span"] > 96
        assert not target["positive_at_reference"]


def test_constant_and_nonmatching_packets_are_not_free_reinterpretations():
    g = _cascade()
    atoms, _ = ds.anchors(g)
    producer, consumer = atoms
    q = producer.storage[0]
    reversed_input = replace(consumer, inputs=(tuple(reversed(q)),))
    cut = ds.boundary(g, (producer, reversed_input))
    assert tuple(reversed(q)) in cut["dac"] and q in cut["adc"]
    with pytest.raises(ValueError, match="overlap"):
        ds.boundary(g, (producer, producer))


def test_exact_signed_cubes_reconstruct_every_address_without_numeric_or_name_rules():
    g, _ = _store(split=True)
    (bank,) = dg.storage(g)
    for controls in (bank.enables, bank.ports[0].controls):
        dec = dg.cubes(g, controls)
        for a, b in product((False, True), repeat=2):
            condition = {p: 1 for p in (*g.state, *g.inputs, *g.unknown)}
            condition.update(dict(zip(dec["address"], [a, b], strict=True)))
            state = check.evaluate(g, condition, 1)
            actual = [check._value(v, state, 1) for v in controls]
            assert actual == [int(code == a + 2 * b) for code in dec["codes"]]


def test_closed_array_to_sum_to_register_cancels_only_four_complete_channels():
    b = Builder()
    words = [b.port(8, True) for _ in range(4)]
    destination = b.port(8, True)
    d, immediate = b.port(8), b.port(8)
    address = b.port(2)
    we, capture = b.port(2)
    bus = ["x"] * 8
    for i, q in enumerate(words):
        match = b.primitive(
            "AND", *(x if i >> j & 1 else b.primitive("NOT", x) for j, x in enumerate(address))
        )
        b.word(q, d, b.primitive("AND", we, match))
        bus = [b.mux(match, bit, old) for bit, old in zip(q, bus, strict=True)]
    total = []
    carry = "0"
    for i, (x, y) in enumerate(zip(bus, immediate, strict=True)):
        p = b.primitive("XOR", x, y)
        total.append(p if i == 0 else b.primitive("XOR", carry, p))
        if i < 7:
            carry = b.mux(p, carry, x)
    b.word(destination, total, capture)
    b.out = list(destination)
    g, reference = b.read()
    atoms, entries = ds.discover(g)
    assert {e["kind"] for e in entries} == {"register", "array", "carry"}
    ids = tuple(range(len(entries)))
    assert ids in ds.alternatives(atoms)
    chosen = [atoms[i] for i in ids]
    edges = ds.boundary(g, chosen)
    assert len(edges["dac"]) == 4
    assert len(edges["adc"]) == 2
    assert len(edges["q_monitor_only"]) == 8
    assert len(edges["across_components"]) == 4
    assert not edges["unexported_bits"]
    check.rename(reference, g)


def _qualified(*, crossed=False):
    b = Builder()
    rows = [b.port(4, True) for _ in range(4)]
    data, other = b.port(4), b.port(4)
    ra, external = b.port(2), b.port(2)
    override, mask, global_enable = b.port(3)
    wa = tuple(b.mux(override, external[i], ra[1 - i if crossed else i]) for i in range(2))

    def decode(addr, r):
        return b.primitive(
            "AND", *(v if r >> i & 1 else b.primitive("NOT", v) for i, v in enumerate(addr))
        )

    bus = ["x"] * 4
    for r, row in enumerate(rows):
        selected = decode(ra, r)
        bus = [b.mux(selected, bit, old) for bit, old in zip(row, bus, strict=True)]
    merged = []
    for d, ext, prior in zip(data, other, bus, strict=True):
        local = b.primitive(
            "OR", b.primitive("AND", mask, d), b.primitive("AND", b.primitive("NOT", mask), prior)
        )
        merged.append(b.mux(override, ext, local))
    for r, row in enumerate(rows):
        rw = decode(wa, r)
        for q, d in zip(row, merged, strict=True):
            b.d[q] = b.mux(global_enable, b.mux(rw, d, q), q)
    b.out = bus
    return b.read()


def test_multi_level_hold_and_factored_mask_have_no_hidden_read_assumption():
    for crossed in (False, True):
        g, _ = _qualified(crossed=crossed)
        a, e = ds.anchors(g)
        assert e[0]["depth"] == 4 and e[0]["hold_muxes"] == 32
        assert all(len(x) == 2 for x in e[0]["write_qualifiers"])
        moves = masks.audit(g, a, e, _prices())
        assert len(moves) == int(not crossed)
        if not crossed:
            assert moves[0]["new_qualifier_functions"] == 1
            assert moves[0]["payload_muxes"] == 1 and moves[0]["subsumed_functions"] == 16
            assert moves[0]["binary_override_alternative"]["additional_converters"] == 0


def test_real_shared_add_subtract_keeps_every_independent_boolean_observation():
    b = Builder()
    a, y = b.port(8), b.port(8)
    (select,) = b.port()
    propagated = []

    def build(invert):
        outputs = []
        carry = "1" if invert else "0"
        for i, (x, z) in enumerate(zip(a, y, strict=True)):
            ybit = b.primitive("NOT", z) if invert else z
            p = b.primitive("XOR", x, ybit)
            if not invert:
                propagated.append(p)
            outputs.append(
                b.primitive("XOR", p, carry) if i else b.primitive("NOT", p) if invert else p
            )
            if i + 1 < 8:
                carry = b.mux(p, carry, x)
        return outputs

    plus = build(False)
    minus = build(True)
    b.out = [b.mux(select, v, u) for u, v in zip(plus, minus, strict=True)] + propagated
    g, _ = b.read()
    atoms, entries = ds.anchors(g)
    (joint,) = [a for a in atoms if a.kind == "addsub"]
    info = entries[joint.anchor]
    assert info["retained_kinds"] == {"XOR": 8} and info["retained_carries"] == 0
    ports = ds.boundary(g, [joint])
    assert len(ports["adc"]) == 2 and len(ports["dac"]) == 4
    assert not ports["unexported_bits"]


def test_conditional_sharing_budget_cannot_substitute_fake_state_outputs():
    from tools.hybrid4 import domain_search_footprint as geometry, retained_lvs, retained_macro

    e = retained_lvs.Array(retained_macro.build())
    raw = geometry.partition(e)
    assert sum(raw["counts"].values()) == raw["blocks"]
    target = geometry.budget(raw, 32, 4, 13222, 8, 73.5)
    assert target["ideal_shared_controls"] == 8586
    assert target["residual_before_distribution"] == 4636
    assert target["residual_after_observer_adc"] == -68
    with pytest.raises(ValueError, match="partial write"):
        geometry.budget(raw, 32, 5, 999, 8, 73.5)
