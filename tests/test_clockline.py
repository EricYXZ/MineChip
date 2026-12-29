"""Launch, transport, pulse recovery, lock timing, and evidence for remote clocks."""

from __future__ import annotations

from io import StringIO
from pathlib import Path
import csv
import json

import pytest

from minechip.circuit_sim import Circuit
from minechip.compare import compare
from rededa import anvil, checkpoint, closure, delivery, evidence_audit, lvs, optimize, rtl, weave
from rededa.verify.clockline import audit_oscillator

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "clocked"


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_bytes())


@pytest.fixture(scope="module")
def manual(tmp_path_factory):
    folder = tmp_path_factory.mktemp("clock-manual")
    weave.build(
        EXAMPLES / "gated_bit.sv",
        out=folder,
        physical=dict(
            io="rail", input_span=7, clock_span=69, effort="fast", clock_source="external"
        ),
    )
    return folder


@pytest.fixture(scope="module")
def pair(tmp_path_factory):
    root = tmp_path_factory.mktemp("clock-pair")
    for line in ("pads", "rail"):
        weave.build(
            EXAMPLES / "bcd_counter.sv",
            out=root / line,
            return_path="wall",
            auto_edges=6,
            physical=dict(
                clock_source="ring",
                clock_span=69,
                clock_line=line,
                effort="fast",
                cycle="capture",
                objective="throughput",
            ),
        )
    return root / "pads", root / "rail"


def test_manual_clock_separates_data_and_restores_each_phase(manual, tmp_path):
    project = Circuit.load(manual)
    timing = read(manual, "closure")["timing"]
    links = timing["rail_check"]["links"]
    assert {k: v["span"] for k, v in links.items()} == {"clk": 69, "en": 7, "d": 7}
    report = timing["clock_check"]
    assert report["trunk_gt"] == 14 and report["lock_drivers"] == 2
    assert report["edges"] == 4 and report["watches"] == 10
    layout = read(manual, "layout")
    trunk = read(manual, "physical")["clock_link"]
    assert [p["gt"] for p in trunk["probes"] if p["kind"] == "observer"] == list(range(2, 14, 2))
    assert layout["inputs"]["d"][0] == -12
    hold = timing["sample_gt"]
    stimulus = [
        (0, dict(en=1, d=1)),
        (1, dict(clk=1)),
        (2, dict(d=0)),
        (3, dict(clk=0)),
        (4, dict(en=0)),
        (5, dict(clk=1)),
        (6, dict(clk=0)),
    ]
    trace = project.ticks(
        stimulus=[dict(gt=t * hold, inputs=pins) for t, pins in stimulus],
        probes=[p["pos"] for p in trunk["probes"]],
        until=7 * hold,
    )
    assert trace["warning_counts"] == {} and trace["final_outputs"] == {"q": 1}
    assert trace["changes_by_kind"]["observer"] == 2 * (4 * 6 + 4 + 1)
    assert (
        delivery.export(manual, dest=tmp_path / "rotated", rotate=270)["transform_lvs"]["status"]
        == "PASS"
    )


def test_manual_evidence_requires_both_edges_and_no_duplicate_write(manual):
    circuit = evidence_audit.Circuit(read(manual, "layout"))
    cases = [("110", "0", "0"), ("111", "1", "1"), ("101", "1", "1"), ("100", "1", "1")]
    plan = circuit.predict(cases, ("000", "0", "0"))
    up, held, down = [plan.events(i) for i in (1, 2, 3)]
    assert not held
    for changes, lit in [(up, "true"), (down, "false")]:
        for j in range(6):
            assert changes[2 * j + 2, f"W{j}"][2]["powered"] == "true"
            assert changes[2 * j + 4, f"W{j}"][2]["powered"] == "false"
        assert changes[12, "W6"][2] == dict(lit=lit, powered="true")
        assert changes[14, "W6"][2] == dict(lit=lit, powered="false")
        assert changes[14, "W7"][2]["powered"] == lit


def test_clock_trunk_not_an_arbitrary_data_receiver(manual):
    layout = read(manual, "layout")
    path = read(manual, "physical")["rail_paths"]["clk"]
    for pos, raw in [
        (path["source"], "lever[face=wall,facing=north,powered=true]"),
        (path["segments"][1]["rails"][0], "powered_rail[shape=east_west]"),
        (path["segments"][3]["observer"], "observer[facing=south]"),
        (path["bulb"], "waxed_copper_bulb[lit=true]"),
        (path["reader"], "comparator[facing=north,powered=true]"),
    ]:
        blocks = lvs.layout_blocks(layout)
        blocks[tuple(pos)] = raw
        with pytest.raises(lvs.RuleError):
            lvs.extract(layout, blocks)
    for link in [None, dict(span=68, line="rail"), dict(span=69, line="pads")]:
        with pytest.raises(lvs.RuleError, match="RAIL.PIN|CLK.SPAN"):
            lvs.extract({**layout, "clock_link": link})


