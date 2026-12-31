"""Unit controls for disk-backed retention and independently observed wall-clock taps."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from minechip.lab.new_world import DATA_VERSION
from rededa.export import anvil
from tools.hybrid4 import cold
from tools.hybrid4.cold_wall import WallAudit
from tools.hybrid4.geometry import Tiles
from tools.hybrid4.wallclock import install
from tools.weave3_micro.model import Fixture


def _project():
    point = (1, 64, 1)
    bounds = (point, point)
    # A full 16-cubed uniform section. Only the single queried position is relevant.
    sec = dict(
        Y=4,
        block_states=dict(palette=[dict(id="comparator", properties={"powered": "true"})], data=[]),
    )
    return bounds, [
        dict(
            x=0,
            z=0,
            version=DATA_VERSION,
            sections=[sec],
            entities=[[point, "minecraft:comparator", 7]],
            pending=[],
        )
    ]


def test_nonzero_comparator_values_are_preserved_not_collapsed_to_boolean():
    bounds, data = _project()
    material, levels = cold._decode(data, bounds)
    assert levels == {(1, 64, 1): 7}
    data[0]["entities"][0][2] = 12
    other, changed = cold._decode(data, bounds)
    assert other == material and changed != {**levels}
    assert cold.state_hash(material, levels) != cold.state_hash(other, changed)


@pytest.mark.parametrize(
    "bad", ["pending", "version", "duplicate", "wrong_chunk", "other", "range"]
)
def test_saved_snapshot_is_not_editable_or_ambiguous(bad):
    bounds, data = _project()
    item = data[0]
    if bad == "pending":
        item["pending"].append([[1, 64, 1], "block_ticks", "comparator", 0])
    elif bad == "version":
        item["version"] -= 1
    elif bad == "duplicate":
        item["entities"].append(deepcopy(item["entities"][0]))
    elif bad == "wrong_chunk":
        item["entities"][0][0] = [17, 64, 1]
    elif bad == "other":
        item["entities"][0][1] = "minecraft:moving_piston"
    else:
        item["entities"][0][2] = 16
    with pytest.raises(ValueError):
        cold._decode(data, bounds)


def _bench():
    positions = [(0, 64, 0), (1, 64, 0), (2, 64, 0), (3, 64, 0), (2, 64, 1)]
    blocks = {
        positions[0]: "lever",
        positions[1]: "comparator",
        positions[2]: "repeater[facing=west]",
        positions[3]: "redstone_lamp",
        positions[4]: "repeater[facing=south]",
    }
    board = Fixture(blocks, positions[:1], positions[3:4], [], 96, dict(delay_rt=6), group=3)
    first = ("0", "0")
    stages = []
    for target in "1010":
        end = ("0", target)
        stages.append([first] * 3 + [first, ("1", target), end] + [end] * 3)
        first = end
    return board, stages


def test_one_install_and_three_all_low_cold_starts_are_mandatory():
    board, stages = _bench()
    assert cold._check_stages(board, stages, 1) == list("1010")
    with pytest.raises(ValueError, match="three reloads"):
        cold._check_stages(board, stages[:3], 1)
    other = deepcopy(stages)
    other[1][0] = ("0", "0")
    with pytest.raises(ValueError, match="initial parking"):
        cold._check_stages(board, other, 1)
    with pytest.raises(ValueError, match="static cold"):
        cold._check_stages(board, [[("0", "0")] * 9] * 4, 1)
    with pytest.raises(ValueError, match="outside capture"):
        cold._check_stages(board, stages, 2)


def test_cold_probes_cover_every_comparator_and_both_sides_of_locked_repeaters():
    board, stages = _bench()
    compare, locks = cold._pins(board)
    assert compare == [(1, 64, 0)] and locks == [(2, 64, 0), (2, 64, 1)]
    calls = []

    def memory(stage, i, bench, word, lights):
        calls.append((stage, i))
        values = {q: anvil._state(*anvil._parse(raw)) for q, raw in bench.blocks.items()}
        return values, {(1, 64, 0): 7 + i}

    query = cold._snapshot(board, stages[0], None, memory, 0, compare, locks)
    assert query(0)[1][(1, 64, 0)] == 7 and query(1)[1][(1, 64, 0)] == 8
    assert calls == [(0, 0), (0, 1)]
    with pytest.raises(ValueError, match="incomplete expected"):
        cold._snapshot(
            board, stages[0], lambda b, d, h: (board.blocks, {}), None, 0, compare, locks
        )(0)


def _wall():
    board = Tiles()
    install(board, 5, 9, [2, 10, 18])
    return WallAudit(SimpleNamespace(blocks=board.blocks, inputs=[board.pins["capture"]]))


def _transition(monitor, start, high, fault=""):
    (c,) = monitor.paths

    def change(q, kind, gt, **props):
        old = {k: str(not v).lower() for k, v in props.items()}
        new = {k: str(v).lower() for k, v in props.items()}
        monitor.note(q, start + gt, anvil._state(kind, old), anvil._state(kind, new))

    change(c["lever"], "lever", 0, powered=high)
    change(c["repeater"], "repeater", 2, powered=high)
    change(c["trapdoor"], "iron_trapdoor", 2, powered=high, open=high)
    for j, q in enumerate(c["posts"]):
        if j or fault != "post":
            change(q, "deepslate_brick_wall", 2, up=high)
    for j, (_, observer, bulb, reader) in enumerate(c["taps"]):
        change(observer, "observer", 4, powered=True)
        change(observer, "observer", 7 if not j and fault == "duration" else 6, powered=False)
        change(bulb, "waxed_copper_bulb", 4, lit=high, powered=True)
        monitor.note(
            bulb,
            start + 6,
            anvil._state("waxed_copper_bulb", {"lit": str(high).lower(), "powered": "true"}),
            anvil._state("waxed_copper_bulb", {"lit": str(high).lower(), "powered": "false"}),
        )
        change(reader, "comparator", 7 if not j and fault == "skew" else 6, powered=high)
        if not j and fault == "bulb":
            change(bulb, "waxed_copper_bulb", 8, lit=not high)
            change(bulb, "waxed_copper_bulb", 9, lit=high)
        if not j and fault == "pulse":
            change(observer, "observer", 8, powered=True)
            change(observer, "observer", 10, powered=False)


def test_physical_spine_stores_both_directions_and_ignores_noop_drives():
    monitor = _wall()
    monitor.sample(0, 0, "0")
    _transition(monitor, 20, True)
    monitor.sample(1, 20, "1")
    monitor.sample(2, 40, "1")
    _transition(monitor, 60, False)
    monitor.sample(3, 60, "0")
    result = monitor.result()
    assert result["max_tap_skew_gt"] == 0
    assert result["observer_pulses"] == result["bulb_toggles"] == 6
    assert result["columns"][0]["edges"][0]["taps_gt"] == [[4, 6, 4, 6, 4, 6]] * 3


@pytest.mark.parametrize("fault", ["post", "bulb", "pulse", "duration", "skew"])
def test_one_bad_clock_tap_or_transient_is_never_masked_by_correct_final_lamps(fault):
    monitor = _wall()
    _transition(monitor, 20, True, fault)
    with pytest.raises(ValueError):
        monitor.sample(1, 20, "1")
