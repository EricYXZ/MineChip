"""Physical frame, independent three-dimensional branch and timing contracts."""

from itertools import product

import pytest

from rededa import fabric, lvs, negotiated
from rededa.pnr import checkpoint, frame_repair, free_route, legalize, local_jog, weave3
from rededa.pnr.voxel import Chip
from rededa.synth.packing import Span
from rededa.synth.weave import PDK, load_process


def _logic(width, name):
    c = fabric.Circuit({f"{name}[{i}]": i + 2 for i in range(width)}, {}, None)
    for j, pin in enumerate(c.inputs.values()):
        n = width + j + 2
        c.gates[n] = fabric.Gate((pin, 2 + (j + 1) % width), bool(j % 2))
        c.outputs[f"{name}_out_{j // 4}[{j % 4}]"] = n
    return c


@pytest.mark.parametrize("width", [2, 9, 16, 47, 126])
def test_frames_include_pin_margin_and_partition_the_actual_grid(width):
    plan = weave3.schedule(_logic(width, "left"))
    other = weave3.schedule(_logic(width, "renamed"))
    frames = list(weave3.frames(plan))
    assert frames == list(weave3.frames(other))
    assert all(a.chunks < b.chunks for a, b in zip(frames, frames[1:]))
    for frame in frames:
        nx, nz, columns = frame.grid
        assert columns == 0
        assert 2 * nx + 2 * frame.west <= frame.width
        assert 2 * nz + frame.north <= frame.depth
        assert frame.width % 16 == frame.depth % 16 == 0
        assert max(frame.width, frame.depth) <= 1.5 * min(frame.width, frame.depth)
        sites = set()
        for region in frame.regions:
            group = set(product(range(region.x0, region.x1), range(region.z0, region.z1)))
            assert group and group.isdisjoint(sites)
            sites.update(group)
        assert sites == set(product(range(nx), range(nz)))


def test_wires_and_constants_have_real_output_landings():
    c = fabric.Circuit({"a": 2}, {}, None, outputs={"z": 2, "one": 1}, ties={1: 1})
    p = weave3.schedule(c)
    assert p.depth == 1 and set(p.rows[-1]) == {1, 2}
    assert all(g.args == (n,) for n, g in p.rows[-1].items())


def _branch(fanout, inv):
    if fanout:
        c = fabric.Circuit(
            {"a": 2}, {}, None, gates={3: fabric.Gate((2,)), 4: fabric.Gate((2,), inv)},
            outputs={"b": 3, "c": 4},
        )
        keys = [[0, 2, 0, 0, 0], [1, 3, 1, 4, 0], [1, 4, 3, 4 + inv, int(inv)]]
    else:
        c = fabric.Circuit(
            {"a": 2, "b": 3}, {}, None, gates={4: fabric.Gate((2, 3), inv)}, outputs={"c": 4}
        )
        keys = [[0, 2, 1, 0, 0], [0, 3, 3, 0, 0], [1, 4, 4, 5 + inv, int(inv)]]
    p = fabric.Plan(c, [dict.fromkeys(c.sources), c.gates], {}, {}, compact=True)
    raw = dict(binding=checkpoint.fingerprint(p), sites={}, keys=keys)
    pack = negotiated.Packed(p, 6, 8, checkpoint=raw, padding=0)
    return Chip(pack, load_process(PDK))


@pytest.mark.parametrize("fanout,inv", tuple(product((True, False), repeat=2)))
def test_local_branch_turns_in_both_axes_shorten_real_paths(fanout, inv):
    chip = _branch(fanout, inv)
    before = lvs.extract(vars(chip), chip.blocks)
    old_vias = {v["start"] for v in chip.vias}
    stats = free_route.route(chip)
    after = lvs.extract(vars(chip), chip.blocks)
    assert stats["fanout_trees" if fanout else "fanin_trees"] == 1
    assert stats["relocated_crossings"] == 2
    assert old_vias.isdisjoint(v["start"] for v in chip.vias)
    assert stats["saved_blocks"] == before.stats["blocks"] - after.stats["blocks"] > 0
    assert before.stats["delay_rt"] == after.stats["delay_rt"]
    assert after.stats["max_dust"] == 0
    for bits in product((0, 1), repeat=len(chip.inputs)):
        pins = dict(zip(chip.inputs, bits, strict=True))
        assert before.values(pins) == after.values(pins)
    # These routes cannot be represented by a single fixed-axis interval.
    at = [q for q, tag in chip.tags.items() if tag.startswith("LOCAL.")]
    assert len({q[0] for q in at}) > 1 and len({q[2] for q in at}) > 1
    damaged = chip.blocks.copy()
    del damaged[next(q for q in at if damaged[q] == "redstone_torch")]
    with pytest.raises(lvs.RuleError, match="SIG.OPEN"):
        lvs.extract(vars(chip), damaged)


