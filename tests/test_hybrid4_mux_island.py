"""Physical-selector recovery, masked faults, geometry and evidence ownership."""

from dataclasses import replace
from itertools import product

import pytest

from rededa.synth.fabric import Gate
from tools.hybrid4 import mux_island as mux, mux_island_material as material
from tools.hybrid4 import mux_island_verify as verify, mux_island_screen as screen
from tools.hybrid4.mesh_cut import Network


def _two_level(*, bystander=False, width=4):
    free = tuple(range(1, 3 + 3 * width))
    gates = {}
    rank = dict.fromkeys(free, 0)
    slots = {k: (4 * k, 0, 4 * k, 0) for k in free}
    ports = []

    def add(d, args, invert=True):
        n = len(rank) + 1
        rank[n] = d
        gates[n] = Gate(tuple(args), invert)
        x, z = 4 * n, 4
        slots[n] = x, z, x - 2 * int(invert and not d % 2), z - 2 * int(invert and d % 2)
        return n

    low, high = add(1, [1]), add(1, [2])
    middle = []
    for j in range(width):
        a, b, c = 3 + 3 * j, 4 + 3 * j, 5 + 3 * j
        first = add(3, [add(2, [low, a]), add(2, [1, b])])
        middle.append(first)
        y = add(5, [add(4, [high, first]), add(4, [2, c])])
        ports.append(y)
    if bystander:
        ports.append(add(4, [middle[0]], False))
    net = Network(free, gates, tuple(ports), rank, slots, tuple(range(0, 22, 2))).check()
    return net, middle


def test_exact_cut_crosses_a_complemented_selector_and_packs_a_chain():
    net, mid = _two_level()
    choices, stats = mux.discover(net)
    assert all(n in choices for n in (*net.ports, *mid)) and stats["three_input_tables"] > 0
    for options in choices.values():
        for op in options:
            verify.verify_choice(net, op)
    islands, stats = mux.pack(net, choices)
    assert stats["multilevel"] and stats["single"]
    tile = next(i for i in islands if i.depth == 2 and set(i.roots) == set(net.ports))
    shape = verify.prove(net, tile)
    assert shape == (2, (1, (), ()), ())
    assert tile.operands == ((3, 6, 9, 12), (4, 7, 10, 13), (5, 8, 11, 14))
    stats = verify.network([(shape, tile.operands)])
    assert stats["dac"] == 3 and stats["adc"] == 1 and stats["mux"] == 2
    assert stats["minimum_masks"] == 4
    mutated = replace(tile, operands=tuple(reversed(tile.operands)))
    with pytest.raises(ValueError, match="DAC operands"):
        verify.prove(net, mutated)


def test_a_retained_external_driver_cannot_be_credited_as_removed():
    net, mid = _two_level(bystander=True)
    options, _ = mux.discover(net)
    islands, _ = mux.pack(net, options)
    tile = next(i for i in islands if i.depth == 2 and set(i.roots) == set(net.ports[:-1]))
    assert mid[0] in tile.retained and mid[0] not in tile.removed
    verify.prove(net, tile)
    mutant = replace(tile, removed=(*tile.removed, mid[0]),
                     retained=tuple(q for q in tile.retained if q != mid[0]))
    with pytest.raises(ValueError, match="side consumer"):
        verify.prove(net, mutant)


def test_exact_masks_expose_corruption_hidden_by_the_maximum():
    record = verify.check_masks()
    assert record["assignments"] == 512 and record["hidden_mutations"] == 15
    assert record["internal_mask_bits"] == 4096
    for x, y, use in product(range(16), range(16), (0, 1)):
        assert verify.branches(x, y, use)[-1] == (y if use else x)
    net, _ = _two_level()
    options, _ = mux.discover(net)
    op = options[net.ports[0]][0]
    with pytest.raises(ValueError, match="counterexample"):
        verify.verify_choice(net, replace(op, high=-op.high))
    with pytest.raises(ValueError, match="aliased"):
        verify.verify_choice(net, replace(op, select=abs(op.low)))


def test_never_fabricate_fourth_lane_or_credit_decomposed_memory_cells():
    net, _ = _two_level(width=3)
    islands, _ = mux.pack(net, mux.discover(net)[0])
    assert not islands
    data = dict(format="weave/channel-1", keys=[[0, 72, 0, 0, 0], [1, 67, 2, 0, 0]],
                mesh=dict(format="weave/mesh-2", paths=[[0, 72, 1, 67, 0, 0, 0, "EEU"]]))
    deck = mux.extract(data, [{"y": 0}, {"y": 4}])
    assert not mux.discover(deck.net)[0]
    alternate = dict(data, keys=[[1, 504, 2, 0, 0], [0, 8, 0, 0, 0]],
                     mesh=dict(data["mesh"], paths=[[0, 8, 1, 504, 0, 0, 0, "EEU"]]))
    assert mux.extract(alternate, [{"y": 0}, {"y": 4}]).net == deck.net


