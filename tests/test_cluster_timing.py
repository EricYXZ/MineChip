"""Whole-path routing, fixed physical pins and multi-deck launch timing."""

from copy import deepcopy
from itertools import product
from random import Random
from types import SimpleNamespace

import pytest

from rededa import checkpoint, fabric, lvs, negotiated, weave
from rededa.pnr import cluster_timing as timing
from rededa.pnr import compact_route, near_bank, near_bank_lvs, near_place, terrace
from rededa.pnr.voxel import Chip
from rededa.synth.packing import Span


def _board(*, obstruct_cap=False):
    """Two independently clocked heights, one deliberately circuitous route."""
    c = fabric.Circuit({}, {"lo": 2, "hi": 3}, "clk", outputs={"a": 2, "b": 3})
    rows = [dict.fromkeys(c.state.values())]
    points = [
        (10, 4),
        (11, 7),
        (20, 18),
        (18, 19),
        (16, 10),
        (17, 8),
        (18, 18),
        (20, 17),
        (10, 9),
        (13, 17),
        (11, 6),
        (12, 8),
        (8, 4),
    ]
    if obstruct_cap:
        # Pass HI through the free opening next to LO's actuator.
        points[6], points[7] = (18, 0), (4, 17)
    keys = [[0, 2, 0, 2, 0], [0, 3, 4, 10, 0]]
    for d in range(1, 13):
        row = {}
        for bit in (2, 3):
            if bit == 2 and d > 6:
                continue
            node = 10 * d + bit
            bend = {2: 1, 5: -1}.get(d, 0) if bit == 3 else 0
            row[node] = c.gates[node] = fabric.Gate((node - 10,), bool(bend))
            x, z = points[d] if bit == 3 else (0, 0)
            keys.append([d, node, x if d % 2 else z, z if d % 2 else x, bend])
        rows.append(row)
    c.next = {"lo": 62, "hi": 123}
    plan = fabric.Plan(c, rows, {}, {}, returns={"lo": 6})
    raw = dict(binding=checkpoint.fingerprint(plan), sites={"lo": (0, 0), "hi": (16, 8)}, keys=keys)
    pack = negotiated.Packed(plan, 24, 22, 1, padding=0, checkpoint=raw)
    pack.ring = pack.tree = pack.htree = pack.buried = pack.fast_trunk = True
    pack.console = False
    return pack


@pytest.mark.parametrize("wire_only", (False, True))
def test_traceback_reduces_the_actual_voxel_feedback_without_changing_state(wire_only):
    first = _board()
    original = deepcopy((first.coord, first.left, first.fixed, first.spans, first.sites))
    after = timing.improve(first, rounds=6, wire_only=wire_only)
    assert (first.coord, first.left, first.fixed, first.spans, first.sites) == original
    assert first.left == after.left and first.fixed == after.fixed and first.sites == after.sites
    assert after.coord == timing.improve(first, rounds=6, wire_only=wire_only).coord
    assert after.cluster_timing["after_rt"] < 0.7 * after.cluster_timing["before_rt"]
    assert after.cluster_timing["geometric_min_rt"] <= after.cluster_timing["after_rt"]
    assert compact_route._steps(after) == after.cluster_timing["after_steps"]
    assert compact_route._steps(after) < compact_route._steps(first)
    observed = []
    for pack in (first, after):
        terrace.clear(pack, replay=True)
        chip = Chip(pack, weave.load_process(weave.PDK), base=100, half_rt=300)
        physical = lvs.extract(vars(chip), chip.blocks)
        cts = physical.stats["cts"]
        assert cts["skew_rt"] == 0 and cts["sinks"] == 4
        q_rt = {
            name: 3 + reg["column_height"] for name, reg in physical.stats["clock_paths"].items()
        }
        paths = timing.Paths(pack, timing.launches(pack, q_rt=q_rt))
        assert cts["feedback_rt"] == paths.worst()
        observed.append(cts["feedback_rt"])
        for a, b in product((0, 1), repeat=2):
            state = {"lo": a, "hi": b}
            assert physical.values({}, state=state) == dict(outputs=dict(a=a, b=b), next=state)
    assert observed[1] < observed[0]


def test_cap_repair_bypasses_a_real_obstruction_and_keeps_all_sockets():
    from rededa.pnr import wallgrid

    first = _board(obstruct_cap=True)
    fixed = deepcopy((first.coord, first.sites, first.fixed, first.left))
    after = timing.repair_caps(first, slack_rt=0)
    assert fixed == (first.coord, first.sites, first.fixed, first.left)
    assert after.cap_repair["before"] == 1
    assert after.cap_repair["remaining"] == 0 and after.guard_caps
    assert (first.sites, first.fixed, first.left) == (after.sites, after.fixed, after.left)
    assert timing.Paths(after).worst() <= timing.Paths(first).worst()
    for pack, count in ((first, 1), (after, 2)):
        chip = Chip(pack, weave.load_process(weave.PDK), base=100, half_rt=300)
        assert wallgrid.retrofit(chip)["converted"] == count
        extracted = lvs.extract(vars(chip), chip.blocks)
        assert extracted.stats["cts"]["skew_rt"] == 0
        for lo, hi in product(range(2), repeat=2):
            bits = {"lo": lo, "hi": hi}
            assert extracted.values({}, state=bits)["next"] == bits


