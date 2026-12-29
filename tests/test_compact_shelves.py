"""Two synchronous capture heights, actual voxel extraction and delay cuts."""

from __future__ import annotations

from copy import deepcopy
from itertools import count, product
import json
from random import Random

import pytest

from rededa import fabric, lvs, negotiated, optimize, weave
from rededa.pnr import checkpoint, compact_route, delay_cut, path_balance, terrace
from rededa.pnr.voxel import Chip


def _matrix(words=16, width=8, control_depth=18):
    ids = count(2)
    pins = {f"d[{i}]": next(ids) for i in range(width)}
    pins.update({f"we[{i}]": next(ids) for i in range(words)})
    state = {f"a[{i}][{j}]": next(ids) for i in range(words) for j in range(width)}
    state["ctl"] = next(ids)
    c = fabric.Circuit(pins, state, "clk")

    def nand(*args):
        n = next(ids)
        c.gates[n] = fabric.Gate(args, True)
        return n

    for i in range(words):
        enable = pins[f"we[{i}]"]
        hold = nand(enable)
        for j in range(width):
            name = f"a[{i}][{j}]"
            c.next[name] = nand(nand(state[name], hold), nand(enable, pins[f"d[{j}]"]))
            if i == 0:
                c.outputs[f"r[{j}]"] = state[name]
    value = state["ctl"]
    for _ in range(control_depth):
        value = nand(value)
    c.next["ctl"] = value
    return c


@pytest.fixture(scope="module")
def packed():
    plan = fabric.plan(_matrix(), "compact")
    opt = optimize.Options(
        mapper="compact",
        schedule="compact",
        grid=(66, 78, 8),
        cts="htree",
        clock_source="ring",
        iters=115,
    )
    p = optimize.run_grid(plan, opt.grid, opt)
    p.tree = p.buried = p.htree = p.ring = True
    p.console, p.console_depth = False, 10
    return p


def test_distinct_landing_levels_and_checkpoint_binding(packed, tmp_path):
    p = packed.plan
    # The register outputs of row 0 escape above the top surface.
    assert len(p.returns) == 120 and p.end("a[0][0]") == p.end("ctl") == p.depth
    assert p.end("a[1][0]") < p.depth and p.distribution["wordline_overrides"] > 0
    assert p.c.next["a[1][0]"] not in p.rows[-1]
    assert all(
        (packed.coord[b], packed.coord[a]) not in blocked
        for (a, b), blocked in terrace.crossings(packed).items()
    )
    doc = checkpoint.encode(packed, "compact", "compact", 1)
    path = tmp_path / "route.json"
    path.write_text(json.dumps(doc))
    new = fabric.plan(_matrix(), "compact")
    replay = negotiated.Packed(new, *doc["grid"], checkpoint=checkpoint.settings(path))
    assert replay.sites == packed.sites and replay.spans == packed.spans
    assert replay.coord == packed.coord and replay.plan.returns == p.returns
    other = deepcopy(new)
    other.returns["a[1][0]"] += 2
    with pytest.raises(ValueError, match="netlist or schedule"):
        negotiated.Packed(other, *doc["grid"], checkpoint=doc)


@pytest.mark.parametrize("ring", [True, False])
def test_unlabelled_shelves_share_a_clock_and_preserve_every_d(ring, packed):
    place = deepcopy(packed)
    place.ring = ring
    chip = Chip(place, weave.load_process(weave.PDK), "pads", 78, 300)
    c = place.plan.c
    pins = {k: getattr(chip, k) for k in ("inputs", "outputs", "clock", "registers", "oscillator")}
    extracted = lvs.extract(pins, chip.blocks)
    tree = extracted.stats["cts"]
    assert tree["sinks"] == 2 * len(c.state) and tree["skew_rt"] == 0
    assert len({r["master"][1] for r in chip.registers.values()}) == 2
    if ring:
        assert tree["feedback_rt"] == path_balance.bounds(place)["column_rt"] + 2
    clocks = terrace.clock_voxels(place.plan, place.sites, chip.palette, c.state)
    assert clocks == {q for q, b in chip.tags.items() if q[2] >= 0 and b in ("CLK.H", "CLK.PHASE")}
    rng = Random(21)
    for word in range(16):
        states = {name: rng.randrange(2) for name in c.state}
        inputs = {f"d[{j}]": rng.randrange(2) for j in range(8)}
        inputs.update({f"we[{i}]": int(i == word) for i in range(16)})
        actual = extracted.values(inputs, states)
        assert actual["outputs"] == {f"r[{j}]": states[f"a[0][{j}]"] for j in range(8)}
        states.update({f"a[{word}][{j}]": inputs[f"d[{j}]"] for j in range(8)})
        assert actual["next"] == states
    # Removing one buried master lock must fail even with a pristine plan.
    x, y, z = chip.registers["a[1][0]"]["master"]
    del chip.blocks[x, y, z + 1]
    with pytest.raises(lvs.RuleError, match="FF.UNLOCKED"):
        lvs.extract(pins, chip.blocks)


