"""Routed AND/NAND collector folds with physical subtraction and proof replay."""

from itertools import product
from types import SimpleNamespace

import pytest

from rededa import fabric, lvs, redproof, weave
from rededa.gold import Reference
from rededa.pnr import compact_compound
from rededa.pnr.voxel import Chip
from rededa.synth.packing import Span
from rededa.verify import preview


def _fixture(*, depth=2, reverse=False, side=1, inv=False, width=1, third=False, shelf=False):
    """Use the actual alternating-axis voxel emitter on a small frozen route."""
    ins = {"a": 2, "b": 3}
    if third:
        ins["c"] = 4
    c = fabric.Circuit(ins, {}, None, gates={8: fabric.Gate(tuple(ins.values()), inv)}, outputs={"o": 8})
    rows = [dict.fromkeys(ins.values())]
    rows.extend({v: fabric.Gate((v,)) for v in ins.values()} for _ in range(1, depth))
    rows.append(dict(c.gates))
    plan = fabric.Plan(c, rows, {}, {})
    if shelf:
        plan.returns = {"unused": depth - 1}
    a = 5
    tracks = {2: a, 3: a - side * width, 4: a + side}
    v = 2 if reverse else 10
    back = -1 if reverse else 1
    starts = {2: v - 7 * back, 3: v - 5 * back, 4: v}
    coords, spans, sources, sinks = {}, {}, {}, {}
    for d, row in enumerate(rows):
        for n, gate in row.items():
            k = d, n
            coords[k] = v if d == depth else (tracks if (depth - d) % 2 else starts)[n]
            sources[k] = tuple((d - 1, p) for p in gate.args) if gate else ()
            sinks[k] = []
            for pin in sources[k]:
                sinks[pin].append(k)
            center = coords[d - 1, n] if d and d < depth else 0
            if d == depth:
                center = tracks[4] if third else a
            launch = center + (side if inv and d == depth else 0)
            spans[k] = Span(0, 16, center, launch)
    pack = SimpleNamespace(
        plan=plan, coord=coords, spans=spans, sources=sources, sinks=sinks, left={},
    )
    return Chip(pack, weave.load_process(weave.PDK), base=80)


def _layout(chip):
    return dict(
        format="weave/2", inputs=chip.inputs, outputs=chip.outputs,
        blocks=[[*q, block] for q, block in chip.blocks.items()],
    )


@pytest.mark.parametrize("depth,reverse,side", list(product((2, 3), (False, True), (-1, 1))))
@pytest.mark.parametrize("inv,third", [(False, False), (True, False), (False, True)])
def test_fold_is_smaller_for_both_travel_directions(depth, reverse, side, inv, third):
    chip = _fixture(depth=depth, reverse=reverse, side=side, inv=inv, third=third)
    before = lvs.extract(_layout(chip))
    count = len(chip.vias)
    result = compact_compound.apply(chip)
    assert result["comparators"] == 1 and result["added_rt_bound"] == 1
    assert result["saved_blocks"] == 16
    assert count - len(chip.vias) == result["removed_vias"] == 1
    e = lvs.Extractor(_layout(chip))
    after = e.extract()
    assert len(e.subtract) == 1
    assert before.stats["blocks"] - after.stats["blocks"] == result["saved_blocks"]
    assert before.stats["delay_rt"] <= after.stats["delay_rt"] <= before.stats["delay_rt"] + 1
    assert not after.stats["max_dust"]
    for bits in product((0, 1), repeat=len(chip.inputs)):
        values = dict(zip(chip.inputs, bits))
        expected = dict(o=int(all(bits) ^ inv))
        assert before.values(values) == after.values(values)
        assert after.values(values)["outputs"] == expected


def test_fold_with_a_shelf_two_track_bend_and_independent_proof(tmp_path):
    chip = _fixture(width=2, third=True, shelf=True)
    summary = compact_compound.apply(chip)
    assert summary["saved_blocks"] == 20
    layout = _layout(chip)
    e = lvs.Extractor(layout)
    actual = e.extract()
    ref = Reference(
        {"a": 2, "b": 3, "c": 4}, {"o": 9}, {}, {}, None,
        [(8, "AND", (2, 3)), (9, "AND", (8, 4))], "", "fixture", {},
    )
    proof = redproof.prove(ref, actual.graph, tmp_path)
    assert proof["status"] == "PROVED", proof
    assert redproof.replay(ref, actual.graph, tmp_path) == proof
    for bits in product((0, 1), repeat=3):
        run = preview.preview(layout, inputs=dict(zip(chip.inputs, bits)))
        assert run["final_outputs"] == {"o": int(all(bits))}
    (cmp,) = e.subtract
    bad = lvs.layout_blocks(layout)
    bad[cmp] = bad[cmp].replace("mode=subtract", "mode=compare")
    with pytest.raises(lvs.RuleError, match="SIG.SIDE"):
        lvs.extract(layout, bad)
    bad = lvs.layout_blocks(layout)
    del bad[e.subtract[cmp]]
    with pytest.raises(lvs.RuleError, match="SIG.SUBTRACT"):
        lvs.extract(layout, bad)


def test_preallocated_native_turn_rechecks_adjacent_taps_and_physical_polarity():
    chip = _fixture(width=2, third=True, shelf=True)
    c = chip.pack.plan.c
    c.native_cells = []
    c.native_links = {(2,8)}
    chip.pack.native_turns = compact_compound.reserve(chip.pack)
    assert (2,8) in chip.pack.native_turns
    summary = compact_compound.apply(chip)
    assert summary["proposed_turns"] >= 1 and summary["comparators"] == 1
    graph = lvs.extract(_layout(chip))
    for a,b,c in product((0,1),repeat=3):
        assert graph.values(dict(a=a,b=b,c=c))["outputs"]=={"o":a&b&c}

    changed = _fixture()
    changed.plan.c.native_cells=[]
    changed.pack.native_turns = compact_compound.reserve(changed.pack)
    assert changed.pack.native_turns
    changed.pack.left[1,3] = 9
    original = dict(changed.blocks)
    assert compact_compound.apply(changed)["comparators"] == 0
    assert changed.blocks==original


def test_never_steal_another_tap_or_use_an_occupied_side_lane():
    chip = _fixture()
    chip.pack.left[1, 3] = 9
    original = dict(chip.blocks)
    assert not compact_compound.apply(chip)["comparators"]
    assert chip.blocks == original
    chip.pack.left.clear()
    for z in (11, 13, 15):
        chip.put((9, 84, z), "glass")
    original = dict(chip.blocks)
    assert not compact_compound.apply(chip)["comparators"]
    assert chip.blocks == original
