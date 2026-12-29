"""Event-step equivalence never substitutes for detector and physical-lock checks."""

import json
from pathlib import Path

import pytest

from minechip import cli, eventboard
from minechip.compare import compare
from rededa import delivery, lvs, weave
from rededa.frontend.events import parse
from rededa.pnr.events import build
from rededa.verify.events import Extracted
from rededa.verify.event_program import program, run

BASE = Path(__file__).resolve().parents[1] / "examples" / "clocked"


def source(name):
    return (BASE / ("event_" + name + ".sv")).read_text(encoding="utf8")


def chip(name):
    d = parse(source(name))
    return d, build(d, weave.load_process(weave.PDK))


@pytest.mark.parametrize("name", ["bank", "counter", "latch", "gated"])
def test_event_proof_delivery_and_gt(name, tmp_path):
    out = tmp_path / "board"
    assert (
        cli.main([str(BASE / ("event_" + name + ".sv")), "--clock-domains", "--out", str(out)]) == 0
    )
    board, _, r = eventboard.verify(out)
    assert r["formal"]["status"] == "PROVED" and r["predicted"]["windows"] == "PASS"
    assert r["game"]["status"] == "NOT_RUN" and r["predicted"]["pending"] == 0
    assert r["predicted"]["state_transitions"] > 0
    assert all("__mc_" not in pin for pin in board.inputs)
    assert board.initial == "0" * r["registers"]
    assert len(board.cases) == r["vectors"]
    assert delivery.audit(out)["state"] == "parked-layout"
    with pytest.raises(ValueError, match="qualified"):
        eventboard.verify(out, published=True)


def test_cdc_and_reset_with_clock_held_high(tmp_path):
    out = tmp_path / "domains"
    eventboard.compile_board(BASE / "event_bank.sv", out)
    moves = [
        {"rst_n": 1},
        {"en": 1, "d": 3},
        {"clk_a": 1},
        {"d": 1},
        {"en": 0},
        {"clk_b": 1},
        {"en": 1},
        {"clk_a": 0, "clk_b": 0},
        {"clk_a": 1, "clk_b": 1},
        {"rst_n": 0},
        {"rst_n": 1},
    ]
    result = eventboard.simulate(out, moves, gt=True, levels=True)

    def word(s, k):
        return s["outputs"][k + "[0]"] + 2 * s["outputs"][k + "[1]"]

    assert [(word(s, "left"), word(s, "right")) for s in result["samples"]] == [
        (0, 0),
        (0, 0),
        (3, 0),
        (3, 0),
        (3, 0),
        (3, 0),
        (3, 0),
        (3, 0),
        (1, 3),
        (0, 3),
        (0, 3),
    ]
    assert result["transient"]["pending"] == 0
    assert result["predicted"]["edge_pulses"] == 4
    assert result["predicted"]["inhibited_windows"] == 2
    assert result["levels"]["blocks"] > 0
    path = tmp_path / "wave.json"
    assert (
        cli.main(
            [
                "simulate",
                str(out),
                "--inputs",
                json.dumps(moves),
                "--levels",
                "--gt",
                "--out",
                str(path),
            ]
        )
        == 0
    )
    assert json.loads(path.read_text())["samples"] == result["samples"]
    with pytest.raises(ValueError, match="settle data"):
        eventboard.simulate(out, {"clk_a": 1, "d": 2})
    with pytest.raises(ValueError, match="separately"):
        eventboard.simulate(out, {"rst_n": 1, "en": 1})
    with pytest.raises(ValueError, match="out-of-range"):
        eventboard.simulate(out, {"d": 4})
    for angle in (90, 180, 270):
        other = tmp_path / str(angle)
        record = delivery.export(out, dest=other, rotate=angle)
        assert record["rotation"] == angle
        assert record["blocks"] == result["levels"]["blocks"]


def test_interrupted_lab_preserves_usable_offline_project(tmp_path, monkeypatch):
    from rededa.verify.event_program import Board

    out = tmp_path / "hold"
    eventboard.compile_board(BASE / "event_latch.sv", out)
    before = (out / "closure.json").read_bytes()

    def interrupt(self, stage, signals, runs):
        assert stage != out
        (stage / "load0.csv").write_text("interrupted", encoding="utf8")
        raise ValueError("trial interrupted")

    monkeypatch.setattr(Board, "run", interrupt)
    with pytest.raises(ValueError, match="interrupted"):
        eventboard.release(out)
    assert before == (out / "closure.json").read_bytes()
    assert not (out / "load0.csv").exists()
    assert not list(out.glob(".device-trial-*"))
    assert eventboard.verify(out)[2]["game"]["status"] == "NOT_RUN"
    assert cli.main(["signoff", str(out), "--reprove"]) == 0


def test_two_distinct_presets_survive_the_first_sample(tmp_path):
    out = tmp_path / "preset"
    report = eventboard.compile_board(BASE / "event_preset.sv", out)
    assert report["formal"]["initial_state"] == {"tx[0]": 1, "tx[1]": 0, "rx[0]": 0, "rx[1]": 1}
    board, signals, _ = eventboard.verify(out)
    assert board.initial == "1001"
    assert board.cases[0]["state"] == board.initial
    assert sum(v == 15 for v in signals.values()) == 2
    data = eventboard.simulate(out, [{}, {"clk_read": 1}])
    assert data["samples"][1]["state"]["rx[0]"] == 1
    assert data["samples"][1]["state"]["rx[1]"] == 0


