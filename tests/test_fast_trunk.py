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
