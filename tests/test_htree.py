"""Exercise the low-activity clock in isolation and as a folded physical CPU."""

from __future__ import annotations

from collections import Counter
from itertools import product
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import checkpoint, forest, htree, lvs
from rededa.die import Geometry


def path_costs(tree):
    if not tree.routes:
        assert tree.height == 0 and tree.leaves == (tree.location,)
        return [(tree.location, 0)]
    paths = []
    for child, delay in tree.routes:
        distance = abs(child.location - tree.location)
        stages = htree.stages(distance)
        assert stages <= delay <= 4 * stages and child.height + 1 == tree.height
        paths.extend((x, t + delay) for x, t in path_costs(child))
    assert [x for x, _ in paths] == list(tree.leaves)
    assert {n for _, n in paths} == {tree.cost}
    return paths


@pytest.mark.parametrize("n", [1, 2, 3, 4, 7, 8, 9, 12, 15, 16, 18, 23, 32])
def test_axis_arrival_times_include_incomplete_branches(n):
    x = [j * 12 for j in range(n)]
    z = [j * 8 for j in range(n)]
    for tree in [
        htree.plan_axis([i + 1 for i in x], {i + 7 for i in x}),
        htree.plan_axis([i + 2 for i in z], {i + 1 for i in z}, surface=True),
    ]:
        assert len(path_costs(tree)) == n


def test_routing_planes_and_rise_budget():
    sites = [(x + 1, z + 2) for x, z in list(product(range(0, 96, 12), range(0, 96, 8)))[:-5]]
    x = htree.plan_axis([i for i, _ in sites], {i + 6 for i, _ in sites})
    z = htree.plan_axis([j for _, j in sites], {j - 1 for _, j in sites}, surface=True)
    order, low = htree.schedule(x, z, sites, 24)
    assert htree.schedule(x, z, sites[::-1], 24) == (order, low)
    assert order[-1] == ("Z", 2)
    assert Counter(a for a, _ in order) == {"X": x.height, "Z": z.height}
    assert low < order[0][1]
    for (a, y), (_, up) in zip(order, order[1:]):
        assert up - y >= 2 and (y % 8 in (6, 0)) == (a == "X")
    with pytest.raises(ValueError, match="shallow"):
        htree.schedule(x, z, sites, 2)


def _clock(sites, cross):
    p = Geometry(clock="clk", base=110)
    p.depth = 24
    p.top = p.base + 4 * p.depth
    p.half_rt = 281
    p.pack = SimpleNamespace(
        htree=cross, buried=True, sites=sites, ring=True, console=True, lamp_panel="8x16"
    )
    forest.distribute(p)
    return p


def test_clock_has_fewer_devices_at_same_physical_switches():
    # A ragged 16-column 356-register grid with a different pitch from the
    # published image. Count the devices from blocks, not planner totals.
    sites = {str(i): (i % 16 * 12, i // 16 * 8) for i in range(356)}
    new = _clock(sites, True)
    old = _clock(sites, False)
    assert new.oscillator == old.oscillator and new.pads == old.pads

    def counts(p):
        return Counter(lvs.parse(v)[0] for v in p.blocks.values())

    a, b = counts(old), counts(new)
    for device in ("repeater", "redstone_torch"):
        assert b[device] < a[device]
    assert b["redstone_wall_torch"] == a["redstone_wall_torch"]
    assert b["redstone_wire"] == 0
    for x, z in sites.values():
        for offset, d in ((1, 4), (5, 1)):
            block = new.blocks[x + offset, new.bank_top, z + 1]
            assert block == f"repeater[delay={d},facing=south]"
        assert all((x + 7, y, z + 1) not in new.blocks for y in range(new.base, new.bank_top))


def test_checkpoint_rejects_inconsistent_or_mistyped_htree(tmp_path):
    base = dict(
        format="weave/channel-1",
        mapper="cut4",
        schedule="balanced",
        padding=1,
        grid=[60, 60, 12],
        front=False,
        buried=True,
        htree=True,
    )
    path = tmp_path / "route.json"
    path.write_text(json.dumps(base))
    assert checkpoint.settings(path)["htree"] is True
    for bad in (dict(front=True), dict(buried=False), dict(htree=1), dict(htree="true")):
        path.write_text(json.dumps({**base, **bad}))
        with pytest.raises(ValueError, match="H-tree"):
            checkpoint.settings(path)


def test_rejects_blocked_and_colliding_terminals():
    for points, blocked, surface in [
        ([], set(), False),
        ([1, 3], set(), False),
        ([2, 6], set(), True),
        ([2, 8], {5}, True),
        ([1, 5], {3}, False),
    ]:
        with pytest.raises(ValueError):
            htree.plan_axis(points, blocked, surface=surface)


def test_auto_replay_preserves_actual_clock_connections(tmp_path):
    from rededa import weave
    from rededa.toolchain import compiler_command

    try:
        compiler_command()
    except OSError:
        pytest.skip("a C++ compiler is needed for the initial layout")
    source = Path(__file__).resolve().parents[1] / "examples/clocked/bcd_counter.sv"
    settings = dict(effort="fast", clock_source="ring")
    result = weave.build(
        source,
        out=tmp_path / "new",
        offline=True,
        physical=dict(settings, grid=(20, 20, 2), mapper="factor", cts="htree"),
    )
    restored = weave.build(
        source,
        out=tmp_path / "copy",
        offline=True,
        physical=dict(settings, floorplan=str(tmp_path / "new/route.json")),
    )
    for run in [result, restored]:
        assert run["closure"]["status"] == "LAYOUT_PROVED"
        assert run["report"]["cts"]["skew_rt"] == 0
        assert run["report"]["cts"]["sinks"] == 8
        assert run["report"]["core"]["htree"]["axes"].endswith("Z")
    for filename in ("physical.json", "place.mcfunction", "osc.json"):
        assert (tmp_path / "new" / filename).read_bytes() == (
            tmp_path / "copy" / filename
        ).read_bytes()
