"""Return-path solver tested against brute-force extraction of full placed grids."""

from copy import deepcopy
import itertools
import json
from pathlib import Path
import shutil

import pytest
from rededa import activity_route, clock_preflight, lvs, optimize, padcheck, rtl, wallgrid, weave

ROOT = Path(__file__).resolve().parents[1]
PDK = weave.load_process(weave.PDK)
native = pytest.mark.skipif(
    not any(shutil.which(k) for k in ("g++", "clang++", "wsl.exe")),
    reason="folded grids need a C++ compiler",
)


@pytest.fixture(scope="module")
def bank():
    graph = rtl.read_design(ROOT / "examples/clocked/bcd_counter.sv", "bcd_counter")
    opt = optimize.Options(mapper="cut4d", grid=(9, 9, 1), schedule="late")
    _, p, result = optimize.search(graph, PDK, opt, [])
    return p, result


def test_turn_requires_two_shared_arms():
    # North and south are unavailable at the head. A forced N-S layer two
    # levels lower requires a four-way junction between the two orientations.
    blocks = {(1, 3, 0): "repeater[facing=south]"}
    assert wallgrid.path(blocks, (0, 0, 0), 4)[:3] == (1, 3, 2)
    # Moving the forced turn right against the head is unrouteable.
    assert wallgrid.path({(1, 4, 0): blocks[1, 3, 0]}, (0, 0, 0), 4) is None
    assert wallgrid.path({}, (0, 296, 0), 319) is None


@pytest.mark.parametrize("side", ["north", "east"])
def test_a_raised_wall_hinge_cannot_share_an_energized_neighbor(side):
    base = (0, 0, 0)
    x, _, z = lvs.SIDE[side]
    assert wallgrid.path({}, base, 8, actuator=side)
    for point, block in (
        ((x, 10, z), "redstone_wall_torch[facing=west]"),
        ((2*x, 9, 2*z), "magenta_concrete"),
        ((2*x, 9, 2*z), f"repeater[facing={side},delay=1]"),
    ):
        assert wallgrid.path({point: block}, base, 8, actuator=side) is None
    assert wallgrid.path({(x, 10, z): "gray_stained_glass"}, base, 8, actuator=side)


def test_does_not_place_through_an_occupied_output_lift():
    assert wallgrid.path({(0, 15, -1): "redstone_torch"}, (0, 0, 0), 14) is None


@native
def test_valid_return_is_equivalent_in_every_current_state(bank):
    original, initial = bank
    p = deepcopy(original)
    info = wallgrid.retrofit(p)
    extraction = lvs.extract(vars(p), p.blocks)
    assert info["converted"] == 4 and info["junctions"] > 0
    assert extraction.stats["materials"]["observer"] == 4
    assert extraction.stats["delay_rt"] < initial.stats["delay_rt"]
    assert padcheck.verify(vars(p), extraction)["nc"] == []
    for value, rst in itertools.product(range(16), range(2)):
        state = {f"q[{i}]": value >> i & 1 for i in range(4)}
        assert extraction.values({"reset": rst}, state) == initial.values({"reset": rst}, state)
    # Physical recognition must not trust an edge list or block annotations.
    unlabelled = {
        k: getattr(p, k) for k in ("inputs", "outputs", "clock", "registers", "oscillator")
    }
    assert lvs.extract(unlabelled, p.blocks).graph == extraction.graph


