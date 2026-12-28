"""Signal-strength oracles from block coordinates, with no logical-net hints."""

import pytest

from rededa import composter_adc, composter_rom, program_rom, signal_strength as ss


def _rows(*blocks):
    # Tags and roles are intentionally unrelated to the hardware.
    result = []
    for x, y, z, block in blocks:
        if block.removeprefix("minecraft:").startswith(("repeater", "comparator")):
            result.append([x, y - 1, z, "glass", "not circuitry", "ignored"])
        result.append([x, y, z, block, "no hint", "ignored"])
    return result


def test_wall_lever_and_two_torch_polarities_with_true_strong_connections():
    lever = (-1, 0, 0)
    blocks = _rows(
        (*lever, "lever[face=wall,facing=west]"),
        (0, 0, 0, "lime_concrete"),
        (1, 0, 0, "stone"),
        (0, 1, 0, "redstone_torch[lit=false]"),
        (1, 1, 0, "stone"),
        (0, 2, 0, "cyan_concrete"),
        (0, 0, 1, "redstone_wall_torch[facing=south]"),
        (0, 1, 1, "yellow_concrete"),
        (0, 1, 2, "redstone_wall_torch[facing=south]"),
    )
    probes = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (1, 1, 0), (0, 2, 0), (0, 1, 1), (0, 1, 2)]
    net = ss.compile_network(blocks, probes)
    assert net.simulate({lever: False}) == ([0, 0, 15, 0, 15, 15, 0], 2)
    assert net.simulate({lever: True}) == ([15, 0, 0, 0, 0, 0, 15], 2)
    with pytest.raises(ValueError, match="missing lever"):
        net.simulate({})
    with pytest.raises(ValueError, match="lever setting"):
        net.simulate({lever: "true"})


@pytest.mark.parametrize("face,level", [("floor", 1), ("ceiling", -1)])
def test_lever_vertical_attachment_and_repeater_restoration(face, level):
    lever = (0, level, 0)
    blocks = _rows(
        (*lever, f"lever[face={face},facing=west]"),
        (0, 0, 0, "stone"),
        (1, 0, 0, "minecraft:repeater[delay=4,facing=west]"),
        (2, 0, 0, "minecraft:orange_concrete"),
    )
    assert ss.simulate(blocks, {lever: True}, [(2, 0, 0)]) == ([15], 4)


def test_maximum_side_level_comparison_equality_and_saturating_difference():
    def output(mode, level):
        rows = _rows(
            (-1, 0, 0, "composter[level=6]"),
            (0, 0, 0, f"comparator[facing=west,mode={mode}]"),
            (0, 0, -2, "composter[level=2]"),
            (0, 0, -1, "comparator[facing=north]"),
            (0, 0, 1, "comparator[facing=south]"),
            (0, 0, 2, f"composter[level={level}]"),
            (1, 0, 0, "repeater[facing=west]"),
        )
        return ss.simulate(rows, {}, [(0, 0, 0), (1, 0, 0)])

    assert output("compare", 6) == ([6, 15], 3)
    assert output("compare", 8) == ([0, 0], 3)
    assert output("subtract", 4) == ([2, 15], 3)
    assert output("subtract", 8) == ([0, 0], 3)


def test_unselected_comparator_can_still_see_a_bucket_through_the_disabled_wordline():
    # The first inverted layout accidentally placed a neighboring lane's
    # bucket directly behind an unpowered wordline block. This must leak
    # eight into the lane even though the rear *block* itself reads zero.
    lever = (-1, 0, 1)
    blocks = _rows(
        (-2, 0, 0, "composter[level=8]"),
        (-1, 0, 0, "lime_concrete"),
        (*lever, "lever[face=wall,facing=south]"),
        (0, 0, 0, "comparator[mode=subtract,facing=west]"),
    )
    net = ss.compile_network(blocks, [(-1, 0, 0), (0, 0, 0)])
    assert net.simulate({lever: False})[0] == [0, 8]
    assert net.simulate({lever: True})[0] == [15, 15]


def test_glass_is_insulating_and_a_redstone_block_can_supply_fifteen():
    blocks = _rows(
        (-1, 0, 0, "redstone_block"),
        (0, 0, 0, "comparator[mode=subtract,facing=west]"),
        (0, 0, -2, "composter[level=6]"),
        (0, 0, -1, "comparator[facing=north]"),
        (1, 0, 0, "blue_stained_glass"),
        (2, 0, 0, "comparator[facing=west]"),
    )
    assert ss.simulate(blocks, {}, [(0, 0, 0), (1, 0, 0), (2, 0, 0)]) == ([9, 0, 0], 2)


