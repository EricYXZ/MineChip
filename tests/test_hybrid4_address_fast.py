"""Isolated loading and negative controls for the physical address return study."""
from copy import deepcopy
from dataclasses import asdict
from graphlib import TopologicalSorter
from hashlib import sha256

import pytest

from rededa.verify import lvs
from rededa.verify.ticks import Device
from tools.hybrid4 import (
    address_capture,
    address_fast,
    address_fast_geometry,
    address_fast_receipt,
    address_fast_study,
    short_bank_wave,
)
from tools.hybrid4.bank_guard_study import _json


def _stage(*, obstacle=False):
    """An actual gated data riser, a long return and its restored output."""
    source = (6, 20, 8)
    lock, trigger, cap = (6, 20, 7), (7, 20, 8), (8, 20, 8)
    old = (8, 20, 9)
    reader, bulb = (7, 4, 9), (8, 4, 9)
    blocks = {
        (5, 18, 7): "lever[face=wall,facing=north]",
        (5, 18, 8): "lime_concrete", (5, 19, 8): "redstone_torch",
        (5, 20, 8): "orange_concrete", source: "repeater[delay=1,facing=west]",
        trigger: "repeater[delay=1,facing=west]", cap: "orange_concrete",
        (6, 20, 5): "lever[face=wall,facing=north]", (6, 20, 6): "red_concrete",
        lock: "repeater[delay=1,facing=north]", old: "iron_trapdoor[half=bottom,facing=south]",
        bulb: lvs.BULB, reader: "comparator[mode=compare,facing=east]",
        (6, 4, 9): "repeater[delay=1,facing=east]", (5, 4, 9): "orange_concrete",
    }
    for p in (source, trigger, lock, reader, (6, 4, 9)):
        blocks[lvs.shift(p, lvs.DOWN)] = "gray_stained_glass"
    for y in range(5, 20):
        blocks[8, y, 9] = "observer[facing=up]"
    inputs = {"drive": (5, 18, 7), "clock": (6, 20, 5)}
    if obstacle:
        inputs["other"] = (9, 8, 9)
        blocks[9, 8, 9] = "lever[face=wall,facing=west]"
        blocks[10, 8, 9] = "lime_concrete"
    layout = dict(inputs=inputs, outputs={}, registers={"state": dict(q=source)}, clock="clock")
    nodes = {
        source: Device("source"), trigger: Device("repeater", (source,)),
        old: Device("trapdoor", (trigger,)), reader: Device("compare", (bulb,)),
        bulb: Device("bulb", ((8, 5, 9),)),
    }
    for y in range(5, 20):
        nodes[8, y, 9] = Device("observer", ((8, y + 1, 9),))
    projection = dict(
        format="minechip/address-projection-1", layout_sha256=sha256(_json(sorted(blocks.items()))).hexdigest(),
        rows=[0, 1], period_gt=512, pins=[reader], sources=[(source, "state", 1, 0, 4)],
        devices=[[p, asdict(d)] for p, d in sorted(nodes.items())],
    )
    return layout, blocks, projection


def _contacts(layout, blocks):
    e = address_fast_geometry.ReceiverExtractor(layout, blocks)
    e.trace_devices()
    e.outputs["read"] = (6, 4, 9)
    e.order = tuple(TopologicalSorter(e.inputs_by_device).static_order())
    return e


def test_every_real_output_tail_is_priced_before_moving_a_register():
    base = dict(timing=dict(output_rt=[280, 282, 284], release_rt=216, setup_rt=2))
    suffix = dict(suffix=dict(feedback=dict(delay_rt=[156, 209, 162]),
                              readout=dict(delay_rt=[184, None, None])))
    target = address_fast.ceiling(base, suffix, 238)
    assert target["last_rt"] == 187 and target["old_shortfall_rt"] == 27
    assert target["controlling_bit"] == 1 and target["tail_rt"] == 275
    suffix["suffix"]["readout"]["delay_rt"][0] = 213
    shifted = address_fast.ceiling(base, suffix, 238)
    assert shifted["controlling_bit"] == 0 and shifted["last_rt"] == 185


