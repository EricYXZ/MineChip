"""Joint relay movement, interior bank contacts and folded-grid compaction."""

from __future__ import annotations

from itertools import pairwise, product
from types import SimpleNamespace

import pytest

from rededa.pnr import checkpoint, compact_route, negotiated
from rededa.synth import fabric, refine


@pytest.fixture(scope="module")
def router_dir(tmp_path_factory):
    """Share a single compilation of the native helper on source-only installs."""
    return tmp_path_factory.mktemp("compact-route")


def _replay(plan, grid, sites, keys, *, panel=None):
    raw = dict(binding=checkpoint.fingerprint(plan), sites=sites, keys=keys)
    return negotiated.Packed(plan, *grid, checkpoint=raw, padding=0, lamp_panel=panel)


def _chain(inversions=()):
    """A legal chain with a rectangular detour, all interior lanes on a plateau."""
    circuit = fabric.Circuit({}, {"q": 2}, "clk", next={"q": 8})
    rows = [{2: None}]
    for d in range(1, 7):
        gate = fabric.Gate((d + 1,), d in inversions)
        circuit.gates[d + 2] = gate
        rows.append({d + 2: gate})
    plan = fabric.Plan(circuit, rows, {}, {}, compact=True)
    lanes = [0, 5, 4, 5, 4, 5, 0]
    keys = [[0, 2, 0, 2, 0]]
    for d in range(1, 7):
        sign = (1 if lanes[d - 1] == 0 else -1) if d in inversions else 0
        keys.append([d, d + 2, lanes[d], lanes[d - 1] + sign, sign])
    return _replay(plan, (6, 5, 1), {"q": (0, 0)}, keys)


def _wire(pack):
    length = 0
    for k, s in pack.spans.items():
        for part, nets in enumerate((pack.sources[k], pack.sinks[k])):
            if not part and not k[0]:
                continue
            pts = [s.launch, *(pack.coord[v] for v in nets)]
            if part and k in pack.left:
                pts.append(pack.left[k])
            length += max(pts) - min(pts)
    return length


@pytest.mark.parametrize("inversions", [(), (2,), (1, 2, 4, 5)])
def test_joint_relay_pass_agrees_with_exhaustive_small_grid(router_dir, inversions):
    p = _chain(inversions)
    before = checkpoint.encode(p, "parity", "compact", 0)
    q = compact_route.polish(p, directory=router_dir, rounds=1)
    assert checkpoint.encode(p, "parity", "compact", 0) == before
    q.validate()

    def best_length(lanes):
        # Adjacent wire contacts define both ends of each folded rail.
        # An inverter must take a step away from its input before driving.
        length = abs(lanes[1] - 2)
        for d in range(1, 7):
            a, b = lanes[d - 1], lanes[d + 1]
            length += abs(a - b) + (2 if d in inversions and a == b else 0)
        return length

    grid = [range(6), range(5), range(6), range(5), range(6)]
    exact = min(best_length((0, *lanes, 0, 0)) for lanes in product(*grid))
    assert _wire(q) == exact < _wire(p)
    assert {k[0] for k in q.turn} == set(inversions)
    assert all(
        (s.launch - q.coord[u]) * s.step > 0
        for k, s in q.spans.items()
        if s.step
        for u in q.sources[k]
    )


