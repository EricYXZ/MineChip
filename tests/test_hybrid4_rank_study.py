"""Unqualified physical studies cannot change a public route on import or failure."""

from types import SimpleNamespace

import pytest

from rededa.pnr import fast_trunk, near_place, program_bus, program_rom, wallgrid
from tools.hybrid4 import rank_study as rank, shaft_study as shaft


def fake_graph(names):
    taps = {k: 10+i for i,k in enumerate(names)}
    c = SimpleNamespace(
        state={k: i for i,k in enumerate(names)}, next=taps,
        word_strips={1: names[0:2]}, write_enable={names[0]: 21, names[1]: 21, names[2]: 21},
        program=dict(address=names[3:5]), ingress=SimpleNamespace(inputs={names[0], names[3]}),
        partition=SimpleNamespace(main=SimpleNamespace(fixed_registers=(names[5],))),
    )
    return c, {10: 2, 11: 3, 12: 7, 13: 3, 14: 2, 15: 17, 21: 5}


def test_capture_options_ignore_spelling_and_protect_physical_groups():
    chosen = []
    for names in (tuple("abcdef"), ("m", "fH", "z", "xx", "A", "e")):
        c, levels = fake_graph(names)
        groups = rank.bundles(c, levels)
        assert [len(g.keys) for g in groups] == [3, 2, 1]
        assert [g.earliest for g in groups] == [8, 4, 18]
        assert [g.anchored for g in groups] == [1, 2, 1]
        assert groups[1].address
        plans = sorted(rank.candidates(groups, 12))
        assert plans and all(all(a <= b and b % 2 == 0 for a,b in times.items())
                             for _,times in plans)
        chosen.append(plans)
    assert chosen[0] == chosen[1]
    with pytest.raises(ValueError):
        list(rank.candidates(groups, 12, separation=5))


def test_early_placement_can_never_open_half_an_address_wall_group():
    e = SimpleNamespace(reg={k: {"q": k} for k in range(4)},
                        rec={k: ((1, k, 2), None) for k in range(4)})
    info = dict(address_q=range(4), hex=dict(receiver="balanced"))
    prices = {(1, k, 2): 100-k for k in range(4)}
    assert wallgrid._bundle_addresses(info, e, prices, 87) == 87
    assert list(prices.values()) == [100] * 4
    del prices[1,3,2]
    assert wallgrid._bundle_addresses(info, e, prices, 87) == 100
    assert wallgrid._bundle_addresses({}, e, prices, 87) == 87


def test_dense_frontier_uses_more_than_one_legal_capture_shelf():
    groups = [rank.Group((i, i + 1), 8, 0, False) for i in range(0, 176, 2)]
    groups += [rank.Group((176, 177), 14, 2, True)]
    heights, score = rank.distribute(groups, (8, 14, 20, 26), 14, pressure=5)
    assert set(heights.values()) == {8, 14, 20, 26}
    assert heights[176] == heights[177] == 14
    assert all(heights[i] == heights[i+1] for i in range(0, 176, 2))
    assert score[2] <= 50
    assert (heights, score) == rank.distribute(groups, (8, 14, 20, 26), 14, pressure=5)
    with pytest.raises(ValueError, match="multiply"):
        rank.distribute(groups + groups[:1], (8, 14, 20), 14, pressure=5)
    for tiers in ((), (8, 10, 16), (8, 15), (8, 12), (14, 8)):
        with pytest.raises(ValueError, match="envelope"):
            rank.distribute(groups, tiers, 14)


def test_clear_clock_has_no_analog_side_injection_or_live_reference():
    shape = program_rom.Shape(4, 8, True, True)
    area = shaft.openings(shape)
    assert area.insulated
    assert not (area.insulated & area.occupied)
    old = near_place._strength_clear, program_bus._direct_column, fast_trunk._clock_socket_clear
    with pytest.raises(RuntimeError):
        with shaft.aperture(0):
            c = SimpleNamespace(program=dict(address=range(4), data=range(8), hex=True, balanced=True))
            for x, z in area.insulated:
                assert near_place._strength_clear(c, x, z)
                assert fast_trunk._clock_socket_clear(SimpleNamespace(plan=SimpleNamespace(c=c)), x, z)
            raise RuntimeError("route rejected")
    assert old == (near_place._strength_clear, program_bus._direct_column, fast_trunk._clock_socket_clear)


def test_setup_slack_includes_slow_input_and_every_reconvergent_path():
    import numpy as np
    from rededa.pnr import mesh_place, mesh_registers
    from tools.hybrid4 import slack_study

    src = np.array([2, 0, 1, 0, 3])
    dst = np.array([4, 2, 2, 3, 4])
    d = np.array([0, 0, 1, 1, 2])
    delay = np.array([3., 1., 2., 7., 2.])
    first = np.array([0., 6., 0., 0., 0.])
    total, values = slack_study.slack(src, dst, d, delay, first)
    assert total == 11 and values.tolist() == [0, 7, 0, 2, 2]
    before = (mesh_place._initial, mesh_registers._connections)
    with pytest.raises(RuntimeError):
        with slack_study.trial(4):
            assert before != (mesh_place._initial, mesh_registers._connections)
            raise RuntimeError
    assert before == (mesh_place._initial, mesh_registers._connections)
    with pytest.raises(ValueError, match="flow"):
        slack_study.slack(dst, src, d, delay, first)


def test_shaft_cost_includes_inbound_stem_and_does_not_open_a_blocked_hole():
    assert shaft.choose_clock([(29, 39), (29, 27)], (29, 33), 29) == (29, 27)
    assert shaft.choose_clock([(29, 39)], (29, 33), 29) == (29, 39)
    with pytest.raises(ValueError, match="no verified"):
        shaft.choose_clock([], (29, 33), 29)


def test_lane_swaps_preserve_write_owners_and_fixed_centres():
    from tools.hybrid4 import lane_study

    strips = {19: tuple(range(8)), 34: tuple(range(8, 16))}
    c = SimpleNamespace(
        partition=SimpleNamespace(main=SimpleNamespace(fixed_registers={1})),
        outputs={0: 12}, state={i: i for i in range(16)}, next={i: i+20 for i in range(16)},
        program={"address": [9]}, word_strips=strips,
    )
    eligible = lane_study.classes(c, {0}, lambda _: 8)
    assert eligible == (((2,), (4,), (5,), (6,), (7,)), ((8,), (10,), (13,), (14,), (15,)))
    groups = [g for word in eligible for g in word]
    new = lane_study.permute(groups, [1, 2, 0, 3, 4, 5, 6, 7, 8, 9], strips)
    assert new[19] == (0, 1, 5, 3, 2, 4, 6, 7) and new[34] == strips[34]
    with pytest.raises(ValueError, match="crossed enable"):
        lane_study.permute(groups, [5, 1, 2, 3, 4, 0, 6, 7, 8, 9], strips)


def test_control_trial_unpatches_after_lattice_failure():
    from rededa.synth import storage_cut
    from tools.hybrid4 import array_margin

    original = (near_place._north, storage_cut.split)
    for kw in (dict(north=30), dict(north=0), dict(copper=-1), dict(copper=True)):
        with pytest.raises(ValueError):
            with array_margin.trial(**kw):
                pass
    with pytest.raises(RuntimeError):
        with array_margin.trial(north=36, copper=0):
            assert near_place._north(SimpleNamespace(partition=SimpleNamespace(toggles=()))) == 36
            raise RuntimeError
    assert original == (near_place._north, storage_cut.split)