def _wire():
    data = dict(format="weave/channel-1", keys=[[0, 7, 0, 0, 0], [1, 9, 2, 0, 0]],
                mesh=dict(format="weave/mesh-2", paths=[[0, 7, 1, 9, 0, 0, 0, "EEU"]]))
    palette = dict(gate="yellow_concrete", join="red_concrete", support_x="glass",
                   support_z="blue_stained_glass", x="lime_concrete", z="pink_concrete")
    deck = mux.extract(data, [{"y": 0}, {"y": 4}])
    atlas = material.catalogue(deck, {2})
    states = dict(launch=palette["z"], landing=palette["z"], gate_torch="redstone_torch",
                  rise="redstone_torch", support="glass", join=palette["join"],
                  diode_west="repeater[delay=1,facing=west]")
    rows = [[x, y, z + 2, states[owner.role], "", ""] for (x, y, z), owner in atlas.items()]
    return dict(upper=atlas, lower={}), rows, palette


def test_each_shared_voxel_and_preexisting_gate_bed_is_counted_once():
    atlases, rows, palette = _wire()
    assert len(rows) == 10
    atlases["upper"][1, 0, 0].add(7, "diode_west")
    next(row for row in rows if tuple(row[:3]) == (3, -1, 2))[3] = palette["gate"]
    count, accounts = material.bind(atlases, rows, (0, 2), palette)
    words = accounts["upper"]
    assert count == 10 and material.loose(words) == 9
    assert sum(words.exclusive({2}, {2}).values()) == 7
    assert sum(words.exclusive({2, 7}, {2}).values()) == 8
    atlases, rows, palette = _wire()
    next(row for row in rows if "repeater" in row[3])[3] = "repeater[facing=east]"
    with pytest.raises(ValueError, match="misplaced mesh diode"):
        material.bind(atlases, rows, (0, 2), palette)


def test_projection_keeps_section_calls_separate_from_physical_credit():
    ref = dict(lanes=8, adc_rt=26, dac_rt=7, sections={
        tag: dict(blocks=3, calls=10) for tag in ("adc", "dac", "mux", "sample", "commit", "selector")
    })
    row = screen.estimate(dict(dac=3, adc=1, mux=2, controls=[(7, 2), (8, 1)], signed_bits=2),
                          ref, 2)
    assert row["sensitivity"] == {"blocks": 36, "calls": 120, "interface_and_mask_rt": 35}
    assert row["unpriced_inverted_binary_taps"] == 2


def test_exhaustive_mesh_cuts_cover_controls_beyond_a_bounded_frontier():
    net, _ = _two_level()
    strict, count = mux.exhaustive(net)
    light, _ = mux.discover(net, budget=1)
    standard, _ = mux.discover(net)
    assert count["gates"] == len(net.gates) and len(strict) > len(light)
    for root, cuts in standard.items():
        assert set(cuts) <= set(strict[root])
    for choices in strict.values():
        for choice in choices:
            verify.verify_choice(net, choice)
    # A thirteen-stage unary path to the inverted control cannot be
    # recovered by expanding only six frontiers top-down.
    gates = {4: Gate((1,), True)}
    for k in range(5, 17):
        gates[k] = Gate((k - 1,), False)
    gates.update({17: Gate((16, 2), True), 18: Gate((1, 3), True), 19: Gate((17, 18), True)})
    tree = Network((1, 2, 3), gates, (19,), {k: max(0, k - 3) for k in range(1, 20)}).check()
    assert 19 not in mux.discover(tree)[0]
    found = mux.exhaustive(tree)[0]
    assert mux.Choice(19, 1, 2, 3, tuple(range(4, 20))) in found[19]


def test_stacked_lower_read_does_not_alias_a_higher_storage_launch():
    net = Network((1, 2), {3: Gate((2,), False)}, (1, 3), {1: 0, 2: 2, 3: 6},
                  {1: (14, 4, 14, 4), 2: (14, 4, 14, 4), 3: (12, 4, 12, 4)},
                  tuple(range(88, 114, 2))).check()
    book = dict(sites={"anything": [10, 4]}, register_pitch=6)
    seat = {"d": [12, 112, 6], "q": [14, 93, 7]}
    assert mux._capture(net, book, [seat], (0, 2)).capture == ((2, 3, None),)
    seat["q"][1] = 81
    with pytest.raises(ValueError, match="unbound Q/D"):
        mux._capture(net, book, [seat], (0, 2))