def timing(stats, basis):
    tree = stats["cts"]
    return 2 * max(tree["min_half_rt"], (stats["delay_rt"] + 16) // 2 if basis == "settled" else 0)


def test_wall_profile_spreads_a_burst_within_each_path_budget():
    jobs = {f"lane{i}": (110, i, [0, 4, 5]) for i in range(4)}
    jobs["idle"] = (1000, 20, [])
    expected = activity_route.balance_walls(jobs, 6, 4)
    assert expected["before"] == 440 and expected["after"] == 110
    assert expected["shifts_rt"] == {"lane1": 1, "lane2": 2, "lane3": 3}
    assert expected == activity_route.balance_walls(dict(reversed(list(jobs.items()))), 6, 4)
    for phases in range(1, 5):
        report = activity_route.balance_walls(jobs, 6, phases)
        assert report["after"] <= report["before"]
        assert all(0 < d <= min(jobs[k][1], phases - 1) for k, d in report["shifts_rt"].items())
    for invalid in [(1, 1, [0, 0]), (0, 0, [0]), (1, -1, [2]), (2, 1, [-1]), (1, 2, [6])]:
        with pytest.raises(ValueError):
            activity_route.balance_walls({"a": invalid}, 6, 4)


@native
def test_wall_output_delay_is_measured_from_voxels_and_does_not_move_clock(bank):
    p = deepcopy(bank[0])
    margins = {}
    _, plan = wallgrid.select_critical(p, "capture", half_rt=200, margins=margins)
    assert len(margins) == 4 and min(margins.values()) >= 3
    assert wallgrid.retrofit(p)["converted"] == 4
    initial = lvs.extract(vars(p), p.blocks)
    assigned = activity_route.stagger_walls(p, margins, 30, "0", 4)
    assert assigned["shifts_rt"] and assigned["after"] < assigned["before"]
    extractor = lvs.Extractor(vars(p), p.blocks)
    after = extractor.extract()
    assert after.graph == initial.graph
    assert timing(after.stats, "capture") <= plan["target_rt"]
    for name, old in initial.stats["clock_paths"].items():
        new = after.stats["clock_paths"][name]
        assert old["master_rt"] == new["master_rt"] and old["slave_rt"] == new["slave_rt"]
        delta = assigned["shifts_rt"].get(name, 0)
        assert new.get("return_shift_rt", 0) == delta
        assert extractor.delay[new["q"]] == 4 + delta
    # Extending the middle repeater instead must still be refused.
    x, y, z = next(iter(p.registers.values()))["slave"]
    p.blocks[x - 2, y, z] = "repeater[delay=3,facing=west]"
    with pytest.raises(lvs.RuleError, match="FF.PATH"):
        lvs.extract(vars(p), p.blocks)


@native
@pytest.mark.parametrize("basis", ["settled", "capture"])
def test_minimum_shaft_count_for_every_budget(bank, basis):
    p, _ = bank
    endpoints = [q["receiver"] for q in p.events]
    alternatives = {}
    for count in range(len(endpoints) + 1):
        for selected in itertools.combinations(endpoints, count):
            copy = deepcopy(p)
            wallgrid.retrofit(copy, set(selected))
            stats = lvs.extract(vars(copy), copy.blocks).stats
            alternatives[frozenset(selected)] = (timing(stats, basis), count)
        best = min(alternatives.values())
        selected, info = wallgrid.select_critical(p, basis, count)
        assert alternatives[frozenset(selected)] == best
        assert (info["target_rt"], info["needed"]) == best


@native
@pytest.mark.parametrize("fault", ["side", "top", "actuator", "door", "observer", "post", "turn"])
def test_geometric_faults_fail_extraction(bank, fault):
    p = deepcopy(bank[0])
    wallgrid.retrofit(p)
    event = p.events[0]
    x, h, z = event["source"]
    b = p.blocks
    if fault == "side":
        del b[x + 1, h, z + 1]
    elif fault == "top":
        b[x, h + 1, z + 1] = "glass"
    elif fault == "actuator":
        del b[x, h, z]
    elif fault == "door":
        b[x, h, z] = b[x, h, z].replace("north", "south")
    elif fault == "observer":
        a, v, c = event["receiver"]
        b[a, v + 1, c] = "observer[facing=down]"
    elif fault == "post":
        del b[x, h - 2, z + 1]
    else:
        pos = next(
            q
            for q, v in b.items()
            if v.startswith(wallgrid.POST) and "north=" in v and "west=" in v
        )
        b[pos] = b[pos].replace("north=low", "north=none")
    with pytest.raises(lvs.RuleError):
        lvs.extract(vars(p), b)


@native
def test_offline_fast_and_partial_budget(tmp_path):
    src = ROOT / "examples/clocked/bcd_counter.sv"
    opts = optimize.Options(mapper="cut4d", grid=(9, 9, 1), schedule="late", objective="speed")
    item = weave.build(src, physical=opts, out=tmp_path / "auto", offline=True)
    d = item["directory"]
    rows = json.loads((d / "candidates.json").read_bytes())
    assert {r["vertical_policy"] for r in rows} == {"column", "critical", "wall"}
    assert sum(bool(r.get("selected")) for r in rows) == 1
    assert item["report"]["core"]["score"] == min(r["score"] for r in rows)
    limited = weave.build(
        src,
        physical=opts,
        out=tmp_path / "partial",
        offline=True,
        return_path="critical",
        wall_budget=1,
    )
    summary = limited["report"]["core"]["wall_timing"]
    assert summary["needed"] <= 1 and summary["achieved_rt"] == summary["target_rt"]
    assert limited["closure"]["formal"]["checked_bits"] == 8


@native
def test_declared_kind_cannot_differ_from_wall(bank):
    p = deepcopy(bank[0])
    wallgrid.retrofit(p)
    e = lvs.Extractor(vars(p), p.blocks)
    s = e.extract().stats
    layout = json.loads(json.dumps({k: getattr(p, k) for k in ("events", "registers")}))
    stats = json.loads(json.dumps(s))
    clock_preflight._bindings(layout, e, stats)
    layout["events"][0]["kind"] = "column"
    with pytest.raises(ValueError):
        clock_preflight._bindings(layout, e, stats)


@native
def test_console_depth_and_clock_sinks():
    graph = rtl.read_design(ROOT / "examples/clocked/shift_lights.sv", "shift_lights")
    opts = optimize.Options(
        mapper="cut4d",
        grid=(34, 20, 8),
        schedule="late",
        cycle="capture",
        console=True,
        console_depth=6,
        clock_source="ring",
    )
    row, p, ex = optimize.search(graph, PDK, opts, [], return_path="wall")
    assert {slot["contact"][2] for slot in p.pads} == {-6}
    assert row["wallgrid"]["converted"] == 8
    assert ex.stats["cts"]["skew_rt"] == 0 and ex.stats["cts"]["sinks"] == 16
    assert padcheck.verify(vars(p), ex)["contacts"] == len(p.pads)


@native
@pytest.mark.parametrize("budget", [-1, 1.5, False])
def test_budget_range(bank, budget):
    with pytest.raises(ValueError, match="budget"):
        wallgrid.select_critical(bank[0], budget=budget)


@native
def test_replay_persists_policy_and_explicit_override(tmp_path):
    src = ROOT / "examples/clocked/bcd_counter.sv"
    options = dict(mapper="cut4d", grid=(9, 9, 1), schedule="late", objective="speed")
    first = weave.build(
        src,
        physical=options,
        out=tmp_path / "base",
        offline=True,
        return_path="critical",
        wall_budget=4,
    )
    checkpoint = first["directory"] / "route.json"
    raw = json.loads(checkpoint.read_bytes())
    assert raw["return_path"] == "critical" and raw["wall_budget"] == 4
    replay = dict(floorplan=str(checkpoint))
    second = weave.build(src, physical=replay, out=tmp_path / "second", offline=True)
    for name in ("physical.json", "route.json", "layout.json"):
        assert json.loads((first["directory"] / name).read_bytes()) == json.loads(
            (second["directory"] / name).read_bytes()
        )
    third = weave.build(
        src, physical=replay, out=tmp_path / "third", offline=True, return_path="column"
    )
    override = json.loads((third["directory"] / "route.json").read_bytes())
    assert override["return_path"] == "column" and "wall_budget" not in override
    assert third["report"]["materials"]["observer"] > second["report"]["materials"]["observer"]


@pytest.mark.parametrize(
    "fault",
    [
        {"return_path": "unknown"},
        {"return_path": "wall", "wall_budget": 7},
        {"return_path": "critical", "wall_budget": -1},
        {"return_path": "critical", "wall_budget": False},
        {"mapping_objective": "unknown"},
    ],
)
def test_invalid_policy_replay(tmp_path, fault):
    from rededa.checkpoint import settings

    p = tmp_path / "route.json"
    rec = dict(
        format="weave/channel-1",
        grid=[9, 9, 1],
        schedule="balanced",
        mapper="cut4d",
        padding=1,
        front=True,
    )
    p.write_text(json.dumps(rec))
    assert settings(p) == rec
    p.write_text(json.dumps({**rec, **fault}))
    with pytest.raises(ValueError, match="checkpoint"):
        settings(p)
