"""Closed-loop SERV execution. No board busses are driven by these fixtures."""

import hashlib
import json
import shutil
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from examples.board import generate as board
from rededa.patterns import Oracle
from rededa.rtl import read_design

ICARUS = pytest.mark.skipif(
    any(shutil.which(t) is None for t in ("iverilog", "vvp")), reason="requires Icarus"
)
YOSYS = pytest.mark.skipif(shutil.which("yosys") is None, reason="requires Yosys")


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


@pytest.mark.parametrize("top", board.BOARDS)
def test_pinned_board_and_evidence(top):
    folder = board.HERE / top
    summary = load(folder / "summary.json")
    edges = load(folder / "edges.json")
    expected = load(folder / "expected.json")
    files = board.sources()
    g = read_design(files, top)
    assert list(g.inputs) == ["reset"] and g.clock == "clk"
    assert list(g.outputs) == [*(f"led[{i}]" for i in range(8)), "beat"]
    assert list(g.state_bits) == summary["q_order"]
    assert all(v in g.state_bits.values() for v in g.outputs.values())
    assert summary["rtl_sha256"] == board.sha(files[-1])
    assert summary["edges_sha256"] == board.sha(folder / "edges.csv")
    assert summary["formal"] == "PROVED"
    assert summary["checked_bits"] == len(g.outputs) + len(g.state_bits)
    assert (
        summary["internal_reset_edges"] == [0] and not summary["external_reset_edges"]
    )
    assert len(edges) == len(expected) == summary["rising_edges"]
    assert summary["initial_q"] == edges[0]["q_before"] == "0" * len(g.state_bits)
    assert edges[0]["expected"] == {"led": 0, "beat": 0}
    assert edges[1]["expected"] == {"led": 0, "beat": 1}
    assert all(x["input_bits"] == "0" for x in edges)
    assert board.oscillator(edges, summary) == expected
    reverse = board.oscillator(
        edges, summary, reversed(g.state_bits), reversed(g.outputs), skip=1
    )
    assert reverse == [{"q": x["q"][::-1], "out": x["out"][::-1]} for x in expected[1:]]
    with ZipFile(board.HERE / "board-proofs.zip") as z:
        assert z.testzip() is None
        assert z.read("SERV-LICENSE.txt") == (board.SERV / "LICENSE").read_bytes()
        assert z.read("serv_board.sv") == files[-1].read_bytes()
        assert z.read("bench.sv") == (board.HERE / "bench.sv").read_bytes()
        log = z.read(top + "/simulation.log")
        assert hashlib.sha256(log).hexdigest() == summary["log_sha256"]
        report = json.loads(z.read(top + "/formal/equivalence.json"))
        assert (
            report["status"] == "PROVED"
            and report["miter_sha256"] == summary["miter_sha256"]
        )
        assert (
            hashlib.sha256(z.read(top + "/formal/proof.smt2")).hexdigest()
            == report["miter_sha256"]
        )
    reproduced, machine = board.replay(log.decode(), g, top, 5)
    assert reproduced == edges
    if top == "serv_beacon":
        assert [x["edge"] for x in machine.writes] == [35, 102, 169, 302, 369]
        assert [x["led"] for x in machine.writes] == [165, 90, 60, 165, 90]
        assert not machine.serial
        assert all(x["word"] == 0 for x in machine.writes)
    else:
        assert [x["edge"] for x in machine.writes] == [69, 236, 403, 570, 737]
        assert [x["word"] for x in machine.writes] == [165, 182, 199, 216, 233]
        assert [x["x1"] for x in machine.serial] == [165, 182, 199, 216, 233]
        assert all(x["address"] == 256 for x in machine.writes)


@pytest.mark.parametrize("top", board.BOARDS)
@ICARUS
@YOSYS
def test_regenerate_prove_and_feed_actual_trace_consumer(tmp_path, top):
    pytest.importorskip("z3")
    summary = board.generate(top, tmp_path, stores=5)
    assert summary["formal"] == "PROVED"
    assert summary["frontend_crosscheck"] == summary["firmware_crosscheck"] == "PASS"
    assert load(tmp_path / "edges.json") == load(board.HERE / top / "edges.json")
    g = read_design(board.sources(), top)
    pins = SimpleNamespace(
        inputs=g.inputs, outputs=g.outputs, clock=g.clock, state=g.state_bits
    )
    oracle = Oracle(tmp_path, top, pins)
    count = summary["writes"][0]["edge"] + 1
    program = oracle.generate(4096, board.HERE / top, cycles=count)
    assert program.edges == count and len(program.vectors) == 3 * count
    assert program.vectors[-1] == (
        "00",
        "101001010" if top == "serv_counter" else "101001011",
    )
    assert program.states[-1] == load(tmp_path / "expected.json")[count - 1]["q"]


@pytest.mark.parametrize(
    "top,edges", [("serv_beacon", [35, 102, 150]), ("serv_counter", [69, 184, 351])]
)
@ICARUS
def test_external_reset_in_flight(tmp_path, top, edges):
    summary = board.generate(top, tmp_path, stores=3, restart=115, prove=False)
    assert summary["internal_reset_edges"] == [0, 115]
    assert [w["edge"] for w in summary["writes"]] == edges
    assert [w["led"] for w in summary["writes"]].count(165) == 2
    rows = load(tmp_path / "edges.json")
    assert rows[115]["inputs"] == {"reset": 1}
    assert rows[115]["expected"] == {"led": 0, "beat": 0}
    assert rows[116]["expected"] == {"led": 0, "beat": 1}
    assert load(tmp_path / "expected.json") == []
    with pytest.raises(ValueError, match="reset"):
        board.oscillator(rows, summary)


@ICARUS
def test_full_width_x1_carries_above_lamp_byte(tmp_path):
    summary = board.generate("serv_counter", tmp_path, stores=8, prove=False)
    assert [x["word"] for x in summary["writes"][-3:]] == [0xFA, 0x10B, 0x11C]
    assert [x["led"] for x in summary["writes"][-3:]] == [0xFA, 0x0B, 0x1C]
    assert summary["serial_x1"][-1]["x1"] == 0x11C


@pytest.mark.parametrize(
    "original,damaged",
    [
        ("FETCH 1 00000000 0a500093", "FETCH 1 00000000 0a600093"),
        ("RF 3 01 1", "RF 3 01 0"),
        ("STORE 69 00000100 000000a5 f", "STORE 69 00000100 000000a4 f"),
        ("STORE 69 00000100 000000a5 f", "STORE 69 00000104 000000a5 f"),
    ],
)
def test_firmware_checker_rejects_corrupt_transactions(original, damaged):
    top = "serv_counter"
    with ZipFile(board.HERE / "board-proofs.zip") as z:
        raw = z.read(top + "/simulation.log").decode()
    assert original in raw
    with pytest.raises(ValueError, match="transaction mismatch"):
        board.replay(
            raw.replace(original, damaged, 1), read_design(board.sources(), top), top, 5
        )


def test_unknown_probe_or_changed_upstream_is_rejected(tmp_path):
    summary = load(board.HERE / "serv_counter/summary.json")
    edges = load(board.HERE / "serv_counter/edges.json")
    with pytest.raises(ValueError, match="bijection"):
        board.oscillator(edges, summary, q_order=summary["q_order"][:-1])
    (tmp_path / "rtl").mkdir()
    (tmp_path / "rtl/serv_bufreg.v").write_text("// different version")
    with pytest.raises(ValueError, match="unexpected SERV source"):
        board.sources(tmp_path)
