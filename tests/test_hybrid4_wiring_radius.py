"""Exhaustive and material-level controls for the bounded displacement model."""

from itertools import product
from random import Random

import pytest

from tools.hybrid4 import wiring_floor, wiring_radius as radius


def _matching_by_cut(arcs, start, end):
    poses = [*start.values(), *end.values()]
    return sum(wiring_floor.matching([(a, b) for a, b in arcs
                                      if (start[a] > k) == side and (end[b] > k) != side])
               for k in range(min(poses), max(poses)) for side in (False, True))


def test_shared_source_and_collector_are_priced_once_per_direction():
    arcs = [(1, 4), (1, 5), (1, 6), (2, 5), (3, 6)]
    start, end = {1: 1, 2: 3, 3: 5}, {4: 7, 5: 7, 6: 1}
    result = radius.plane(arcs, start, end, set(), 0)
    assert result["steps"] == _matching_by_cut(arcs, start, end) == 14


def test_bound_cannot_exceed_any_simultaneous_legal_shift():
    rng = Random(257)
    arcs = [(1, 3), (2, 3), (1, 4), (3, 4), (3, 5), (4, 5), (4, 6)]
    for _ in range(30):
        start = {n: rng.randrange(1, 8) for n in range(1, 5)}
        end = {n: (start[n] + rng.randrange(-1, 2) if n in start else rng.randrange(8))
               for n in range(3, 7)}
        mobile = {3, 4}
        values = [radius.plane(arcs, start, end, mobile, r)["steps"] for r in range(3)]
        assert values[0] == _matching_by_cut(arcs, start, end)
        assert values[0] >= values[1] >= values[2]
        for x, z in product(range(-2, 3), repeat=2):
            delta = {3: x, 4: z}
            actual = _matching_by_cut(arcs,
                                      {a: p + delta.get(a, 0) for a, p in start.items()},
                                      {b: p + delta.get(b, 0) for b, p in end.items()})
            assert actual >= values[max(abs(x), abs(z))]


def test_distinct_new_sources_cannot_use_the_same_initial_inversion():
    links = [(a, 8, (a*2, 0, 4), (4, 3, 0)) for a in (1, 2, 3)]
    heights = [2, 4, 6, 12]
    assert wiring_floor.cuts(links, heights)["minimum_torches"] == 5
    new = radius._vertical(links, heights)
    assert new["torches"] == 7
    assert new["cuts"] == [[0, 3, 0, 1], [1, 0, 1, 1], [2, 0, 1, 3]]


def test_actual_mesh_steps_need_a_matching_contact_and_nonoverlapping_path():
    book = dict(keys=[[0, 1, 2, 1, 0], [1, 2, 4, 2, 0]],
                mesh={"paths": [[0, 1, 1, 2, 2, 0, 4, "UEEE"]]})
    results = radius.analyze(book, [{"y": 64}, {"y": 68}], (0, 1, 2))
    assert results["cases"]["0"]["horizontal"] == 3
    assert results["old"]["maximum_allocated"] == 10
    book["mesh"]["paths"][0][-1] += "WE"
    with pytest.raises(ValueError, match="cyclic path"):
        radius._read(book, [{"y": 64}, {"y": 68}])

def test_arbitrary_rank_and_orientation_bound_survives_all_small_legal_placements():
    from tools.hybrid4 import wiring_layers as free

    arcs = [(1, 3), (2, 3), (1, 4), (3, 4), (4, 5), (3, 6)]
    heights = [0, 2, 4, 6, 8, 14, 16, 22, 24, 26, 28]

    def trial(d, e, a, b):
        slots = {1: (0, 0, 0), 2: (8, 0, 4), 3: (a, 2*d, 2), 4: (b, 2*e, 4),
                 5: (4, 10, 8), 6: (0, 8, 6)}

        def site(k):
            x, y, z = slots[k]
            if k in (3, 4):
                if y % 4:
                    z -= 2
                else:
                    x -= 2
            return x, y-1, z
        return [(i, j, slots[i], site(j)) for i, j in arcs]

    estimate = free.minimum(trial(1, 2, 2, 4), heights)
    assert estimate["turns"] == estimate["movable_levels"] == 2
    for d, e, a, b in product(range(1, 4), range(2, 5), (2, 4, 6, 8), (2, 4, 6, 8)):
        if d >= e:
            continue
        actual = trial(d, e, a, b)
        fixed = wiring_floor.cuts(actual, heights)
        assert estimate["horizontal"] <= fixed["minimum_horizontal"]
        assert estimate["torches"] <= radius._vertical(actual, heights)["torches"]
        plain = list(range(0, len(heights)*2, 2))
        assert estimate["torches_no_shelves"] <= radius._vertical(actual, plain)["torches"]


def test_vertical_cut_keeps_all_real_precedence_constraints():
    from tools.hybrid4 import wiring_layers as free

    arcs = [(1, 2), (2, 3), (3, 4)]
    fixed = {1: 0, 2: 1, 3: 2, 4: 3}
    windows, movable = free.limits(arcs, fixed)
    assert movable == {2, 3}
    assert windows == {k: (d, d) for k, d in fixed.items()}
    assert [free.vertical(arcs, windows, i) for i in range(5)] == [1]*5
    with pytest.raises(ValueError, match="unordered"):
        free.limits(arcs, {**fixed, 2: 0})
