"""Local regression checks. No network, game, or third-party world is involved."""

import importlib.util
from pathlib import Path

import pytest


def load_replay():
    spec = importlib.util.spec_from_file_location(
        "stack_replay", Path(__file__).with_name("replay.py")
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


replay = load_replay()


def fixture():
    # Reverse the output pin order and put the clock before the data to expose
    # assumptions about the order of JSON keys or conventional Verilog MSB order.
    layout = {
        "inputs": dict.fromkeys(["clk", *replay.DATA]),
        "outputs": dict.fromkeys(reversed(replay.PINS)),
    }
    prev = "0" * 8
    rows = []

    def add(u, y):
        rows.append(
            {
                "tick": str(1 + len(rows)),
                "inputs": u,
                "observed": y[::-1],
                "status": "PASS",
            }
        )

    trace = replay.reference()
    for _ in range(2):
        add("000000", prev)
        for edge in trace:
            add("0" + edge["inputs"], prev)
            prev = edge["expected"]
            add("1" + edge["inputs"], prev)
        add("000000", prev)
    return trace, layout, rows


def test_independent_iverilog():
    r = replay.simulate(replay.reference())
    assert r["edges"] == 20 and r["output_bit_checks"] == 160


def test_permuted_ports_and_multiple_cycles():
    r = replay.game_rows(*fixture())
    assert r["complete_sequences"] == 2 and r["rising_edges"] == 40


@pytest.mark.parametrize(
    "corruption",
    [
        "changed lamp",
        "changed data",
        "missing return",
        "extra edge",
        "skipped edge",
        "sample collision",
        "wrong pin",
    ],
)
def test_bad_trace_never_qualifies(corruption):
    trace, layout, rows = fixture()
    if corruption == "changed lamp":
        rows[7]["observed"] = "10000000"
    if corruption == "changed data":
        rows[8]["inputs"] = "100100"
    if corruption == "missing return":
        rows.pop()
    if corruption == "extra edge":
        rows[3]["inputs"] = "1" + rows[3]["inputs"][1:]
    if corruption == "skipped edge":
        rows.pop(4)
    if corruption == "sample collision":
        rows[13]["tick"] = rows[12]["tick"]
    if corruption == "wrong pin":
        layout["outputs"].pop("q[2]")
    with pytest.raises(ValueError):
        replay.game_rows(trace, layout, rows)