def _tiered():
    # Direct Q/D routes in an over-spaced bank. The front twelve columns
    # also host two switch pins outside the register columns.
    state = {f"r{i}": i + 2 for i in range(36)}
    c = fabric.Circuit({"a": 38, "b": 39}, state, "clk", next=state.copy())
    c.outputs = {f"led[{i}]": i + 2 for i in range(24)}
    ends = {k: 4 for k, n in state.items() if n < 14}
    rows = [dict.fromkeys(c.sources)]
    for d in range(1, 9):
        rows.append({n: fabric.Gate((n,)) for k, n in state.items() if d <= ends.get(k, 8)})
    plan = fabric.Plan(c, rows, {}, {}, compact=True, returns=ends)
    sites = {name: (16 * (i % 12), 20 * (i // 12)) for i, name in enumerate(state)}
    keys = []
    for d, row in enumerate(rows):
        for n in row:
            if n in c.inputs.values():
                keys.append([0, n, 8 + n - 38, 5 - 2 * (n - 38), 0])
                continue
            x, z = sites[f"r{n - 2}"]
            x, z = x // 2, z // 2
            lane = x + 2 * (d == 1) if d % 2 else z
            seam = z if d % 2 else x + 2 * (d < 3)
            keys.append([d, n, lane, seam, 0])
    return _replay(plan, (96, 32, 12), sites, keys, panel="4x6")


def test_compaction_preserves_bank_pitch_pin_escape_and_local_returns(router_dir):
    p = _tiered()
    original = checkpoint.encode(p, "parity", "compact", 0)
    q = compact_route.squeeze(p, directory=router_dir)
    assert original == checkpoint.encode(p, "parity", "compact", 0)
    assert all(a < b for a, b in zip(q.grid, p.grid))
    xs, zs = (sorted({xy[a] for xy in q.sites.values()}) for a in (0, 1))
    assert min(b - a for a, b in pairwise(xs)) >= 8
    assert min(b - a for a, b in pairwise(zs)) >= 6
    for name, (x, z) in q.sites.items():
        a = (0, q.plan.c.state[name])
        b = (q.plan.end(name), q.plan.c.next[name])
        assert q.fixed[a] == q.fixed[b] == z // 2
        assert q.left[a] == q.left[b] + 2 == x // 2 + 2
    sw = [(q.left[0, n], q.fixed[0, n]) for n in q.plan.c.inputs.values()]
    assert sw[0][0] >= sw[1][0] + 2 and 8 <= sw[0][1] < sw[1][1]
    assert all(2 * x not in xs and 2 * x - 2 not in xs and 2 * z not in zs for x, z in sw)
    raw = checkpoint.encode(q, "parity", "compact", 0)
    restored = negotiated.Packed(q.plan, *raw["grid"], checkpoint=raw, padding=0, lamp_panel="4x6")
    assert restored.coord == q.coord and restored.spans == q.spans
    assert restored.fixed == q.fixed and restored.left == q.left


def test_hotspot_growth_avoids_qd_tile_and_is_local():
    p = SimpleNamespace(grid=(42, 40), coord={(1, 4): 10}, sites={"q": (20, 0)})
    hits = [((1, 4), (1, 5), 0)] * 120
    m = compact_route._growth(p, 0, hits, 5)
    assert m[12] - m[10] == 2 and m[0:5] == list(range(5))
    assert m[-1] == 49 and all(a < b for a, b in pairwise(m))
    assert compact_route._growth(p, 1, hits, 5) == list(range(40))


def test_compact_pass_preserves_grid_bindings_and_legacy_format():
    p = _tiered()
    old = refine.Pass(*p.grid, 17, 3)
    assert len(refine.encode(p, old).splitlines()[0].split()) == 14
    same = refine.Pass(*p.grid, 17, 3, escape=0, relay_radius=4, preserve_launch=True)
    before = p.sites.copy(), p.left.copy(), p.fixed.copy()
    refine.rescale(p, same)
    assert (p.sites, p.left, p.fixed) == before
    assert refine.encode(p, same).splitlines()[0].split()[-2:] == [b"4", b"1"]
    with pytest.raises(ValueError, match="unchanged grid"):
        refine.rescale(p, refine.Pass(120, 42, 17, 3, relay_radius=4, preserve_launch=True))
    with pytest.raises(ValueError, match="positive relay"):
        refine.Pass(*p.grid, 17, 3, preserve_launch=True)
    with pytest.raises(ValueError, match="relay radius"):
        refine.Pass(*p.grid, 17, 3, relay_radius=-1)


def test_budget_is_conserved_and_early_return_survives_negotiation(router_dir):
    for iters in (1, 24, 25, 108, 109, 110, 459, 500, 2010):
        steps = list(compact_route._passes(iters))
        assert sum(s[1] for s in steps) == iters
        assert all(s[1] > 0 for s in steps)
    p = _tiered()
    with pytest.raises(ValueError, match="iterations"):
        compact_route.route(p, 0, directory=router_dir)
    compact_route.route(p, 42, directory=router_dir)
    assert p.history[0]["operation"] == "compact"
    assert sum(s["rounds"] for s in p.history) <= 42
    assert not p.collisions
    p.validate()
    assert (4, 2) in p.fixed and (8, 2) not in p.fixed


def test_directed_cut_matches_enumeration_and_supports_hard_64_bit_edges(router_dir):
    import random

    rng = random.Random(79)
    n = 5
    source, sink = n, n + 1
    for case in range(8):
        edges = [(source, 0, -1), (4, sink, -1), (source, sink, 2**33)]
        edges += [(rng.randrange(n + 2), rng.randrange(n + 2), rng.randrange(8)) for _ in range(20)]
        if case % 2:
            edges += [(0, 2, -1), (3, 4, -1)]
        feasible = []
        for chosen in product((False, True), repeat=n):
            v = (*chosen, True, False)
            crossing = [c for a, b, c in edges if v[a] and not v[b]]
            if -1 not in crossing:
                feasible.append((sum(crossing), chosen))
        optimum = min(cost for cost, _ in feasible)
        cost, selected = refine.min_cut(n, iter(edges), directory=router_dir)
        assert cost == optimum and (cost, tuple(selected)) in feasible
        # Residual reachability gives the smallest of the tied source sets.
        assert selected == [all(x[j] for v, x in feasible if v == optimum) for j in range(n)]
    with pytest.raises(negotiated.Congested, match="hard"):
        refine.min_cut(1, [(1, 0, -1), (0, 2, -1)], directory=router_dir)
    for invalid in ([(0, 3, 1)], [(0, 1, -2)], [(0, 1, True)], [(1, 2, 2**63 - 1)]):
        with pytest.raises(ValueError):
            refine.min_cut(1, invalid, directory=router_dir)


def test_shrink_releases_only_soft_contacts_and_stops_at_a_hard_margin(router_dir):
    order = compact_route._Order()
    indices = [order.var(x) for x in range(7)]
    for i, j in pairwise(indices):
        order.gap(i, j, soft=i in (1, 4))
    # All hard separations must survive. Each candidate crossing can
    # collapse once, even if more lanes were requested.
    cut = order.cut(7, 2, router_dir)
    assert cut == [0, 1, 1, 2, 3, 3, 4]
    assert order.fit(7, remove=5, directory=router_dir) == (5, cut)
    assert order.fit(7) == (7, list(range(7)))


def test_axis_witness_round_trip_and_speculative_shrink(router_dir):
    p = _tiered()
    original = checkpoint.encode(p, "parity", "compact", 0)
    for ax in range(2):
        order, variables, left, anchors = compact_route.axis_order(p, ax)
        assert all(order.original[v] - order.original[u] >= d for u, v, d, _ in order.edges)
        q = compact_route.apply_axis(p, ax, variables, left, anchors, order.original)
        assert checkpoint.encode(q, "parity", "compact", 0) == original
    q = compact_route.contract(p, 12, directory=router_dir, remove=(14, 4))
    assert q.history[-1]["operation"] == "mincut" and q.history[-1]["accepted"]
    assert q.grid[0] * q.grid[1] < p.grid[0] * p.grid[1]
    assert _wire(q) <= _wire(p)
    assert checkpoint.encode(p, "parity", "compact", 0) == original
    q.validate()


def test_congested_cut_keeps_the_previous_legal_route(monkeypatch, router_dir):
    p = _tiered()
    original = checkpoint.encode(p, "parity", "compact", 0)

    def fail(trial, directory, steps, **kw):
        assert trial.grid != p.grid and steps[0].preserve_launch
        trial.collisions = 10000
        trial.length = 123

    monkeypatch.setattr(refine, "compact", fail)
    q = compact_route.contract(p, 15, directory=router_dir)
    assert q.history[-1]["reason"] == "residual congestion"
    assert checkpoint.encode(q, "parity", "compact", 0) == original
    assert checkpoint.encode(p, "parity", "compact", 0) == original


def test_refine_resize_keeps_local_d_coordinates_and_clock_pitch():
    p = _tiered()
    refine.rescale(p, refine.Pass(70, 19, 17, 2))
    rows = sorted({z for x, z in p.sites.values()})
    assert all(b - a >= 6 for a, b in pairwise(rows))
    for name, (x, z) in p.sites.items():
        n = p.plan.c.next[name]
        assert (8, n) not in p.fixed or p.plan.end(name) == 8
        key = p.plan.end(name), n
        assert p.fixed[key] == z // 2 and p.left[key] == x // 2
    with pytest.raises(negotiated.Congested, match="does not fit"):
        refine.rescale(p, refine.Pass(66, 7, 17, 2))


def test_array_search_budget_and_chunk_steps():
    for budget in (1, 19, 20, 21, 94, 95, 96, 254, 255, 256, 515, 516, 1185):
        stages = list(compact_route._array_passes(budget))
        assert sum(step[1] for step in stages) == budget
        assert all(s[1] > 0 for s in stages)
        assert all(s[-1] <= s[0] for s in stages)
    assert compact_route._chunk_envelope((16, 24)) == 6
    assert compact_route._chunk_envelope((17, 24)) == 9


def test_critical_window_shortens_a_detour_without_mutating_the_seed():
    from rededa.pnr import critical_window, path_balance
    from rededa.synth.packing import Span

    p = _chain()
    p.spans[3, 5] = Span(0, 4, 0, 0)
    original = checkpoint.encode(p, "compact", "compact", 0)
    q = critical_window.improve(p)
    assert q.critical_window["accepted"] == 1
    assert path_balance.bounds(q)["fast_rt"] < path_balance.bounds(p)["fast_rt"]
    assert _wire(q) < _wire(p)
    assert q.sites == p.sites and q.fixed == p.fixed
    assert checkpoint.encode(p, "compact", "compact", 0) == original
    assert critical_window.improve(q) is q
    with pytest.raises(ValueError, match="budget"):
        critical_window.improve(q, rounds=0)


def test_window_locks_the_new_lane_and_exit_while_neighbors_are_repaired():
    from rededa.pnr import legalize, sat_route

    p = _tiered()
    locked = ((2, 2), (3, 2))
    for k in locked:
        p.coord[k] = p.coord[k[0], 3]
    p.spans = {k: p.span(k) for k in p.keys}
    before = [(p.coord[k], p.spans[k].launch) for k in locked]
    assert legalize.conflicts(p)
    with pytest.raises(ValueError, match="unknown frozen"):
        sat_route.legalize(p, 3, locked=((200, 2),))
    with pytest.raises(ValueError, match="positive track"):
        sat_route.legalize(p, 3, max_nodes=0)
    with pytest.raises(negotiated.Congested):
        sat_route.legalize(p, 3, locked=p.keys)
    assert legalize.conflicts(p)
    sat_route.legalize(p, 3, window=(6, 1), locked=locked, max_nodes=10)
    assert not legalize.conflicts(p)
    assert before == [(p.coord[k], p.spans[k].launch) for k in locked]
    assert (4, 2) in p.left and (8, 2) not in p.left
    raw = checkpoint.encode(p, "compact", "compact", 0)
    legalize.repair(p)
    assert raw == checkpoint.encode(p, "compact", "compact", 0)
