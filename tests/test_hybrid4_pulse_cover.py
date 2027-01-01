"""Nested aperture cuts must work with arbitrary state and observable branches."""

from dataclasses import replace
from itertools import product
from random import Random

import pytest

from rededa.verify import gold
from tools.hybrid4 import domain_search_graph as graph, domain_search_verify as evaluate
from tools.hybrid4 import pulse_cover as cover, pulse_cover_proof as proof, pulse_cover_trial as trial


def example(n=8, *, op="MUX", invert=0):
    pins = {"write": 2, "run": 3, "incoming": 4}
    qs = {str(i): 5+i for i in range(n)}
    gates, outputs, next_state = [], {}, {}
    for i, (name, q) in enumerate(qs.items()):
        j = 10 + n + i*5
        gates.append((j, "MUX", (q, 4, 2)))
        if invert:
            gates.append((j+1, "NOT", (j,)))
        args = (j+invert, 4, 3) if op == "MUX" else (j+invert, 3)
        gates.append((j+2, op, args))
        if invert:
            gates.append((j+3, "NOT", (j+2,)))
        next_state[name] = j+2+invert
        if i == 0:
            outputs["tap"] = j
    return gold.Reference(inputs=pins, state=qs, outputs=outputs, next_state=next_state,
                          clock="clock", gates=gates, tool="unit", alias_matches={}, source_digest="")


@pytest.mark.parametrize("op,invert", tuple(product(("MUX", "AND", "OR"), (0, 1))))
def test_nested_shared_hold_opens_only_when_required(tmp_path, op, invert):
    g = graph.anonymous(graph.renumber(example(op=op, invert=invert)))
    assert not cover.choices(g, g.state, depth=1)
    choices, = cover.cover(cover.choices(g, g.state))
    assert len(choices) == 8 and len({c.condition for c in choices}) == 1
    assert all(len(c.path) == 2 and len(c.condition) == 2 for c in choices)
    result = proof.prove(g, [choices], tmp_path / "proof")
    assert result["total"] == 9 + 4*8 and result["free"] == 11
    assert result["proofs"]["masked"]["status"] == "COUNTEREXAMPLE"
    assert result == proof.prove(g, [choices], tmp_path / "proof", replay=True)
    # An output tap sharing a removed MUX remains a live original gate.
    account = cover.footprint(g, [choices])
    assert account["retained"] == 1 and account["removed"] == 15


def test_full_strips_are_disjoint_and_do_not_depend_on_input_ids():
    src = example(17)
    count = len(src.inputs) + len(src.state) + len(src.gates)
    order = list(range(14, 14+count))
    Random(89).shuffle(order)
    g = graph.anonymous(graph.renumber(src))
    h = graph.anonymous(graph.renumber(graph.renumber(src, order)))
    assert g.digest() == h.digest()
    options = cover.choices(g, g.state)
    assert options == cover.choices(h, h.state)
    assert trial.price(g, options) == trial.price(h, options)
    selected = cover.cover(options)
    assert len(selected) == 2 and len({c.site for strip in selected for c in strip}) == 16
    assert not cover.cover(options[:7])
    with pytest.raises(ValueError, match="ambiguous"):
        cover.cover([*options, options[0]])
    with pytest.raises(ValueError, match="overlapping"):
        cover.footprint(g, selected + selected)


def test_contradictory_controls_and_unrelated_captures_are_not_usable():
    src = example()
    g = graph.anonymous(graph.renumber(src))
    assert cover._normal(g, (2, -2), 4) == ()
    assert cover._normal(g, (2, 3, 4), 2) == ()
    assert cover._normal(g, (-1,), 3) == ()
    with pytest.raises(ValueError):
        cover.choices(g, [g.inputs[0]])
    with pytest.raises(ValueError):
        cover.choices(g, [g.state[0]]*2)
    with pytest.raises(ValueError):
        cover.cover([], width=0)


def test_unknown_sources_are_not_frozen_or_tied_together():
    raw = example(8)
    raw = replace(raw, outputs={**raw.outputs, "first": "x", "second": "z"})
    g = graph.anonymous(graph.renumber(raw))
    assert len(g.unknown) == 2 and len(proof._free(g)) == 13
    inputs = dict.fromkeys((*g.state, *g.inputs, *g.unknown), 0)
    inputs[max(g.unknown)] = 1
    out = evaluate.evaluate(g, inputs, 1)
    assert [out[q] for q in g.outputs[-2:]] == [0, 1]
