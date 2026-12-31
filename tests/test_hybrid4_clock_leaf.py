"""Physical phase-splitter screens do not need a large compiled CPU."""

from collections import Counter
from itertools import product

import pytest

from rededa.verify import lvs, preview
from rededa.verify.ticks import Network
from tools.hybrid4 import clock_leaf as leaf


def _tile(common, *, advanced=False):
    m, s = (1, 20, 0), (3, 20, 0)
    trunk = (0, 20, 5 if advanced else 3) if common else (0, 18, 2)
    data = (-1, 20, 0)
    zero, body = "glass", "cyan_concrete"
    east, north = "repeater[facing=west]", "repeater[facing=south]"
    b = {
        trunk: "lever[face=wall,facing=west]",
        lvs.shift(trunk, lvs.SIDE["east"]): body,
        data: "lever[face=wall,facing=west]",
        (0, 20, 0): body,
        m: east,
        (2, 20, 0): east,
        s: east,
        (4, 20, 0): east,
        (5, 20, 0): lvs.LAMP,
        (1, 20, 1): f"repeater[facing=south,delay={3 if common else 4}]",
        (3, 20, 1): f"repeater[facing=south,delay={2 if common else 3}]",
    }
    if common:
        b.update({
            (1, 20, 2): north,
            (2, 20, 3): east,
            (3, 20, 3): body,
            (3, 20, 2): "redstone_wall_torch[facing=north]",
        })
        if advanced:
            b[1, 20, 4] = north
            b[1, 20, 3] = body
    else:
        b.update({
            (1, 19, 2): "redstone_torch",
            (1, 20, 2): body,
            (2, 18, 2): "redstone_wall_torch[facing=east]",
            (2, 19, 2): body,
            (3, 19, 2): "redstone_wall_torch[facing=east]",
            (3, 20, 2): body,
        })
    for q, material in tuple(b.items()):
        if material.startswith("repeater"):
            b[lvs.shift(q, lvs.DOWN)] = zero
    layout = dict(inputs={"d": data, "c": trunk}, outputs={"y": (5, 20, 0)}, registers={})
    old = _extract(layout, b)
    site = leaf.locate(old, m, s)
    counts = Counter(p for parents in old.inputs_by_device.values() for p in parents)
    proposed = b.copy()
    for p, raw in leaf.propose(old, site, counts).items():
        if raw is None:
            del proposed[p]
        else:
            proposed[p] = raw
    return site, old, _extract(layout, proposed)


def _extract(layout, blocks):
    e = lvs.Extractor(layout, blocks)
    e.trace_devices()
    return e


