"""Exercise physical lock windows without the expected RTL vector files."""

from pathlib import Path
import json

import pytest

from minechip import cli
from minechip.circuit_sim import Circuit
from rededa import weave

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def circuit(tmp_path, source, macro, **args):
    where = tmp_path / "run"
    weave.build(EXAMPLES / source, out=where, macro=macro, physical={"effort": "fast"}, **args)
    return Circuit.load(where)


def test_low_lock_opens_once_and_real_data_can_miss_the_window(tmp_path, capsys):
    board = circuit(tmp_path, "memory/sram/sram_4x4.sv", "sram")
    root = board.directory
    capsys.readouterr()
    before = (root / "closure.json").read_bytes()
    (root / "vectors.json").unlink()
    values = {"we": 1, "din[0]": 1}
    assert (
        cli.main(
            [
                "simulate",
                str(root),
                "--gt",
                "--steps",
                "1",
                "--inputs",
                json.dumps(values),
                "--watch-state",
                "mem[0][0]",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == board.evaluate(values, steps=1)["state"]
    assert not result["warning_counts"] and result["memory"]["closed"] == 4
    row = result["memory"]["windows"][0]
    assert row["before"] == 0 and row["after"] == 1
    assert row["first_write_gt"] == row["open_gt"] + 2
    assert row["close_gt"] == row["open_gt"] + 16
    assert result["coordinates"]["@q:mem[0][0]"] == row["q"]
    prior = board.ticks({"din[0]": 0}, state=result["state"], steps=1)
    assert prior["state"] == result["state"] and prior["memory"]["opened"] == 0
    assert prior["final_outputs"]["dout[0]"] == 1
    issue = board.ticks(
        stimulus=[
            dict(gt=0, inputs={"we": 1}),
            dict(gt=90, inputs={"clk": 1}),
            dict(gt=110, inputs={"din[0]": 1}),
        ]
    )
    assert issue["warning_counts"]["RAM_DATA_HOLD"] == 1
    assert issue["warning_counts"]["RAM_WRITE"] == 1
    assert issue["memory"]["windows"][0]["first_write_gt"] == 124
    stop = board.ticks(
        stimulus=[dict(gt=0, inputs=values), dict(gt=90, inputs={"clk": 1})], until=123
    )
    assert stop["pending"] and stop["memory"]["active"] == 1
    with pytest.raises(ValueError, match="unknown RAM state"):
        board.ticks(watch_state=["missing"])
    assert before == (root / "closure.json").read_bytes()


@pytest.mark.parametrize(
    ("source", "macro", "waddr", "raddr"),
    [
        ("dual_port_ram", "inferred", "wr", "rd"),
        ("three_port_ram", "chip", "waddr", "raddr1"),
    ],
)
def test_read_ports_share_physical_storage_and_unmapped_words_stay_dark(
    tmp_path, source, macro, waddr, raddr
):
    board = circuit(tmp_path, f"macros/rtl/{source}.sv", macro)
    values = {"we": 1, f"{waddr}[0]": 1, f"{raddr}[0]": 1, "din[2]": 1}
    result = board.ticks(values, steps=1)
    stable = board.evaluate(values, steps=1, levels_3d=True)
    assert (result["state"], result["final_outputs"]) == (stable["state"], stable["outputs"])
    assert sum(result["final_outputs"].values()) == 1 and result["memory"]["closed"] == 3
    for i in range(3):
        values[f"{waddr}[{i}]"] = values[f"{raddr}[{i}]"] = 1
    later = board.ticks(values, state=result["state"], steps=1)
    assert not later["memory"]["opened"]
    assert not any(later["final_outputs"].values()) and result["state"] == later["state"]


@pytest.mark.parametrize("route", ["wall", "column"])
def test_two_phase_capture_feedback_keeps_previous_value_until_the_commit(tmp_path, route):
    board = circuit(tmp_path, "macros/rtl/sweep.sv", "inferred", return_path=route)
    result = board.ticks(steps=6)
    windows = result["memory"]["windows"]
    pulse = min(w["open_gt"] for w in windows if w["phase"] == "commit")
    assert all(w["close_gt"] < pulse for w in windows[:4])
    assert result["memory"]["capture_bits"] == 4 and "@sample" in result["channels"]
    gold = board.evaluate(steps=6, levels_3d=True)
    assert result["final_outputs"] == gold["outputs"] and result["state"] == gold["state"]
    assert sum(gold["outputs"].values()) == 1