def test_ring_period_speedup_and_binding(pair):
    pads, rail = pair
    result = compare(pads, rail, matched=True)
    assert result["delta"]["delay_rt"] == -27
    assert result["delta"]["board_period_gt"] < 0
    assert result["delta"]["blocks"] > 0
    for folder, expected in [(pads, 68), (rail, 14)]:
        timing = closure.gate(folder)["timing"]
        assert timing["clock_check"]["trunk_gt"] == expected
        auto = timing["clock_check"]["oscillator"]
        assert auto["edges"] == 12 and auto["period_gt"] == timing["oscillator_gt"]
        assert auto["pause_gt"] == 2 * auto["period_gt"]
        assert timing["static_sink_skew_gt"] == 0
        assert timing["min_feedback_hold_rt"] > 0
        assert read(folder, "osc")["clock_link"] == dict(span=69, line=folder.name)
    layout = read(pads, "layout")
    trunk = read(pads, "physical")["clock_link"]
    head = tuple(next(p["pos"] for p in trunk["probes"] if p["kind"] == "reader"))
    blocks = lvs.layout_blocks(layout)
    blocks[head] = blocks[head].replace("delay=1", "delay=2")
    with pytest.raises(lvs.RuleError, match="CLK.BUFFER"):
        lvs.extract(layout, blocks)


def test_board_clock_resume_and_declared_span_are_rechecked(pair, tmp_path):
    _, original = pair
    path = original / "route.json"
    replay = tmp_path / "replay"
    weave.build(
        EXAMPLES / "bcd_counter.sv",
        out=replay,
        auto_edges=6,
        physical=dict(floorplan=str(path)),
    )
    for file in ("layout", "physical", "route"):
        assert read(original, file) == read(replay, file)
    route = read(replay, "route")
    route["clock_link"]["line"] = "pads"
    (replay / "route.json").write_text(json.dumps(route), encoding="utf8")
    with pytest.raises(ValueError, match="clock trunk checkpoint"):
        closure.preflight(replay)
    (replay / "route.json").write_bytes(path.read_bytes())
    recipe = read(replay, "recipe")
    recipe["physical"]["clock_span"] = 68
    (replay / "recipe.json").write_text(json.dumps(recipe), encoding="utf8")
    with pytest.raises(ValueError, match="declared clock span"):
        closure.preflight(replay)
    meta = read(original, "route")
    altered = tmp_path / "altered.json"
    for fields in (dict(span=257), dict(line="dust"), dict(cycle="turbo")):
        broken = {**meta, "clock_link": {**meta["clock_link"], **fields}}
        altered.write_text(json.dumps(broken), encoding="utf8")
        with pytest.raises(ValueError, match="clock trunk checkpoint"):
            checkpoint.settings(altered)


def synthetic_cycle(folder):
    """Build a small independent block-change log with one clock cycle."""
    layout, spec = read(folder, "layout"), read(folder, "osc")
    # Isolate one running cycle from the optional manual setup phase.
    spec["reset"] = None
    cells = lvs.layout_blocks(layout)
    link = read(folder, "physical")["clock_link"]
    records = []
    root_gt = link["probes"][0]["gt"]
    period = spec["period_gt"]
    cycles = [(200, 200 + period // 2, 200 + period - 8)]
    for phase, start in enumerate(cycles[0][:2]):
        for index, p in enumerate(link["probes"]):
            point = tuple(p["pos"])
            name, props = anvil._parse(cells[point])
            kind = p["kind"]
            offset = p["gt"] - root_gt
            updates = (
                (True, False)
                if kind in ("observer", "bulb")
                else ((kind == "slave") == bool(phase),)
            )
            for i, powered in enumerate(updates):
                fields = dict(props, powered=str(powered).lower())
                if kind == "bulb":
                    fields["lit"] = str(not phase).lower()
                state = anvil._state(name, fields)
                detail = (
                    ", ".join(map(str, point))
                    + " Block{minecraft:"
                    + name
                    + "}"
                    + state[len(name) :]
                )
                records.append(
                    (start + offset + 2 * i, 0, "ROOT" if index == 0 else f"W{index}", detail)
                )
    return layout, spec, cycles, sorted(records)


def test_oscillator_rejects_removed_delayed_or_misdirected_watch(pair):
    layout, spec, cycles, events = synthetic_cycle(pair[1])

    def audit(records):
        log = StringIO()
        csv.writer(log).writerows([["tick", "vector", "kind", "detail"], *records])
        log.seek(0)
        return audit_oscillator(layout, spec, cycles, log)

    verified = audit(events)
    assert verified["observer_pulses"] == 12 and verified["transitions"] == 48
    t, i, label, detail = events[1]
    for changed in [
        events[:-1],
        [events[0], *events],
        [events[0], (t + 1, i, label, detail), *events[2:]],
        [events[0], (t, i, label, detail.replace("south", "north")), *events[2:]],
        [events[0], (t, i, label, detail.replace("true", "false")), *events[2:]],
    ]:
        with pytest.raises(ValueError, match="clock trunk|trunk|root"):
            audit(changed)


def test_clock_span_rejects_undriven_and_unsafe_routes():
    tech = weave.load_process(weave.PDK)
    graph = rtl.read_design(EXAMPLES / "gated_bit.sv", "gated_bit")
    for config in (
        dict(clock_span=6),
        dict(clock_span=257),
        dict(clock_line="rail"),
        dict(clock_span=7, clock_line="dust"),
        dict(clock_span=7, clock_gating=True),
        dict(clock_span=7, clock_source="ring", topology="matrix"),
        dict(clock_span=7, clock_source="external", topology="grid"),
        dict(clock_span=7, clock_source="ring", io="rail"),
    ):
        with pytest.raises(ValueError, match="clock span"):
            optimize.search(graph, tech, optimize.Options(**config), [])
    plain = rtl.read_design(EXAMPLES.parent / "long_input.sv", "long_input")
    with pytest.raises(ValueError, match="clock span"):
        optimize.search(plain, tech, optimize.Options(clock_span=70), [])