def _events(e, site, held, first, second, *, adjacent=False):
    from tools.hybrid4 import clock_adjacent

    table = clock_adjacent.check_local(e, site) if adjacent else leaf.transfer(e, site)
    phase = int(not site.common)
    data = tuple(e.layout["inputs"]["d"])
    output = tuple(e.layout["outputs"]["y"])
    launch = tuple(e.layout["inputs"]["c"])
    slave = site.at(1, 0, 0) if adjacent else site.slave
    locks = e.locks[site.master], e.locks[slave]
    values = {p: levels[phase] // 15 for p, levels in table["probes"].items()}
    values.update({data: first, site.master: first, launch: phase, output: held,
                   site.at(3, 0, 0): held, site.at(1, 0, 0): first})
    values[slave] = held
    devices = preview.devices_for(e, values)
    timeline = []
    watch = {*locks, site.master, slave, output}

    class Recorder:
        pulse_nodes = frozenset()

        def changed_at(self, net, point, value):
            if point in watch:
                timeline.append((net.now, point, value))

    net = Network(devices, monitor=Recorder())
    drives = [(0, launch, 15 * (1 - phase))]
    if first != second:
        drives.append((20, data, 15 * second))
    drives.extend([(32, launch, 15 * phase), (64, launch, 15 * (1 - phase)),
                   (96, launch, 15 * phase)])
    report = net.run(drives, 130)
    assert not report["pending"] and not report["warning_counts"]
    assert net.values[output] == 15 * second
    for i, p in enumerate(locks):
        dt = 2 * (table["levels"][i][0] + int(launch != site.trunk))
        assert [t for t, q, _ in timeline if q == p] == [t + dt for t in (0, 32, 64, 96)]
    align = {slave: site.slave, locks[1]: site.locks[1]}
    return sorted((t, align.get(q, q), v) for t, q, v in timeline)


@pytest.mark.parametrize("common", [True, False])
def test_same_aperture_at_both_locks_for_both_clock_edges(common):
    site, old, new = _tile(common)
    assert site == leaf.locate(new, site.master, site.slave)
    left, right = (leaf.transfer(e, site) for e in (old, new))
    assert left["levels"] == right["levels"]
    assert left["calls"] - right["calls"] == (60 if common else 132)
    assert left["changes"] == right["changes"]
    for held, first, second in product((0, 1), repeat=3):
        assert _events(old, site, held, first, second) == _events(new, site, held, first, second)


@pytest.mark.parametrize("failure", ["wrong-phase", "skew", "variable-reference", "side-lock"])
def test_unobservable_held_data_still_requires_a_real_clock_proof(failure):
    site, _, e = _tile(False)
    blocks = e.b.copy()
    if failure == "skew":
        blocks[site.locks[1]] = "repeater[facing=south,delay=3]"
    elif failure == "wrong-phase":
        blocks[site.compare] = "comparator[mode=compare,facing=south]"
    elif failure == "variable-reference":
        blocks[lvs.shift(site.reference, lvs.DOWN)] = "cyan_concrete"
    else:
        pos = site.at(1, 0, 3)
        blocks[pos] = "repeater[facing=south]"
        blocks[lvs.shift(pos, lvs.DOWN)] = "glass"
    with pytest.raises(lvs.RuleError):
        leaf.transfer(_extract(e.layout, blocks), site)


@pytest.mark.parametrize("variant", ["standing", "advanced", "shared"])
def test_adjacent_locks_retain_true_q_launch_without_an_extra_relay(variant):
    from tools.hybrid4 import clock_adjacent

    site, old, _ = _tile(variant != "standing", advanced=variant == "advanced")
    counts = Counter(p for parents in old.inputs_by_device.values() for p in parents)
    actual, patch = clock_adjacent.propose(old, site, counts)
    assert actual == variant
    blocks = old.b.copy()
    for p, raw in patch.items():
        if raw is None:
            del blocks[p]
        else:
            blocks[p] = raw
    new = _extract(old.layout, blocks)
    before, result = leaf.transfer(old, site), clock_adjacent.check_local(new, site)
    assert before["calls"] - result["calls"] == {
        "standing": 84, "advanced": 12, "shared": 0,
    }[variant]
    for held, first, second in product((0, 1), repeat=3):
        assert _events(old, site, held, first, second) == _events(
            new, site, held, first, second, adjacent=True
        )
    blocks[site.at(1, 0, 1)] = "repeater[facing=south,delay=4]"
    with pytest.raises(lvs.RuleError, match="mismatched master"):
        clock_adjacent.check_local(_extract(old.layout, blocks), site)


def _return_column(*, fault=None):
    from tools.hybrid4 import clock_adjacent

    site, left, _ = _tile(False)
    blocks = left.b.copy()
    base, reader = (5, 11, 1), (4, 11, 1)
    blocks[5, 20, 0] = "cyan_concrete"
    blocks[5, 20, 1] = "iron_trapdoor[half=bottom,facing=north]"
    for y in range(12, 20):
        blocks[5, y, 1] = "observer[facing=up]"
    blocks[base] = lvs.BULB
    blocks[reader] = "comparator[facing=east,mode=compare]"
    blocks[3, 11, 1] = "repeater[facing=east]"
    blocks[2, 11, 1] = "cyan_concrete"
    blocks[1, 11, 1] = lvs.LAMP
    for x in (3, 4):
        blocks[x, 10, 1] = "glass"
    layout = dict(left.layout, outputs={"y": (1, 11, 1)}, registers={"u": dict(q=(2, 11, 1))})
    old = _extract(layout, blocks)
    counts = Counter(p for pins in old.inputs_by_device.values() for p in pins)
    _, patch = clock_adjacent.propose(old, site, counts)
    trial = blocks.copy()
    for p, raw in patch.items():
        if raw is None:
            del trial[p]
        else:
            trial[p] = raw
    if fault == "readback":
        trial[5, 16, 1] = "observer[facing=down]"
    elif fault == "launcher":
        trial[4, 20, 0] = "repeater[facing=west,delay=2]"
    elif fault == "relay":
        trial[3, 20, 0] = "repeater[facing=west]"
    new = clock_adjacent.Extractor(layout, trial, {reader})
    new.trace_devices()
    return old, new, reader


def test_adjacent_storage_is_rediscovered_through_all_real_feedback_observers():
    old, new, reader = _return_column()
    assert old.reg["u"]["slave"] == (3, 20, 0)
    assert new.reg["u"]["slave"] == (2, 20, 0)
    assert old.reg["u"]["master"] == new.reg["u"]["master"] == (1, 20, 0)
    assert old.reg["u"]["d"] == new.reg["u"]["d"]
    assert old.observers == new.observers and len(new.observers) == 8
    assert old.delay[reader] == new.delay[reader] == 11


@pytest.mark.parametrize("fault", ["readback", "launcher", "relay"])
def test_unchanged_q_phase_requires_the_entire_physical_path(fault):
    with pytest.raises(lvs.RuleError):
        _return_column(fault=fault)