@pytest.mark.parametrize("step", [-3, -1, 1, 3])
def test_multi_tap_timing_cut_matches_exhaustive_subset_search(step):
    order = compact_route._Order()
    for value in (3, 4, 4, 5, 8, 10):
        order.var(value)
    order.gap(0, 1, 1)
    order.gap(2, 4, 2)
    order.gap(3, 5, 4)
    spans = [
        ([(0, 1), (1, 0), (2, 0), (4, -1)], 5),
        ([(1, 0), (2, 1), (3, 0)], 2),
        ([(0, 0), (5, 0)], 11),
        ([(3, 0), (4, 0)], 1),
    ]

    def price(values):
        result = 0
        for group, w in spans:
            loc = [values[i] + d for i, d in group]
            result += w * (max(loc) - min(loc))
        return result

    energy = delay_cut._Cost(order.original, step)
    for group, weight in spans:
        energy.span(group, weight)
    chosen, delta = energy.solve({2}, order, 12)
    candidates = []
    for bits in product((0, 1), repeat=len(chosen)):
        values = [x + step * b for x, b in zip(order.original, bits)]
        if bits[2] or min(values) < 0 or max(values) >= 12:
            continue
        if all(values[j] - values[i] >= gap for i, j, gap, _ in order.edges):
            candidates.append(price(values))
    assert price(chosen) == min(candidates) == price(order.original) + delta


@pytest.mark.parametrize("feedback", [False, True])
def test_timing_pass_preserves_spare_and_external_launch_sites(feedback):
    v = 2 if feedback else 3
    c = fabric.Circuit({"d": 3}, {"q": 2}, "clk", next={"q": v}, outputs={"y": 2})
    p = fabric.plan(c, "compact")
    raw = dict(
        binding=checkpoint.fingerprint(p),
        sites={"q": (0, 0)},
        keys=[[0, 2, 0, 2, 0], [0, 3, 1, 4, 0], [1, v, 2, int(not feedback), 0], [2, v, 0, 1, 0]],
    )
    pack = negotiated.Packed(p, 6, 5, 1, checkpoint=raw, padding=0)
    after = path_balance.balance(pack)
    assert after.spans[0, 3].launch == 4 and after.spans[0, 3].hi >= 4
    assert after.path_balance["after_rt"] <= after.path_balance["before_rt"]
    if not feedback:
        assert path_balance.bounds(pack) == dict(fast_rt=0, column_rt=0)
        assert not after.path_balance["moves"]


def test_long_control_cone_limits_clock_compensation():
    from rededa.pnr import compact_schedule

    c = _matrix(8, 16, 40)
    plan = negotiated.prepare_plan(fabric.plan(c, "compact"))
    xs, zs = compact_schedule.sites(list(c.state), 16, 64, 26)
    sites = {name: (2 * xs[j % 16], 2 * zs[j // 16]) for j, name in enumerate(c.state)}
    assert plan.returns and plan.depth - min(plan.returns.values()) <= 12
    palette = weave.load_process(weave.PDK)["palette"]
    assert terrace.clock_voxels(plan, sites, palette, c.state)


def test_reverse_cloning_counts_the_original_fanout():
    from rededa.pnr import panel_distribution

    c = fabric.Circuit({"a": 2}, {}, None)
    c.gates[3] = fabric.Gate((2,))
    for n in range(4, 10):
        c.gates[n] = fabric.Gate((3,))
    for n in range(36):
        c.gates[10 + n] = fabric.Gate((4 + n // 6,))
        c.outputs[str(n)] = 10 + n
    p = fabric.plan(c)
    q = panel_distribution.distribute(p, limit=4)
    assert q.distribution["initial_peak"] == 6
    assert q.distribution["final_peak"] == 4
    assert len(p.rows[2]) == 6 and len(q.rows[2]) == 12


@pytest.mark.parametrize("bad", [-1, 0, 1, 4, True])
def test_infeasible_or_malformed_capture_deadlines_are_rejected(bad):
    from rededa.pnr.schedule import spread

    c = fabric.Circuit(
        {"a": 2},
        {},
        None,
        gates={3: fabric.Gate((2,), True), 4: fabric.Gate((3,), True)},
        outputs={"y": 4},
    )
    plan = fabric.plan(c)
    with pytest.raises(ValueError, match="collector"):
        spread(c, plan.level, plan.uses, plan.depth, deadlines={4: bad})
    assert spread(c, plan.level, plan.uses, plan.depth, deadlines={4: 2})[4] == 2
