"""Clock and captured-Q trunks, extracted without placement or net labels."""

from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from rededa import lvs, redproof, registers
from rededa.gold import Reference
from rededa.pnr import fast_trunk as trunk, presets
from rededa.pnr.die import Geometry
from rededa.pnr.layout import LAMP
from rededa.verify import clock_preflight, fast_trunk, fastline, preview


def _chip(*, fast=True, idle=0, ring=True, balance=0):
    """Three separated DFF shelves and one inter-cluster Q output."""
    p = Geometry(clock="clk", base=100)
    p.depth = 12
    p.front = False
    p.half_rt = 180
    p.pins = {}
    p.pack = SimpleNamespace(
        sites={"q0": (0, 20), "q1": (0, 44), "q2": (0, 68)},
        ring=ring, console=False, lamp_panel=None, fast_trunk=fast,
    )
    p.plan.returns = {"q0": 4, "q1": 8}
    p.stages = [dict(y=p.base + 4 * d + 4 * (d > 4) + 4 * (d > 8)) for d in range(13)]
    p.top = p.stages[-1]["y"]
    p.plan.c.state = {name: 20 + i for i, name in enumerate(p.pack.sites)}
    p.plan.c.outputs = dict(p.plan.c.state)
    for i, (name, (x, z)) in enumerate(p.pack.sites.items()):
        y = p.stages[p.plan.returns.get(name, p.depth)]["y"]
        p.solid((x, y, z), "input")
        p.inputs[f"d{i}"] = (x - 1, y, z)
        p.put(p.inputs[f"d{i}"], "lever[face=wall,facing=west]")
    trunk.distribute(p, balance_rt=balance)
    registers.bank_tiles(p)
    p.outputs = {name: p.pins[v] for name, v in p.plan.c.outputs.items()}
    start = (7, p.bank_top, 68)
    end = (76, p.bank_top + 4, 68)
    trunk.cross_q(p, start, end, idle=idle, rail=fast)
    p.diode((77, end[1], 68), (1, 0))
    p.outputs["bus"] = (78, end[1], 68)
    p.put(p.outputs["bus"], LAMP)
    if idle:
        presets.apply(p, {"q2": 1})
    return p


def _layout(chip):
    raw = chip.layout("trunk")
    if chip.oscillator:
        raw["oscillator"] = chip.oscillator
    if hasattr(chip, "initial_state"):
        raw.update(initial_state=chip.initial_state, idle_state=chip.idle_state)
    # Erase every ownership label and freeze coordinates as on-disk arrays.
    raw["blocks"] = [row[:4] for row in raw["blocks"]]
    return json.loads(json.dumps(raw))


def test_full_tuning_range_and_bounded_sections():
    for n in range(2, 161):
        for t in range(trunk.span_delay(n), (n + 1) // 2 + 1):
            k, parts, chosen = trunk._plan(n, t, True)
            assert chosen == t
            if parts:
                assert 2 <= min(parts) <= max(parts) <= 9
                assert sum(parts) + 2 * len(parts) + 3 + (2 * k - 1) == n
                assert k <= t - 1 - len(parts) <= 4 * k
            else:
                assert k == (n + 1) // 2
    for delay in (-1, 0, 1, 2, 17, True):
        with pytest.raises(ValueError):
            trunk._plan(8, delay, True)
    assert trunk.span_delay(229) == 23
    assert trunk.span_delay(229, rail=False) == 115


def test_interior_step_avoids_the_copy_and_preserves_north_controls(monkeypatch):
    pack = SimpleNamespace(
        sparse=True, console=True, sites={"local": (32, 24)}, lower_pins={"local": (38, 24)},
        branch_names={"local"}, areas={"bank": SimpleNamespace(z=44)},
    )
    planning = SimpleNamespace(pack=pack, clock_shift=2, plan=SimpleNamespace(c=SimpleNamespace()))
    assert trunk._inboard(planning, 37, -6, 81, 44, 54) == (38, 33)
    assert trunk._inboard(planning, 37, -6, 81, 44, 0) == (-6, None)
    # Exercise the real STEP bend, fixed north pads, oscillator and locks.
    source = trunk._source

    def inboard(p, ax, north, **kwargs):
        p.pack.console = p.pack.distributed_io = True
        kwargs["step_lane"] = ax.location - 4
        return source(p, ax, north + 10, **kwargs)

    monkeypatch.setattr(trunk, "_source", inboard)
    chip = _chip(fast=False)
    x, y, _ = chip.oscillator["root"]
    assert chip.oscillator["clock"] == (x - 2, y, -18)
    assert chip.oscillator["run"] == (x + 3, y, -18)
    assert (x - 2, y, -8) not in chip.blocks
    layout = _layout(chip)
    actual = lvs.extract(layout)
    assert actual.stats["cts"]["skew_rt"] == 0
    blocks = lvs.layout_blocks(layout)
    del blocks[x - 3, y, -15]
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, blocks)