def test_ignore_unrelated_cycles_but_reject_a_selected_ring_and_repeater_lock():
    ring = _rows(
        (0, 0, 0, "stone"),
        (1, 0, 0, "repeater[facing=west]"),
        (2, 0, 0, "stone"),
        (2, 0, 1, "repeater[facing=north]"),
        (2, 0, 2, "stone"),
        (1, 0, 2, "repeater[facing=east]"),
        (0, 0, 2, "stone"),
        (0, 0, 1, "repeater[facing=south]"),
        (99, 0, 0, "black_terracotta"),
        (100, 0, 0, "comparator[facing=west]"),
    )
    assert ss.simulate(ring, {}, [(100, 0, 0)]) == ([0], 1)
    with pytest.raises(ValueError, match="feedback"):
        ss.simulate(ring, {}, [(0, 0, 0)])
    with pytest.raises(ValueError, match="lock"):
        ss.simulate(
            _rows(
                (-1, 0, 0, "stone"),
                (0, 0, 0, "repeater[facing=west]"),
                (0, 0, 1, "comparator[facing=south]"),
                (0, 0, 2, "composter[level=2]"),
            ),
            {},
            [(0, 0, 0)],
        )


@pytest.mark.parametrize(
    "raw",
    [
        "repeater[delay=5,facing=west]",
        "repeater[locked=true,facing=west]",
        "comparator[facing=east,facing=west]",
        "composter[level=7]",
        "redstone_wire[power=10]",
    ],
)
def test_ambiguous_or_unmodeled_sources_are_rejected(raw):
    with pytest.raises(ValueError):
        ss.simulate(_rows((0, 0, 0, raw)), {}, [(0, 0, 0)])


def test_missing_support_open_rear_and_overlapping_blocks_are_not_constant_zero():
    line = _rows((-1, 0, 0, "stone"), (0, 0, 0, "comparator[facing=west]"))
    for broken in (line[1:], [line[0], line[2]], line + [line[0]]):
        with pytest.raises(ValueError):
            ss.simulate(broken, {}, [(0, 0, 0)])


def test_long_directed_chain_does_not_require_recursion():
    rows = _rows(
        (0, 0, 0, "composter[level=5]"),
        *((i, 0, 0, "comparator[facing=west]") for i in range(1, 2001)),
    )
    assert ss.simulate(rows, {}, [(2000, 0, 0)]) == ([5], 2000)


@pytest.mark.parametrize("inverted", [False, True])
def test_every_word_and_all_eleven_analog_lanes_at_the_real_memory_pitch(inverted):
    # Exercise the complete stable code alphabet, including 8 -> 7.
    image = [sum(((i + j) % 8) << (3 * j) for j in range(11)) & 0xFFFFFFFF for i in range(64)]
    tile = composter_rom.make(image, inverted=inverted)
    endpoints = [*tile["probes"], tile["spare"], *tile["outputs"], *tile["analog"]]
    net = ss.compile_network(tile["blocks"], endpoints)
    for index, word in enumerate(image):
        levers = {tuple(p): bool(index & (1 << i)) for i, p in enumerate(tile["levers"])}
        values, delay = net.simulate(levers)
        expected = [15 if word & (1 << i) else 0 for i in range(32)]
        assert values[:65] == expected + [0] + expected
        assert values[65:] == [composter_adc.LEVELS[(word >> (3 * j)) & 7] for j in range(11)]
        assert delay >= 64


def test_original_standing_torch_memory_over_every_address():
    image = [((row * 0x9E3779B9) ^ (1 << (row % 32))) & 0xFFFFFFFF for row in range(64)]
    rom = program_rom.make(image, x=0, y=70, address_z=range(0, 36, 6), data_z=range(34, 98, 2))
    controls = [(1, y, z) for x, y, z in rom["inputs"]]
    attached = [[*p, "lever[face=wall,facing=east]", "ignored", "ignored"] for p in controls]
    net = ss.compile_network(rom["blocks"] + attached, rom["outputs"])
    for i, expected in enumerate(image):
        values, _ = net.simulate({p: bool(i & (1 << j)) for j, p in enumerate(controls)})
        assert sum((v == 15) << j for j, v in enumerate(values)) == expected
