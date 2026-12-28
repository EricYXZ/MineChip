"""Logical equivalence, physical terminals and routing of display decoder trees."""

from collections import Counter, defaultdict
from copy import deepcopy
from itertools import product
from types import SimpleNamespace

import pytest

from rededa import (
    activity_route,
    checkpoint,
    fabric,
    negotiated,
    optimize,
    panel_distribution as panel,
)


def matrix(count=32):
    """A shared positive mask, a negative rail, then alternating AND and NAND."""
    c = fabric.Circuit({"a": 2, "b": 3, "c": 4, "d": 5}, {"q": 6}, "clk")
    c.gates[7] = fabric.Gate((2, 3))
    c.gates[8] = fabric.Gate((4, 5), True)
    for i in range(count):
        n = 10 + i
        c.gates[n] = fabric.Gate((7, 8, (2, 3, 4, 5, 6)[i % 5]), bool(i % 2))
        c.outputs[f"o{i}"] = n
    c.next = {"q": 10}
    return c


def evaluate(plan, word):
    values = dict(zip(plan.c.sources, word, strict=True))
    stages = [values]
    for row in plan.rows[1:]:
        values = {n: int(all(values[x] for x in g.args)) ^ int(g.inv) for n, g in row.items()}
        stages.append(values)
    return stages


@pytest.mark.parametrize("fanin", [3, 4, 6])
def test_shared_collector_preserves_inversion_and_interfaces(fanin):
    base = matrix()
    frozen = deepcopy(base)
    result = panel.share_decoders(base, fanin)
    assert base == frozen
    assert result.outputs == base.outputs and result.next == base.next
    assert result.decoder_stats["shared"] >= 1
    assert result.gates[8].inv
    assert max(len(g.args) for g in result.gates.values()) <= fanin
    ready = set(result.sources)
    for k, g in result.gates.items():
        assert set(g.args) <= ready and k not in ready
        ready.add(k)
    old, new = fabric.plan(base), fabric.plan(result)
    assert sum(len(g.args) for g in result.gates.values()) < sum(
        len(g.args) for g in base.gates.values()
    )
    for word in product(range(2), repeat=5):
        assert evaluate(old, word)[-1] == evaluate(new, word)[-1]


def test_clones_are_local_to_a_stage_and_safe_for_activity_and_checkpoints():
    c = matrix(59)
    original = negotiated.pad(fabric.plan(c), 1)
    fingerprint = checkpoint.fingerprint(original)
    mapped = panel.distribute(original, limit=5)
    assert original.c is mapped.c
    assert original.depth == mapped.depth
    assert fingerprint == checkpoint.fingerprint(original) != checkpoint.fingerprint(mapped)
    assert checkpoint.fingerprint(panel.distribute(original, limit=5)) == checkpoint.fingerprint(
        mapped
    )
    assert original.rows[0] == mapped.rows[0] and original.rows[-1] == mapped.rows[-1]
    assert mapped.distribution["initial_peak"] == 59
    assert mapped.distribution["final_peak"] <= 5
    assert set(mapped.copies).isdisjoint({x for row in original.rows for x in row})
    changes = activity_route.profile(c, 8)
    assert set(mapped.copies.values()) <= changes.keys()
    for stage in range(2, len(mapped.rows)):
        loads = Counter(x for g in mapped.rows[stage].values() for x in g.args)
        assert max(loads.values(), default=0) <= 5
    for word in product(range(2), repeat=5):
        a = evaluate(original, word)
        b = evaluate(mapped, word)
        for old, new in zip(a, b, strict=True):
            for key, value in new.items():
                assert old[mapped.copies.get(key, key)] == value


def test_seed_tracks_follow_actual_bank_endpoints_and_keep_external_terminals():
    keys = [(i, 45) for i in range(5)]
    sources = defaultdict(list)
    sinks = defaultdict(list)
    for a, b in zip(keys, keys[1:]):
        sources[b].append(a)
        sinks[a].append(b)
    p = SimpleNamespace(
        keys=keys,
        sources=sources,
        sinks=sinks,
        plan=SimpleNamespace(depth=4),
        fixed={keys[0]: 9, keys[-1]: 17},
        left={keys[0]: 2, keys[-1]: 18},
    )
    seed = {**dict.fromkeys(keys, -1), **p.fixed}
    assert list(panel.bank_seed(p, seed).values()) == [9, 6, 13, 14, 17]
    assert seed[keys[1]] == -1


def test_large_panel_auto_grid_charges_only_local_loads():
    c = matrix(259)
    c.state.update({f"spare{i}": 1000 + i for i in range(615)})
    p = fabric.plan(c)
    # Independent blank banks raise the design above the deep scheduling threshold.
    p = negotiated.pad(p, 2)
    assert sum(map(len, p.rows)) >= 1000
    square = next(optimize.grids(p, optimize.Options(lamp_panel="16x16", cts="htree")))
    assert square[0] < 259 and square[2] >= 16
    assert square[1] >= 4 * ((616 + square[2] - 1) // square[2])
    assert next(optimize.grids(p, optimize.Options(lamp_panel="8x16")))[0] >= 259


@pytest.mark.parametrize("limit", [0, -2, 3, True, 8.0])
def test_invalid_distribution_budget(limit):
    with pytest.raises(ValueError, match="four"):
        panel.distribute(fabric.plan(matrix()), limit=limit)


def test_no_gate_with_negative_polarity_is_absorbed():
    base = matrix()
    base.gates[7] = fabric.Gate((2, 3), True)
    new = panel.share_decoders(base, 6)
    assert new.gates[7] == base.gates[7] and new.gates[8] == base.gates[8]
    with pytest.raises(ValueError, match="fan-in"):
        panel.share_decoders(base, 1)
    with pytest.raises(ValueError, match="threshold"):
        panel.share_decoders(base, 6, minimum=True)


def test_affinity_preserves_pixel_and_address_columns_and_shortens_feedback():
    from rededa import pixel_panel, program_bus

    address = [f"pc{i}" for i in range(6)]
    data = [f"rom_data[{i}]" for i in range(32)]
    names = [f"q{i}" for i in range(330)] + address
    c = fabric.Circuit(
        {"start": 500, **{s: 501 + j for j, s in enumerate(data)}},
        {n: j + 2 for j, n in enumerate(names)},
        "clk",
    )
    c.outputs = {f"led[{j}]": c.state[q] for j, q in enumerate(names[:256])}
    c = program_bus.bind(c, dict(data=data, projected_address=address, words=[0] * 64, socket=True))
    pairs = [(f"q{256 + i}", f"q{329 - i}") for i in range(26)]
    c.next = {**c.state, **{x: c.state[y] for x, y in pairs}}
    order = pixel_panel.bank_order(c, names, 18, "16x16")
    saved = order[:]
    assigned = panel.bank_affinity(c, order, 18, 128, 120)
    assert set(assigned) == set(order) and order == saved
    locked = {*address, *names[:256]}
    assert all(assigned[i] == name for i, name in enumerate(order) if name in locked)
    assert assigned == panel.bank_affinity(c, order, 18, 128, 120)

    def distance(values):
        coords = {
            name: (round(124 * (j % 18) / 17), round(118 * (j // 18) / 18))
            for j, name in enumerate(values)
        }
        return sum(abs(coords[x][i] - coords[y][i]) for x, y in pairs for i in (0, 1))

    assert distance(assigned) < distance(order)
    with pytest.raises(ValueError, match="does not fit"):
        panel.bank_affinity(c, order, 18, 10, 120)