def test_long_ring_folds_inside_a_narrow_frame_without_changing_the_period(monkeypatch):
    source = trunk._source

    def narrow(p, ax, north, **kwargs):
        p.pack.sparse = p.pack.console = p.pack.distributed_io = True
        p.pack.grid = (11, 40)
        return source(p, ax, north, **kwargs)

    monkeypatch.setattr(trunk, "_source", narrow)
    chip = _chip(fast=False)
    path = [v for v in chip.blocks if chip.tags[v] == "OSC"]
    assert max(v[0] for v in path) < 22
    assert chip.oscillator["period_gt"] == 4 * 180
    actual = lvs.extract(_layout(chip))
    assert actual.stats["cts"]["source"]["period_gt"] == 4 * 180
    assert actual.stats["cts"]["skew_rt"] == 0


def test_inboard_position_checks_the_second_bend_of_a_folded_ring():
    pack = SimpleNamespace(
        sparse=True, console=True, distributed_io=True, grid=(40, 39),
        sites={"source": (60, 18)}, lower_pins={"source": (64, 18)},
        branch_names={"source"}, areas={"bank": SimpleNamespace(z=20)},
    )
    planning = SimpleNamespace(pack=pack, clock_shift=2, plan=SimpleNamespace(c=SimpleNamespace()),
                               half_rt=372)
    # The second bend at x=63 crosses the copy shaft at (63, 19) if
    # the north edge is shifted all the way to z=14.
    front, _ = trunk._inboard(planning, 41, -6, 80, 40, 50)
    assert front < 14
    pack.branch_names = set()
    assert trunk._inboard(planning, 41, -6, 80, 40, 50)[0] == 14


@pytest.mark.parametrize("idle", [0, 1])
@pytest.mark.parametrize("ring", [False, True])
def test_frozen_tiers_timing_and_arbitrary_q_equivalence(idle, ring, tmp_path):
    chip = _chip(idle=idle, ring=ring)
    layout = _layout(chip)
    e = lvs.Extractor(layout)
    actual = e.extract()
    baseline = lvs.extract(_layout(_chip(fast=False, idle=idle, ring=ring)))
    cts = actual.stats["cts"]
    assert cts["skew_rt"] == 0 and cts["sinks"] == 6
    assert cts["insertion_rt"] < baseline.stats["cts"]["insertion_rt"]
    assert cts["insertion_rt"] == chip.clock_schedule["insertion_rt"]
    assert actual.stats["rail_blocks"] > 0 and not actual.stats["max_dust"]
    assert {path["domain"] for path in e.rail_links.values()} == {"clock", "state"}
    assert len(chip.clock_schedule["tiers"]) == 3
    clock_preflight._bindings(layout, e, json.loads(json.dumps(actual.stats)))
    opts = dict(objective="wallclock", max_peak_per_gt=100)
    reach = fast_trunk.spans(e, opts)
    checks = fastline.guard(e, 2 * chip.half_rt, reach)
    assert checks["status"] == "PASS" and checks["links"].keys() == reach.keys()
    for bad in ({}, dict(objective="speed"), dict(max_peak_per_gt=None)):
        with pytest.raises(lvs.RuleError, match="TRUNK.OBJECTIVE"):
            fast_trunk.spans(e, {**opts, **bad} if bad else {})
    state = {f"q{i}": 20 + i for i in range(3)}
    gold = Reference(
        {f"d{i}": 10 + i for i in range(3)}, {**state, "bus": state["q2"]}, state,
        {f"q{i}": 10 + i for i in range(3)}, "clk", [], "", "fixture", {},
        initial_state={"q2": 1} if idle else {},
    )
    proof = redproof.prove(gold, actual.graph, tmp_path)
    assert proof["status"] == "PROVED", proof
    assert redproof.replay(gold, actual.graph, tmp_path) == proof
    # Verify the comparator and idle polarity at both ends, including a
    # repeated level, both source edges and a sustained manually held clock.
    hold = actual.stats["settle_gt"] + 8
    word = 1 - idle
    stimulus = [
        dict(gt=i * hold, inputs=values) for i, values in enumerate([
            {"d2": word}, {"clk": 1}, {"clk": 1}, {"clk": 0},
            {"clk": 1}, {"clk": 0}, {"d2": idle}, {"clk": 1}, {"clk": 0},
        ])
    ]
    result = preview.preview(layout, stimulus=stimulus, until=10 * hold)
    assert not result["warning_counts"]
    assert result["final_outputs"]["bus"] == result["final_outputs"]["q2"] == idle
    bus = [row["signals"]["bus"] for row in result["samples"]]
    assert [b for a, b in zip(bus, bus[1:]) if b != a] == [15 * word, 15 * idle]


