"""Check the physical cut bound against enumeration of all small incidence patterns."""

from itertools import combinations, product

import pytest

from tools.hybrid4.wiring_floor import cuts, matching


def test_every_three_by_three_matching_equals_an_exhaustive_independent_set():
    possible = list(product(range(3), repeat=2))
    for pattern in range(1 << len(possible)):
        arcs = [pair for i, pair in enumerate(possible) if pattern & (1 << i)]
        optimum = max(n for n in range(4) if any(
            len({a for a, _ in group}) == len({b for _, b in group}) == n
            for group in combinations(arcs, n)))
        assert matching(arcs) == optimum == matching(arcs[::-1])


def test_branches_and_negative_merges_are_not_billed_per_bit():
    rows = [(0, 2, (0, 0, 0), (6, 1, 0)), (0, 3, (0, 0, 0), (6, 1, 0))]
    report = cuts(rows, [0, 6])
    assert report["minimum_horizontal"] == 3 and report["minimum_torches"] == 3
    rows.append((1, 3, (0, 0, 0), (6, 1, 0)))
    report = cuts(rows, [0, 6])
    assert report["minimum_horizontal"] == 6 and report["minimum_torches"] == 6
    reverse = [(1, 2, (6, 0, 0), (0, 1, 0))]
    assert cuts(rows[:1] + reverse, [0, 2])["minimum_horizontal"] == 6
    with pytest.raises(ValueError, match="backward"):
        cuts([(0, 2, (0, 1, 0), (6, 1, 0))], [0, 2])


def test_emitted_tree_allows_both_a_shared_driver_and_shared_collector():
    from tools.hybrid4.wiring_floor import occupancy

    # One source rise serves two distinct endpoints. Reversing the
    # horizontal arms gives the dual case with a single receiving tree.
    paths = [
        [(0, 0, 0), (0, 1, 0), (2, 1, 0)],
        [(0, 0, 0), (0, 1, 0), (0, 1, 3)],
    ]
    levels = [0, 6]
    bound = cuts([(0, i, p[0], p[-1]) for i, p in enumerate(paths)], levels)
    assert occupancy(paths, levels, bound) == dict(
        torches=3, diodes=3, joins=3, occupied_without_support=9, maximum_allocated=12,
        minimum_without_support=9, optimistic_saving=3)
    paths = [
        [(0, 0, 0), (0, 1, 0), (0, 1, 2), (0, 1, 4)],
        [(2, 0, 2), (2, 1, 2), (0, 1, 2), (0, 1, 4)],
    ]
    bound = cuts([(i, 9, p[0], p[-1]) for i, p in enumerate(paths)], levels)
    actual = occupancy(paths, levels, bound)
    assert actual["joins"] == 7 and actual["diodes"] == 3
    with pytest.raises(ValueError, match="directed forests"):
        occupancy(paths + [paths[0]], levels, bound)
