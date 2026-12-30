"""Rigid boundary exchanges preserve phase, peripheral pins and complete words."""

from __future__ import annotations

from collections import defaultdict
from types import SimpleNamespace

import pytest

from rededa.pnr import gated_word, mesh_registers
from rededa.synth.word_gate import anchors


def _crossed(prefix="cell"):
    # Two crossed free bytes, one byte with just one write-port producer,
    # and a row of singles with several different reasons to remain fixed.
    labels = [f"{prefix}_{i}" for i in range(32)]
    sites = {k: (8 * (i % 8), 8 + 24 * (i // 8)) for i, k in enumerate(labels)}
    state = {k: i + 1 for i, k in enumerate(labels)}
    direct = {k: i + 101 for i, k in enumerate(labels)}
    strips = {201 + i: tuple(labels[8*i:8*i+8]) for i in range(3)}
    c = SimpleNamespace(
        state=state, next=direct, word_strips=strips,
        write_enable={k: tap for tap, names in strips.items() for k in names},
        ingress=SimpleNamespace(inputs={labels[19]: 700}),
        program={"address": [labels[26]]},
        outputs={"visible": state[labels[27]], "alias": direct[labels[31]]},
        partition=SimpleNamespace(main=SimpleNamespace(fixed_registers=(labels[30],))),
    )
    plan = SimpleNamespace(c=c, end=lambda k: 2 if k == labels[28] else 4)
    left, fixed = {}, {}
    sources, sinks = defaultdict(list), defaultdict(list)

    def pin(key, x, z):
        left[key], fixed[key] = (z // 2, x // 2) if key[0] % 2 else (x // 2, z // 2)

    def wire(source, sink):
        sources[sink].append(source)
        sinks[source].append(sink)

    for i, name in enumerate(labels):
        x, z = sites[name]
        q, d = (0, state[name]), (plan.end(name), direct[name])
        pin(q, x + 4, z)
        pin(d, x, z)
        # Every immovable slot would also prefer to move. One invalidated
        # mask, strip or return grade will therefore change this optimum.
        other = (i ^ 8) if i < 16 else (i ^ 1)
        u, v = sites[labels[other]]
        launch, turn, read = (0, 301 + i), (1, 401 + i), (6, 501 + i)
        pin(launch, u, v + 6)
        pin(read, u + 4, v + 6)
        wire(launch, turn)
        wire(turn, d)
        wire(q, read)
    for name, tap in anchors(c).items():
        x, z = sites[name]
        pin((plan.end(name), tap), x + 4, z + 4)
    keys = sorted(set(sources) | set(sinks) | set(fixed))
    return SimpleNamespace(
        plan=plan, grid=(40, 52), sites=sites, lower_pins={labels[29]: (44, 80)},
        keys=keys, table={k: i for i, k in enumerate(keys)}, left=left, fixed=fixed,
        sources=sources, sinks=sinks,
    )


def test_exchange_eliminates_free_cones_and_preserves_every_external_boundary():
    p = _crossed()
    c = p.plan.c
    before = p.sites.copy()
    names = list(c.state)
    primary = {k: (p.left[k], p.fixed[k]) for k in p.fixed if k[1] >= 301}
    assert mesh_registers.optimize(p) == 18
    assert set(before.values()) == set(p.sites.values())
    for i, name in enumerate(names):
        target = (i ^ 8) if i < 16 else (i ^ 1) if i in (24, 25) else i
        assert p.sites[name] == before[names[target]]
        x, z = p.sites[name]
        q, d = (0, c.state[name]), (p.plan.end(name), c.next[name])
        assert (p.left[q], p.fixed[q]) == (x // 2 + 2, z // 2)
        assert (p.left[d], p.fixed[d]) == (x // 2, z // 2)
    for name, tap in anchors(c).items():
        key = p.plan.end(name), tap
        x, z = p.sites[name]
        assert (p.left[key], p.fixed[key]) == (x // 2 + 2, z // 2 + 2)
    assert all((p.left[k], p.fixed[k]) == xy for k, xy in primary.items())
    gated_word.validate(c, p.sites)
    assert mesh_registers.optimize(p) == 0


def test_exchange_is_name_invariant_and_rejects_a_detached_d_contact():
    a, b = _crossed(), _crossed("renamed")
    assert mesh_registers.optimize(a) == mesh_registers.optimize(b) > 0
    assert (a.left, a.fixed, list(a.sites.values())) == (b.left, b.fixed, list(b.sites.values()))
    broken = _crossed()
    broken.left[4, 101] += 1
    before = broken.sites.copy()
    with pytest.raises(ValueError, match="routed landing"):
        mesh_registers.optimize(broken)
    assert before == broken.sites


def test_no_eligible_swap_does_not_rewrite_anchors():
    p = _crossed()
    p.lower_pins = p.sites.copy()
    before = p.sites, p.left, p.fixed
    assert mesh_registers.optimize(p) == 0
    assert all(a is b for a, b in zip(before, (p.sites, p.left, p.fixed), strict=True))
    assert mesh_registers.optimize(SimpleNamespace(sites={})) == 0


def test_elevated_launch_above_read_pin_cannot_be_swapped_with_base_q():
    p = _crossed()
    first, second = list(p.plan.c.state)[24:26]
    node = p.plan.c.state[first]
    p.plan.state_layers = {node: 2}
    p.left[2, node] = p.left.pop((0, node))
    p.fixed[2, node] = p.fixed.pop((0, node))
    read = (0, 1000)
    p.left[read], p.fixed[read] = p.left[2, node], p.fixed[2, node]
    clear = mesh_registers._clear_contacts(p, [(first,), (second,)])
    assert clear.tolist() == [[True, True], [False, True]]
    p.fixed[read] += 1
    assert mesh_registers._clear_contacts(p, [(first,), (second,)]).all()
    p.fixed[read] = p.fixed[0, p.plan.c.state[second]]
    p.left[read] = p.left[0, p.plan.c.state[second]]
    with pytest.raises(ValueError, match="overlaps a fixed contact"):
        mesh_registers._clear_contacts(p, [(first,), (second,)])