def test_reject_glitching_cone_adjacent_driver_and_false_phase():
    layout = _layout(_chip())
    graph = lvs.extract(layout).graph
    link = next(v for v in graph["rail_paths"].values() if v["domain"] == "state")
    bad = deepcopy(layout)
    x, y, z = link["source"]
    pin = [x - 1, y, z - 1]
    bad["inputs"]["hazard"] = pin
    bad["blocks"].append([*pin, "lever[face=wall,facing=north]"])
    with pytest.raises(lvs.RuleError, match="TRUNK.GLITCH"):
        lvs.extract(bad)
    bad = deepcopy(layout)
    x, y, z = link["segments"][0]["rails"][0]
    pin = [x, y, z + 2]
    bad["inputs"]["hazard"] = pin
    bad["blocks"].extend([
        [x, y, z + 1, "red_concrete"], [*pin, "lever[face=wall,facing=south]"],
    ])
    with pytest.raises(lvs.RuleError, match="RAIL.SOURCE"):
        lvs.extract(bad)
    for point, raw in (
        (link["reader"], "comparator[facing=west,powered=true]"),
        (link["bulb"], "waxed_copper_bulb[lit=true]"),
        (link["segments"][0]["observer"], "observer[facing=east]"),
        (link["segments"][0]["rails"][0], "powered_rail[shape=north_south]"),
    ):
        blocks = lvs.layout_blocks(layout)
        blocks[tuple(point)] = raw
        with pytest.raises(lvs.RuleError):
            lvs.extract(layout, blocks)


def test_feed_lower_copper_bank_and_restore_captured_data():
    from rededa.pnr.near_bank import make_toggle

    chip = _chip(balance=4)
    root, _ = chip.clock_stem
    socket = 62, 32, 50
    path = trunk.port_delay(root, socket)
    pad = chip.clock_schedule["insertion_rt"] - path - 6
    assert pad >= 4
    bank = make_toggle(q_y=socket[1] + 6, clock_pad_rt=pad)

    def moved(q):
        return tuple(v + t - s for v, t, s in zip(q, socket, bank.inputs["clk"], strict=True))

    for point, raw in bank.blocks.items():
        chip.put(moved(point), raw)
    chip.registers["toggle_q"] = {
        k: moved(v) if k != "storage" else v for k, v in bank.registers["q"].items()
    }
    assert trunk.connect_port(chip, socket) == path
    x, y, z = moved(bank.inputs["toggle"])
    chip.inputs["toggle"] = (x, y, z - 1)
    chip.put(chip.inputs["toggle"], "lever[face=wall,facing=north]")
    x, y, z = start = moved(bank.outputs["dout"])
    trunk.cross_q(chip, start, (x + 49, y + 4, z))
    chip.diode((x + 50, y + 4, z), (1, 0))
    chip.outputs["toggle_out"] = (x + 51, y + 4, z)
    chip.put(chip.outputs["toggle_out"], LAMP)
    layout = {**_layout(chip), "near_banks": True}
    actual = lvs.extract(layout)
    assert actual.stats["cts"]["skew_rt"] == 0
    assert actual.stats["cts"]["sinks"] == 7
    assert actual.stats["cts"]["insertion_rt"] == chip.clock_schedule["insertion_rt"]
    assert sum(v["domain"] == "clock" for v in actual.graph["rail_paths"].values()) >= 3
    assert sum(v["domain"] == "state" for v in actual.graph["rail_paths"].values()) == 2
    for n in (1, 2):
        run = preview.preview(layout, inputs={"toggle": 1}, steps=n)
        assert run["final_outputs"]["toggle_out"] == n % 2