def test_wire_floor_matches_exhaustive_interval_network():
    rng = Random(325)
    for _ in range(72):
        n, width = 4, 4
        groups = [
            [
                tuple(sorted((rng.randrange(width), rng.randrange(width))))
                for _ in range(rng.randrange(3))
            ]
            for _ in range(n)
        ]
        links = [None] + [
            None
            if rng.randrange(2)
            else tuple(sorted((rng.randrange(width), rng.randrange(width))))
            for _ in range(n - 1)
        ]
        fixed = {i: rng.randrange(width) for i in range(n) if not rng.randrange(5)}

        def length(points):
            total = 0
            for i, t in enumerate(points):
                total += sum(max(t, b) - min(t, a) for a, b in groups[i])
                if i:
                    pins = [points[i - 1], t, *(links[i] or ())]
                    total += max(pins) - min(pins)
            return total

        expect = min(
            length(x)
            for x in product(range(width), repeat=n)
            if all(x[i] == p for i, p in fixed.items())
        )
        assert timing._floor(width, groups, links, fixed) == expect


def test_linear_tap_transform_matches_exhaustive_costs():
    rng = Random(18)
    for n in range(2, 24):
        for inv in (False, True):
            for _ in range(10):
                inputs = {
                    i: rng.randrange(9) * timing._RT + rng.randrange(4)
                    for i in range(n)
                    if rng.randrange(2)
                }
                free = rng.randrange(1 << n)
                fixed = [rng.randrange(n) for _ in range(rng.randrange(4))]
                if fixed:
                    lo, hi = timing._window((1 << n) - 1 - free, min(fixed), max(fixed), n - 1)
                    free = timing._bits(lo, hi) if lo <= hi else 0
                got = timing._travel(
                    inputs, free, min(fixed, default=n), max(fixed, default=-1), n, inv
                )
                for t in range(n):
                    choices = []
                    for i, start in inputs.items():
                        pins = [*fixed, i]
                        if inv and min(pins) <= t <= max(pins):
                            continue
                        span = [*pins, t]
                        mask = timing._bits(min(span), max(span))
                        if mask & free == mask:
                            value = start + abs(t - i) * timing._RT + max(span) - min(span)
                            choices.append((value, i))
                    assert got.get(t) == min(choices, default=None)


def test_late_sram_launch_at_each_dout_matches_a_separate_voxel_walk():
    master = near_bank.make(range(4), width=4, q_y=40)
    area = near_place.Region("mem", 0, -36, 60, near_bank.plan(range(4), width=4, q_y=-36))
    verified, _ = near_bank_lvs._probe(master)
    names = list(master.outputs)
    bank = SimpleNamespace(name="mem", rows=range(4), outputs=lambda: names, pin=lambda s: s)
    q = {"x": 5, "y": 26}
    ingress = SimpleNamespace(
        plan=SimpleNamespace(
            depth=0,
            c=SimpleNamespace(inputs={"x": 1, "y": 2}, outputs={"raddr[0]": 1, "raddr[1]": 2}),
        ),
        keys=[(0, 1), (0, 2)],
        left={(0, 1): 0, (0, 2): 0},
        spans={(0, i): Span(0, 0, 0, 0) for i in (1, 2)},
    )
    pack = SimpleNamespace(
        plan=SimpleNamespace(
            c=SimpleNamespace(
                partition=SimpleNamespace(banks=[bank]), read_pins=dict(zip(names, range(4)))
            )
        ),
        ingress=ingress,
        areas={"mem": area},
        lower_targets={f"raddr[{i}]": (18 - 4 * i, 48) for i in range(2)},
        read_lanes={s: (32 + 4 * i, 64 + 2 * i) for i, s in enumerate(names)},
    )
    predicted = dict(timing._banks(pack, q, 106))
    # A real lower output takes 39 RT to the address socket (66-high rise
    # with two side torches, followed by ten blocks of straight approach).
    pins = {"raddr[0]": q["x"] + 3 + 39, "raddr[1]": q["y"] + 3 + 39}
    arrival = {}
    for p in verified.order:
        if p in verified.inputs:
            arrival[p] = pins.get(verified.inputs[p], 0)
        elif p in verified.qpins:
            arrival[p] = 5
        else:
            arrival[p] = max((arrival[v] for v in verified.inputs_by_device[p]), default=0)
            arrival[p] += verified.delay.get(p, 0)
    for i, name in enumerate(names):
        assert predicted[0, i] == arrival[verified.outputs[name]] + 16 + i


@pytest.mark.parametrize("n", [0, -1, 3.5, True])
def test_round_budget_is_explicit(n):
    with pytest.raises(ValueError):
        timing.improve(_board(), rounds=n)