def test_local_router_shares_an_inverter_only_after_a_single_driver():
    chip = _branch(True, False)
    # A pre-existing obstruction on the drive plane forces the turn to
    # the collector plane. Its occupancy must survive the transaction.
    obstacle = (2, chip.base, 2)
    chip.put(obstacle, "glass")
    before = lvs.extract(vars(chip), chip.blocks)
    stats = free_route.route(chip)
    after = lvs.extract(vars(chip), chip.blocks)
    assert chip.blocks[obstacle] == "glass"
    assert stats["shared_vias"] == 1
    assert len(chip.vias) == 1 and chip.vias[0]["destinations"] == [3, 4]
    assert before.stats["delay_rt"] == after.stats["delay_rt"]
    for bit in (0, 1):
        assert before.values({"a": bit}) == after.values({"a": bit})


def test_frame_repair_propagates_an_occupied_lane_without_moving_a_terminal():
    c = fabric.Circuit(
        {"a": 2, "b": 3}, {}, None,
        gates={4: fabric.Gate((2,)), 5: fabric.Gate((3,))}, outputs={"f": 4, "g": 5},
    )
    plan = fabric.Plan(c, [dict.fromkeys(c.sources), c.gates], {}, {}, compact=True)
    raw = dict(binding=checkpoint.fingerprint(plan), sites={},
               keys=[[0, 2, 0, 0, 0], [0, 3, 2, 0, 0], [1, 4, 2, 1, 0], [1, 5, 2, 2, 0]])
    p = negotiated.Packed(plan, 5, 5, checkpoint=raw, padding=0)
    p.fixed, p.left = {(0, 2): 0, (0, 3): 2}, {(0, 2): 0, (0, 3): 0}
    p.spans[1, 4] = Span(0, 3, 3, 3)
    p.collisions = 2
    assert legalize.conflicts(p)
    unchanged = p.coord.copy(), p.spans.copy()
    repaired = frame_repair.repair(p)
    assert repaired is not None and not legalize.conflicts(repaired)
    assert repaired.grid == p.grid and repaired.left == p.left and repaired.fixed == p.fixed
    assert (p.coord, p.spans) == unchanged
    chip = Chip(repaired, load_process(PDK))
    actual = lvs.extract(vars(chip), chip.blocks)
    for a, b in product((0, 1), repeat=2):
        assert actual.values({"a": a, "b": b})["outputs"] == {"f": a, "g": b}


def test_frame_with_gated_words_accounts_for_enable_capture_contacts():
    c = fabric.Circuit(
        {"en": 2, "d": 3}, {"a": 4, "b": 5}, "clk",
        gates={6: fabric.Gate((3,)), 7: fabric.Gate((2,)), 8: fabric.Gate((4,)),
               9: fabric.Gate((2,))},
        next={"a": 6, "b": 8}, outputs={"x": 4},
    )
    c.write_enable = {"a": 7, "b": 9}
    plan = weave3.schedule(c)
    for name, node in c.write_enable.items():
        assert node in plan.rows[plan.end(name)]
        assert c.physical_groups[node] == c.physical_groups[c.next[name]]


@pytest.mark.parametrize("part", [0, 1])
def test_maze_avoids_a_fixed_track_in_both_collector_and_drive_plane(part):
    c = fabric.Circuit(
        {"a": 2, "b": 3}, {}, None,
        gates={4: fabric.Gate((2,)), 5: fabric.Gate((3,))}, outputs={"f": 4, "g": 5},
    )
    p = fabric.Plan(c, [dict.fromkeys(c.sources), c.gates], {}, {}, compact=True)
    if part:
        keys = [[0, 2, 1, 4, 0], [0, 3, 1, 2, 0], [1, 4, 4, 1, 0], [1, 5, 2, 1, 0]]
        key, changed = (0, 2), Span(0, 4, 0, 0)
    else:
        keys = [[0, 2, 1, 0, 0], [0, 3, 3, 0, 0], [1, 4, 2, 1, 0], [1, 5, 2, 3, 0]]
        key, changed = (1, 4), Span(1, 5, 5, 5)
    raw = dict(binding=checkpoint.fingerprint(p), sites={}, keys=keys)
    pack = negotiated.Packed(p, 7, 7, checkpoint=raw, padding=0)
    pack.spans[key] = changed
    pack.collisions = 2
    assert len(legalize.conflicts(pack)) == 1
    trial = local_jog.solve(pack)
    assert trial is not None and not legalize.conflicts(trial)
    assert trial.coord == pack.coord and trial.left == pack.left and trial.grid == pack.grid
    assert local_jog.penalty(trial, key, part, 4 if part else 1) == 2
    chip = Chip(trial, load_process(PDK))
    measured = lvs.extract(vars(chip), chip.blocks)
    for a, b in product((0, 1), repeat=2):
        assert measured.values({"a": a, "b": b})["outputs"] == {"f": a, "g": b}
    record = checkpoint.encode(trial, "factor", "weave3", 0)
    restored = negotiated.Packed(p, *record["grid"], checkpoint=record, padding=0)
    assert Chip(restored, load_process(PDK)).blocks == chip.blocks
    broken = chip.blocks.copy()
    del broken[next(q for q, label in chip.tags.items()
                    if label.startswith("JOG.") and broken[q].startswith("repeater"))]
    with pytest.raises(lvs.RuleError, match="SIG.OPEN"):
        lvs.extract(vars(chip), broken)
    record["jogs"][0][-1][1] = (-1, 900)
    with pytest.raises(ValueError, match="detailed route checkpoint"):
        negotiated.Packed(p, *record["grid"], checkpoint=record, padding=0)