def _folded_shelves(*, archived=False, balance=0, reserve=False):
    """Interleave the two shelf populations so each tree is genuinely pruned."""
    from rededa.pnr import gated_word

    p = Geometry(clock="clk", base=30)
    p.depth, p.half_rt, p.front, p.pins = 12, 180, False, {}
    p.pack = SimpleNamespace(
        plan=p.plan, sites={}, ring=False, console=False, lamp_panel=None, fast_trunk=False,
        sparse=True, clock_root_y=10,
    )
    if archived:
        p.pack.planar_clock = False
    p.plan.returns = {}
    c = p.plan.c
    c.register_pitch, c.cluster_cover = 6, "native"
    c.partition = SimpleNamespace(banks=())
    c.ingress = SimpleNamespace(inputs={}, outputs={}, gates={})
    p.stages = [dict(y=p.base + 4 * d + 4 * (d > 6)) for d in range(p.depth + 1)]
    p.top = p.stages[-1]["y"]
    for i in range(16):
        row, col = divmod(i, 4)
        name = f"q[{i}]"
        c.outputs[name] = c.state[name] = i
        x, z = p.pack.sites[name] = 8 + 6 * col, 12 + 6 * row
        layer = p.plan.returns[name] = 6 if (col + row) % 2 else p.depth
        y = p.stages[layer]["y"]
        p.solid((x + 2, y, z), "input")
        p.inputs[f"d[{i}]"] = (x + 2, y - 1, z)
        p.put(p.inputs[f"d[{i}]"], "lever[face=ceiling,facing=north]")
    gated_word.prepare(p)
    if reserve:
        p.clock_corridors = set()
    trunk.distribute(p, balance_rt=balance)
    registers.bank_tiles(p)
    p.outputs = {name: p.pins[v] for name, v in c.outputs.items()}
    return p


def test_fork_packing_preserves_timing_tuning_and_two_physical_phases():
    from rededa.pnr import clock_planes

    original = _folded_shelves(archived=True)
    folded = _folded_shelves(reserve=True)
    assert not clock_planes.enabled(original.pack) and clock_planes.enabled(folded.pack)
    assert all("folded" in t for t in folded.clock_schedule["tiers"])
    assert folded.registers == original.registers
    assert len(folded.blocks) < len(original.blocks)
    old = lvs.extract(_layout(original))
    occupied = folded.blocks.keys() | folded.clock_corridors
    for balance in (0, 1, 7, 12):
        chip = _folded_shelves(balance=balance)
        assert chip.blocks.keys() <= occupied
        layout = _layout(chip)
        actual = lvs.extract(layout)
        cts = actual.stats["cts"]
        assert cts["skew_rt"] == 0 and cts["sinks"] == 32
        assert cts["insertion_rt"] == old.stats["cts"]["insertion_rt"] + balance
        bits = {f"d[{i}]": i % 2 for i in range(16)}
        assert actual.values(bits, dict.fromkeys(layout["registers"], 0))["next"] == {
            f"q[{i}]": i % 2 for i in range(16)
        }
    with pytest.raises(ValueError, match="tuning range"):
        _folded_shelves(balance=13)
    pos = next(pt for pt, raw in folded.blocks.items()
               if folded.tags[pt] == "CLK.H" and pt[1] == folded.top + 2
               and raw.startswith("repeater[delay=1"))
    layout = _layout(folded)
    broken = lvs.layout_blocks(layout)
    broken[pos] = broken[pos].replace("delay=1", "delay=2")
    assert lvs.extract(layout, broken).stats["cts"]["skew_rt"] == 1
    del broken[pos]
    with pytest.raises(lvs.RuleError):
        lvs.extract(layout, broken)


def test_clock_budget_bounds_real_bank_skew_before_and_after_read_placement(monkeypatch):
    from rededa.pnr import clock_planes, near_place

    p = _folded_shelves()
    geometry = trunk._geometry(p)
    assert clock_planes.adjustment_limit(p, geometry, 12) == 12
    p.plan.c.partition.banks = (object(),)
    p.pack.grid, p.pack.columns = (24, 24), 4
    area = SimpleNamespace(plane=-16, y=0, input=lambda pin: (35, 0, 36),
                           spec=SimpleNamespace(clock_delay_rt=0))
    banks = {"arbitrary": area}
    monkeypatch.setattr(near_place, "regions", lambda c, grid: banks)
    for expected, delay in ((0, 0), (0, 19), (1, 20), (7, 26), (12, 31), (12, 40)):
        area.spec.clock_delay_rt = delay
        # Pre-attachment replay uses the same immutable clock socket.
        assert not hasattr(p.pack, "areas")
        assert clock_planes.adjustment_limit(p, geometry, 12) == expected
        p.pack.areas = banks
        assert clock_planes.adjustment_limit(p, geometry, 12) == expected
        del p.pack.areas