def test_latch_with_a_combinational_cone_checks_each_input_change():
    d = parse(
        "module l(input gate,input a,b,output reg q); always_latch if(gate) q<=a^b; endmodule"
    )
    net = Extracted(build(d, weave.load_process(weave.PDK)))
    cases, _, _, _ = run(d, net, program(d))
    assert {r["observed"] for r in cases} == {"0", "1"}
    with pytest.raises(ValueError, match="repeated transition"):
        run(d, net, [{"gate": 1}, {"a": 1, "b": 1}])


def test_explicit_latch_tracks_then_holds():
    d, layout = chip("latch")
    rows = [{"d": 2}, {"gate": 1}, {"d": 1}, {"d": 3}, {"gate": 0}, {"d": 0}]
    net = Extracted(layout)
    cases, _, _, _ = run(d, net, rows)
    assert [c["observed"] for c in cases] == ["00", "01", "10", "11", "11", "11"]
    with pytest.raises(ValueError, match="separately"):
        run(d, net, [{"gate": 1}, {"gate": 0, "d": 1}])


def test_guard_rejects_short_pulse_spurious_sensor_or_missing_lock():
    d, layout = chip("bank")
    board = lvs.layout_blocks(layout)

    def change(p, s):
        return {**board, p: s}

    detect = tuple(layout["detectors"]["clk_a"])
    mask = lvs.shift(detect, lvs.SIDE["south"])
    with pytest.raises(ValueError, match="2/6 RT"):
        Extracted(layout, change(mask, board[mask].replace("delay=2", "delay=1")))
    q = layout["registers"]["left[0]"]["q"]
    with pytest.raises(ValueError):
        Extracted(layout, change(lvs.shift(q, lvs.UP), "observer[facing=down]"))
    with pytest.raises(ValueError):
        Extracted(layout, change(layout["registers"]["left[0]"]["lock"], "glass"))
    with pytest.raises(ValueError, match="unexpected observer"):
        Extracted(layout, change((500, 69, 0), "observer[facing=up]"))
    net = Extracted(layout)
    assert all(edge["hold_slack_rt"] >= 2 for edge in net.crossings)
    assert all(edge["cross_domain"] for edge in net.crossings)
    assert net.routes["left[0]"]["release_slack_rt"] >= 2


def test_power_on_does_not_mutate_cached_voxel_attributes():
    _, layout = chip("counter")
    raw = "repeater[delay=1,facing=south,locked=false,powered=false]"
    cache = lvs.parse(raw)[1].copy()
    blocks = {q: delivery._state(s) for q, s in lvs.layout_blocks(layout).items()}
    Extracted(layout, blocks).parked()
    assert lvs.parse(raw)[1] == cache
    assert cache["powered"] == "false"


def test_cofactored_d_and_input_mux_compare_matched(tmp_path):
    dirs = [tmp_path / "gated", tmp_path / "mux"]
    for folder, gated in zip(dirs, (True, False)):
        eventboard.compile_board(BASE / "event_gated.sv", folder, gated=gated)
    comparison = compare(dirs[1], dirs[0], matched=True)
    assert comparison["after"]["metrics"]["blocks"] < comparison["before"]["metrics"]["blocks"]
    board, _, r = eventboard.verify(dirs[0])
    assert 0 < r["predicted"]["inhibited_windows"] < r["predicted"]["edge_pulses"] * 4
    damaged = dirs[0] / "source" / "design.sv"
    damaged.write_text(source("gated").replace("q <= d", "q <= ~d"), encoding="utf8")
    with pytest.raises(ValueError, match="differs"):
        eventboard.verify(dirs[0])


def test_full_event_guard_is_independent_of_route_metadata():
    d, layout = chip("counter")
    net = Extracted(layout)
    _, report, _, _ = run(d, net, program(d))
    assert report["open_windows"] > 0
    layout["cells"] = []
    layout["stages"] = []
    assert Extracted(layout).graph == net.graph


@pytest.mark.parametrize(
    "body,reason",
    [
        ("always @(posedge (a & b)) q<=d;", "identifier"),
        ("always @(posedge a) q<=a;", "clock a used as data"),
        ("always @(posedge a or negedge b) if (b) q<=0; else q<=d;", "matching asynchronous"),
        ("always @(posedge a or posedge b) if(b) q<=d; else q<=0;", "constant"),
        ("always_latch if(a) q<=~q;", "feed-forward"),
        ("always_latch q<=d;", "if \\(gate"),
        ("always @(posedge a) q<=d; always @(posedge b) q<=d;", "multiple writers"),
        ("always @(negedge a) q<=d;", "posedge"),
        ("always @(posedge a) q=d;", "nonblocking"),
    ],
)
def test_refuse_ambiguous_or_unclockable_rtl(body, reason):
    with pytest.raises(ValueError, match=reason):
        parse(f"module bad(input a,b,d,output reg q); {body} endmodule").fabric()


def test_analog_adapter_returns_physical_not_bitblasted_inputs(tmp_path):
    out = tmp_path / "strength"
    assert cli.main(["hex", str(BASE.parent / "hex" / "hex_hold.json"), "--out", str(out)]) == 0
    response = tmp_path / "response.json"
    moves = [{"a": 12}, {"write": 1}, {"write": 0}, {"a": 3}]
    assert (
        cli.main(
            [
                "simulate",
                str(out),
                "--inputs",
                json.dumps(moves),
                "--gt",
                "--levels",
                "--out",
                str(response),
            ]
        )
        == 0
    )
    result = json.loads(response.read_bytes())
    assert result["samples"][-1]["outputs"] == {"y": 12}
    assert result["levels"]["blocks"] == 47
    assert result["transient"]["final"]["y"] == 12
