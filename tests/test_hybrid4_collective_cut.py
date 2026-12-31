"""Independent exhaustive minima for simultaneous gate displacements."""

from dataclasses import replace
from itertools import product
from random import Random

import pytest

from tools.hybrid4 import collective_cut as cut, collective_place as placement
from tools.hybrid4 import collective_screen as screen
from tools.hybrid4.mesh_cut_request import Archive


def _price(chosen, unary, groups):
    total = sum(unary[n] for n in chosen)
    for weight, pins in groups:
        early = [x for _, x in pins]
        late = [x + int(v in chosen) for v, x in pins]
        total += weight * (max(late) - min(late) - max(early) + min(early))
    return total


def test_joint_moves_match_exhaustive_ties_polarities_and_site_dependencies():
    random = Random(7789)
    for k in range(1, 8):
        for _ in range(19):
            costs = {v: random.randrange(-13, 14) for v in range(k)}
            groups = [
                (random.randrange(1, 13),
                 [(random.randrange(k), random.randrange(-2, 3)) for _ in range(random.randrange(1, 7))])
                for _ in range(7)
            ]
            hard = [(random.randrange(k), random.randrange(k)) for _ in range(k)]
            locked = {v for v in range(k) if random.randrange(6) == 0}
            answer = cut.minimize(costs, groups, hard, locked)
            choices = []
            for bits in product((0, 1), repeat=k):
                subset = {v for v in costs if bits[v]}
                if locked.isdisjoint(subset) and all(a not in subset or b in subset for a, b in hard):
                    choices.append(_price(subset, costs, groups))
            assert answer.delta == min(choices) == _price(answer.chosen, costs, groups)
            assert answer.chosen.isdisjoint(locked)
            assert all(a not in answer.chosen or b in answer.chosen for a, b in hard)


def test_joint_move_can_cross_an_uphill_single_site_price():
    prices = {"a": -7, "b": 2}
    pair = [(14, [("a", 5), ("b", 5)])]
    assert all(_price({k}, prices, pair) > 0 for k in prices)
    decision = cut.minimize(prices, pair)
    assert decision.chosen == {"a", "b"} and decision.delta == -5
    assert cut.minimize(prices, pair, blocked={"b"}).delta == 0
    with pytest.raises(ValueError):
        cut.minimize(prices, [(-1, [("a", 0)])])


def test_long_chains_have_no_recursive_solver_dependency():
    n = 2300
    costs = dict.fromkeys(range(n), 0)
    costs[0], costs[n-1] = -19, 12
    edges = list(zip(range(n-1), range(1, n), strict=True))
    assert cut.minimize(costs, [], edges).delta == -7
    assert cut.minimize(costs, [], edges, {n-1}).chosen == frozenset()


def _two_trees():
    return (
        b"MESH 25 17 2 6 4 0 32 17\n"
        b"0 2 4 2 4\n0 18 4 18 4\n1 18 4 18 4\n1 2 4 2 4\n"
        b"2 2 4 2 4\n2 18 4 18 4\n0 2\n1 3\n2 4\n3 5\n"
        b"SHELVES 0 0 0 0\nMOBILE 2 2 3\n"
    )


def test_anonymous_solver_roundtrip_checks_contacts_and_original_deadlines(tmp_path):
    raw = _two_trees()
    archive = Archive.decode(raw)
    cfg = placement.Config()
    first = screen._place(tmp_path, "pair", archive, cfg, False)
    second = screen._place(tmp_path, "pair", archive, cfg, True)
    assert first == second and first["moved"] == 2
    assert first["max_after"] < first["max_before"] and first["wire_after"] < first["wire"]
    updated = (tmp_path / "pair.mesh").read_bytes()
    trial = Archive.decode(updated).net
    assert trial.gates == archive.net.gates
    assert all(trial.positions[n] == archive.net.positions[n] for n in (*trial.ports, *trial.free))
    wrong = replace(trial, positions={**trial.positions, 1: (0, 0, 0, 0)})
    with pytest.raises(ValueError, match="location|electrode"):
        screen._check(archive, wrong, updated, list(range(1, 7)))
    (tmp_path / "pair.mesh").write_bytes(raw)
    with pytest.raises(ValueError, match="different proposal"):
        screen._place(tmp_path, "pair", archive, cfg, True)

def test_crossing_unequal_shelf_heights_matches_all_combinations():
    from tools.hybrid4.collective_levels import thresholds

    random = Random(129)
    for _ in range(125):
        costs = {v: random.randrange(-6, 6) for v in range(5)}
        pts = []
        for _ in range(8):
            n, x = random.randrange(5), random.randrange(-10, 11)
            pts.append((n, x, x + random.randrange(13)))
        initial = max(p[1] for p in pts) - min(p[1] for p in pts)
        optimal = cut.minimize(costs, (), events=thresholds(pts))
        trials = []
        for bits in product((0, 1), repeat=5):
            height = [p[1 + bits[p[0]]] for p in pts]
            trials.append(sum(costs[v] for v in costs if bits[v]) + max(height) - min(height) - initial)
        assert optimal.delta == min(trials)


def test_elevate_only_the_shared_branch_without_moving_the_register_belt(tmp_path):
    from tools.hybrid4 import collective_levels as levels
    from tools.hybrid4.mesh_cut import bound

    data = (
        b"MESH 31 31 5 5 5 0 32 17\n"
        b"0 4 4 4 4\n0 18 4 18 4\n1 12 6 12 6\n"
        b"5 6 20 6 20\n5 18 20 18 20\n0 2\n1 2\n0 3\n1 3\n2 4\n"
        b"SHELVES 0 0 0 4 0 0 8 0 0 0\nMOBILE 1 2\n"
    )
    archive = Archive.decode(data)
    cfg = placement.Config(layers=2)
    engine = levels.LayerSearch(archive, data, cfg)
    before = bound(archive.net)["projected_tree_rises"]
    updated, report = engine.schedule(cfg.layers)
    assert before == report["initial"] and report["final"] < before
    assert updated.rank[3] == 3 and report["moved"] == 1
    assert updated.positions == archive.net.positions and updated.gates == archive.net.gates
    assert bound(updated)["projected_tree_rises"] == report["final"]
    assert report["peak"] == report["final_peak"]
    changed = screen._place(tmp_path, "layers", archive, cfg, False)
    assert changed["vertical"]["final"] == report["final"]
    assert screen._place(tmp_path, "layers", archive, cfg, True) == changed
