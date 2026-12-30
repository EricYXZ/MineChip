"""Matched long external links, re-extraction and GT phase recovery."""

from pathlib import Path
import json

import pytest

from minechip.circuit_sim import Circuit
from minechip.compare import compare
from rededa import delivery, lvs, weave
from rededa.pnr.fastline import tracks

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def test_ranges_cover_exact_distance():
    for span in range(7, 257):
        parts = tracks(span)
        assert min(parts) >= 2 and max(parts) <= 9
        assert sum(parts) + 2 * len(parts) + 3 == span


def test_fastline_recovers_after_a_train_and_verifies_each_segment(tmp_path):
    folders = [tmp_path / k for k in ("pads", "rail")]
    for root in folders:
        weave.build(
            EXAMPLES / "long_input.sv",
            out=root,
            physical=dict(input_span=69, io=root.name, effort="fast"),
            trace=EXAMPLES / "long_input.csv",
        )
    diff = compare(*folders, matched=True)
    assert diff["after"]["size"] == diff["before"]["size"]
    assert diff["delta"]["delay_rt"] < 0 < diff["delta"]["blocks"]
    root = folders[1]

    def read(name):
        return json.loads((root / name).read_bytes())

    assert read("closure.json")["timing"]["rail_check"]["links"]["enable"]["segments"] == 6
    core = read("report.json")["core"]
    assert core["topology"] == "grid" and core["edge_contacts"]
    assert all(step["grid"] == core["final_grid"] for step in core["continuation"])
    assert core["continuation"][-1]["incidences"] == 0
    path = read("physical.json")["rail_paths"]["enable"]
    assert [len(s["rails"]) for s in path["segments"]] == [9] * 6
    assert path["delay_rt"] == 7
    circuit = Circuit.load(root)
    points = [s["observer"] for s in path["segments"]]
    run = circuit.ticks(
        probes=points,
        stimulus=[dict(gt=i * 64, inputs=dict(enable=v)) for i, v in enumerate([0, 1, 1, 0, 1, 0])],
        until=384,
    )
    assert not run["warning_counts"] and run["final_outputs"] == {"active": 0}
    assert run["changes_by_kind"]["observer"] == 6 * 2 * 4
    assert run["changes_by_kind"]["bulb"] == 4
    rotated = delivery.export(root, dest=tmp_path / "rotated", rotate=90)
    assert rotated["transform_lvs"]["status"] == "PASS"
    layout = read("layout.json")
    for p, b in [
        (points[1], "observer[facing=east]"),
        (path["segments"][1]["rails"][3], "powered_rail[shape=north_south]"),
        (path["bulb"], "waxed_copper_bulb[lit=true]"),
        (path["segments"][2]["socket"], "glass"),
    ]:
        damaged = lvs.layout_blocks(layout)
        damaged[tuple(p)] = b
        with pytest.raises(lvs.RuleError):
            lvs.extract(layout, damaged)


@pytest.mark.parametrize("io", ["rail", "pads"])
def test_reset_trunk_clears_wall_return_torches(tmp_path, io):
    out = tmp_path / io
    weave.build(
        EXAMPLES / "clocked/bcd_counter.sv",
        out=out,
        return_path="wall",
        physical=dict(input_span=69, io=io, effort="fast", clock_source="external"),
    )
    board = Circuit.load(out)
    assert set(board.evaluate({"reset": 1}, state="1111", steps=1)["outputs"].values()) == {0}
    assert sum(board.evaluate({"reset": 0}, state="0000", steps=1)["outputs"].values()) == 1


def test_multiple_rows_and_unsupported_span_options(tmp_path):
    src = tmp_path / "pair.sv"
    src.write_text("module pair(input a,b,output y);assign y=a^b;endmodule")
    for span in (7, 15, 70, 256):
        root = tmp_path / str(span)
        info = weave.build(src, out=root, physical=dict(input_span=span, io="rail", effort="fast"))
        assert set(info["closure"]["timing"]["rail_check"]["links"]) == {"a", "b"}
        assert Circuit.load(root).evaluate({"a": 1, "b": 0})["outputs"] == {"y": 1}
    for i, opt in enumerate(
        (
            dict(input_span=6),
            dict(input_span=257),
            dict(input_span=18, io="local"),
            dict(input_span=18, grid=(8, 8, 1)),
        )
    ):
        with pytest.raises(ValueError, match="input span|long inputs"):
            weave.build(src, out=tmp_path / f"bad{i}", physical=opt)