@pytest.mark.parametrize("obstacle", [False, True])
def test_physical_post_and_all_retained_detectors_have_one_registered_source(obstacle):
    layout, blocks, original = _stage(obstacle=obstacle)
    before = _contacts(layout, blocks)
    selected, analysis = address_fast.columns(original, {"last_rt": 12})
    assert len(selected) == 1 and not analysis["unsupported"]
    item, = selected
    assert item.late_rt == 22 and item.required_rt == 10
    new, plan = address_fast_geometry.install(before, selected, partial=obstacle)
    assert not plan["rejected"]
    report, = plan["accepted"]
    after = _contacts(layout, new)
    counts = address_fast_geometry.verify(before, after, plan)
    assert counts["registers"] == 1
    assert counts["recovered_rt"] == (11 if obstacle else 14)
    assert after.reg["state"]["column_height"] == (4 if obstacle else 1)
    assert after.reg["state"]["q"] == before.reg["state"]["q"]
    first = (8, 20 - report["saving_rt"], 9)
    door = report["door"]
    changed = {tuple(q): d for q, d in original["devices"] if q[1] < first[1] or q[2] == 8}
    changed[door] = asdict(Device("trapdoor", (item.launch,)))
    changed[first] = asdict(Device("wall", (door,)))
    overlay = dict(format="minechip/address-fast-overlay-1",
                   original_layout_sha256=original["layout_sha256"], delta=plan["delta"])
    derived = dict(original, source_layout_sha256=original["layout_sha256"],
                   layout_sha256=sha256(_json(overlay)).hexdigest(),
                   devices=[[q, d] for q, d in sorted(changed.items())])
    witness = address_fast_receipt.shell(blocks, plan["accepted"])
    result = address_fast_receipt.verify(original, derived, plan, witness)
    assert result["actuators"] == 1 and result["post_count"] == report["wall_height"]
    assert address_capture.bounds(derived)["last_rt"] == 22 - report["saving_rt"]
    for direction in (False, True):
        states = ["1", "0", "0", "1", "1", "0"]
        old = short_bank_wave.wave(original, states, reverse=direction)
        updated = short_bank_wave.wave(derived, states, reverse=direction)
        assert [v["final"] for v in old["frames"]] == [v["final"] for v in updated["frames"]]
        assert updated["extra"] == old["extra"] == 0
        assert updated["frames"][0]["events"][0][0] + 2 * report["saving_rt"] == old["frames"][0]["events"][0][0]
    assert address_fast_study._damaged(original, derived, plan, witness)["rule"] == "EDGE.TRAP"
    bad = deepcopy(derived)
    bad["sources"][0] = (item.source, "state", 1, 0, 0)
    with pytest.raises(ValueError, match="verified body"):
        address_fast_receipt.verify(original, bad, plan, witness)


def test_inaccessible_column_is_retained_as_a_physical_rejection():
    layout, blocks, data = _stage(obstacle=True)
    e = _contacts(layout, blocks)
    selected, _ = address_fast.columns(data, {"last_rt": 12})
    new, result = address_fast_geometry.install(e, selected)
    assert new == blocks and not result["accepted"]
    assert result["rejected"][0]["reason"] == "no braced segment meets the demand"
    impossible, analysis = address_fast.columns(data, {"last_rt": 7})
    assert analysis["unsupported"]
    new, result = address_fast_geometry.install(e, impossible, partial=True)
    assert new == blocks and result["rejected"]


@pytest.mark.parametrize("block_below", [False, True])
def test_reextract_actual_pulses_and_reject_a_missing_source_or_wall_support(block_below):
    from tools.hybrid4 import address_fast_source as source

    layout, blocks, original = _stage(obstacle=block_below)
    first = _contacts(layout, blocks)
    chosen, _ = address_fast.columns(original, {"last_rt": 12})
    updated, plan = address_fast_geometry.install(first, chosen, partial=block_below)
    second = _contacts(layout, updated)
    original.update(terminals=[(6, 4, 9)], launch_rt=0)
    for e in (first, second):
        state = e.reg["state"]
        # This is the exact cut at the only real side-locked repeater.
        state.update(open_rt=0, close_rt=4)
        e.inputs_by_device[state["q"]] = ()
        e.order = tuple(TopologicalSorter(e.inputs_by_device).static_order())
    original.update(devices=source._slice(first, original))
    overlay = dict(format="minechip/address-fast-overlay-1",
                   original_layout_sha256=original["layout_sha256"], delta=plan["delta"])
    derived = dict(original, devices=source._slice(second, original, plan["accepted"]),
                   source_layout_sha256=original["layout_sha256"],
                   layout_sha256=sha256(_json(overlay)).hexdigest())
    surface = address_fast_receipt.shell(blocks, plan["accepted"])
    assert address_fast_receipt.verify(original, derived, plan, surface)["actuators"] == 1
    removed = deepcopy(plan)
    index = next(i for i, row in enumerate(removed["delta"]) if row[-1] == "gray_stained_glass")
    del removed["delta"][index]
    with pytest.raises(lvs.RuleError, match="EDGE."):
        address_fast_receipt.verify(original, derived, removed, surface)
    with pytest.raises(ValueError, match="missing|missed|not a unique"):
        source._slice(second, dict(original, sources=[]), plan["accepted"])


def test_refuse_a_forged_single_bit_source_when_its_true_deadline_has_moved():
    _, _, data = _stage()
    missed, evidence = address_fast.columns(data, {"last_rt": 21})
    assert evidence["required"] == 1 and missed[0].required_rt == 1
    none, quiet = address_fast.columns(data, {"last_rt": 22})
    assert not none and quiet["required"] == 0
    with pytest.raises(ValueError, match="incomplete downstream timing table"):
        address_fast.ceiling(
            {"timing": dict(output_rt=[278, 280], release_rt=216, setup_rt=2)},
            {"suffix": {"feedback": dict(delay_rt=[27])}}, 238,
        )
