"""Distributed schedules keep every physical landing and only real sources."""

from collections import Counter, defaultdict
from types import SimpleNamespace

import pytest

from rededa.pnr import clustered, gated_word, mesh_route, negotiated, weave3
from rededa.synth import fabric


def _words(prefix):
    groups, strips, heights, state, uses = {}, {}, {}, {}, {}
    for group, (width, h, fanout) in enumerate((
        (8, 4, 24), (16, 10, 12), (16, 10, 3), (16, 10, 7),
        (16, 20, 4), (16, 20, 1), (8, 30, 2)
    )):
        label = f"{prefix}{group}"
        keys = tuple(f"{label}[{i}]" for i in range(width))
        groups[label] = keys
        for i in range(0, width, 8):
            strips[1000 + len(strips)] = keys[i:i + 8]
        for k in keys:
            state[k] = len(state) + 10
            uses[state[k]] = list(range(fanout))
            heights[k] = h
    names = list(groups.values())
    c = SimpleNamespace(
        word_strips=strips, state=state,
        write_enable={k: tap for tap, row in strips.items() for k in row},
        ingress=SimpleNamespace(inputs={names[1][7]: 0}),
        partition=SimpleNamespace(main=SimpleNamespace(fixed_registers=())),
    )
    return c, groups, heights, uses


def test_a_whole_busy_word_can_lift_once_but_cannot_drag_a_memory_port_with_it():
    for prefix in ("wide", "anonymous"):
        c, groups, heights, uses = _words(prefix)
        result = gated_word.balance_strips(c, groups, heights, uses)
        observed = [{result[k] for k in names} for names in groups.values()]
        assert observed == [{4}, {10}, {10}, {20}, {30}, {20}, {30}]
        assert Counter(result.values()) == {4: 8, 10: 32, 20: 32, 30: 24}
        assert all(result[k] >= h for k, h in heights.items())
        assert all(len({result[k] for k in row}) == 1 for row in c.word_strips.values())
        heights[list(groups.values())[3][0]] += 2
        with pytest.raises(ValueError, match="connected write bundle"):
            gated_word.balance_strips(c, groups, heights, uses)


def test_private_d_contact_is_not_duplicated_to_cross_padding():
    c = fabric.Circuit({}, {"a": 2, "b": 3}, "clk",
                       gates={4: fabric.Gate((2,)), 5: fabric.Gate((3,), True)},
                       outputs={}, next={"a": 4, "b": 5})
    c.tiered_mesh = True
    logical = fabric.Plan(c, [{} for _ in range(11)], {2: 0, 3: 0, 4: 2, 5: 3},
                          defaultdict(list, {2: [4], 3: [5]}), banked=True, compact=True,
                          returns={"a": 4})
    plan = negotiated.prepare_plan(clustered.landings(logical), 1)
    assert [i for i, row in enumerate(plan.rows) if 4 in row] == [6]
    assert [i for i, row in enumerate(plan.rows) if 5 in row] == [4, 12]
    parents = mesh_route.predecessors(plan)
    assert parents[6, 4] == ((0, 2),)
    assert parents[4, 5] == ((0, 3),)
    assert parents[12, 5] == ((4, 5),)
    assert not any(plan.rows[i] for i in (1, 2, 3, 5, 7, 8, 9, 10, 11))


def test_buried_clock_clearance_is_not_charged_twice_on_long_mesh_intervals():
    p = SimpleNamespace(c=SimpleNamespace(tiered_mesh=True), direct_schedule=True,
                        depth=34, returns={"a": 6, "b": 12, "c": 22})
    assert clustered.clearances(p) == {6: 4, 12: 0, 22: 0}
    p.direct_schedule = False
    assert clustered.clearances(p) == {6: 4, 12: 4, 22: 4}
    p.returns["b"] = 13
    with pytest.raises(ValueError, match="clock heights"):
        clustered.clearances(p)


def test_standalone_bank_branches_at_the_real_loads_without_cloning_control_rows():
    states = {f"bit[{i}]": 10 + i for i in range(24)}
    inputs = {"enable": 2}
    gates = {100 + i: fabric.Gate((2, node), True) for i, node in enumerate(states.values())}
    c = fabric.Circuit(inputs, states, "clk", gates=gates,
                       outputs={"visible": 10}, next={k: 100 + i for i, k in enumerate(states)})
    plan = weave3.schedule(c)
    plan.folded = True
    physical = negotiated.prepare_plan(plan)
    assert physical.direct_schedule and physical.distribution["copies"] == 0
    assert all((0, 2) in parents for (d, n), parents in mesh_route.predecessors(physical).items()
               if n in gates and physical.level[n] == d)
    assert sum(2 in row for row in physical.rows) == 1
    assert sum(len(row) for row in physical.rows) <= len(c.sources) + len(gates) + len(c.next)
    assert all(n in physical.rows[physical.end(k)] for k, n in c.next.items())
