"""VexRiscv provenance, raw four-state observations, native state and Wishbone."""

import json
import subprocess

import pytest

from examples.vexriscv import compare, evidence, generate, observe, prepare


@pytest.fixture(scope="module")
def observer():
    return observe.Observer()


def test_pinned_payload_and_exact_minimal_preparation(tmp_path, monkeypatch):
    raw = prepare.ORIGINAL.read_bytes()
    variant, board = prepare.sources()
    assert variant.read_bytes() == prepare.prepare()
    changed = [
        i
        for i, (a, b) in enumerate(
            zip(raw.splitlines(), variant.read_bytes().splitlines(), strict=True), 1
        )
        if a != b
    ]
    assert changed == [541, 977, 2080, 2306, 2896, 2907, 2990, 3240]
    assert raw.count(b"32'bxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx") == 2
    assert b"RegFilePlugin_regFile [0:31]" in variant.read_bytes()
    assert board.name == "vex_well8.sv" and prepare.ORIGINAL not in prepare.sources()
    wrong = tmp_path / "changed.v"
    wrong.write_bytes(raw + b"\n")
    monkeypatch.setattr(prepare, "ORIGINAL", wrong)
    with pytest.raises(ValueError, match="unexpected bytes"):
        prepare.sources()


def test_full_register_file_and_read_only_probes(observer):
    graph, ref = observer.graph, observer.ref
    assert len(graph.state_bits) == 2053 and len(ref.state) == 2141
    assert set(ref.state) - set(graph.state_bits) <= set(graph.dead_state)
    assert (
        len([key for key in graph.state_bits if key.startswith("cpu.RegFilePlugin_regFile[")])
        == 1024
    )
    assert list(graph.inputs) == observe.INPUTS
    assert list(graph.outputs) == observe.LEDS
    assert len(set(graph.outputs.values())) == 128
    assert graph.clock == "clk" and all("observ" not in key for key in graph.outputs)


def test_native_matches_all_five_upstream_runs(observer, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected external tool")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(generate.game, "firmware", forbidden)
    monkeypatch.setattr(generate.game, "reference", forbidden)
    report = compare.check(observer=observer)
    assert report["status"] == "PASS" and not report["fresh_icarus"]
    assert [row["edges"] for row in report["cases"]] == [94, 98, 98, 98, 98]
    for row in report["cases"]:
        assert (row["fetches"], row["retired"], row["stores"]) == (43, 36, 32)
    assert sum(row["rf"] for row in report["cases"]) == 41


def test_external_comparison_uses_the_original_file(observer, monkeypatch):
    commands = []

    def fake_command(argv, cwd):
        commands.append(argv)
        assert (cwd / "initial_q.svh").read_text().count(" = 1'b0;") == 2445
        assert (cwd / "stimulus.txt").read_text().splitlines()[0] == "1"
        return "sample\nbench_original.sv:69: $finish called at 1\n"

    monkeypatch.setattr(compare, "_command", fake_command)
    assert compare._external(observer.graph, [[0] * 12]) == "sample\n"
    compile_argv, run_argv = commands
    assert compile_argv[0] == "iverilog" and "-DSYNTHESIS" in compile_argv
    assert str(prepare.ORIGINAL) in compile_argv and str(prepare.VARIANT) not in compile_argv
    assert str(prepare.BOARD) in compile_argv and run_argv[0] == "vvp"


def test_pipelined_fetch_retirement_and_real_mmio(observer, tmp_path):
    info = generate.generate(tmp_path, observer=observer)
    assert info["engine"] == "native"
    assert info["rising_edges"] == 94 and info["q_transitions"] == 2191
    assert info["upstream_recording"]["status"] == "PASS"
    assert [r["pc"] for r in info["retired"]] == [*range(0, 140, 4), 0]
    assert [r["pc"] for r in info["fetches"] if r["asm"] is None] == [140, 144, 148]
    assert [(r["rd"], r["data"]) for r in info["rf"]] == [
        (0, 0),
        (1, 0xF3),
        (1, 0xFC),
        (1, 0xFC0),
        (1, 0xF3),
    ]
    writes = info["writes"]
    assert [writes[i]["edge"] + 1 for i in (0, 14, 15, 29, 30, 31)] == [12, 40, 54, 82, 84, 94]
    assert all(w["byte_en"] == 15 for w in writes)
    assert writes[15]["data"] == 0xFC0 and writes[15]["address"] == 0x108
    assert writes[29]["led"] == 0xFFC3 << 112
    assert writes[30]["cleared"] and writes[30]["led"] == 0xC3 << 120
    assert writes[31]["led"] == 0xF03
    raw = (tmp_path / "simulation.log").read_text(encoding="ascii")
    edges = json.loads((tmp_path / "edges.json").read_bytes())
    assert len(edges) == 94 and all(len(row["q_after"]) == 2053 for row in edges)
    assert raw == evidence.recordings()[0]
    bad = raw.replace("STORE 11 00000100", "STORE 11 00000108", 1)
    with pytest.raises(ValueError, match="upstream mismatch"):
        evidence.compare_recorded(bad, None, 0)
    with pytest.raises(ValueError, match="MMIO"):
        generate._check(bad, edges, generate.game.firmware(*generate.DEFAULT))


def test_game_patch_and_unrecorded_custom_program(observer, tmp_path):
    info = generate.generate(tmp_path / "manual", patches=(0xFC, 0xF3), stores=1, observer=observer)
    assert info["rising_edges"] == 16 and info["writes"][0]["led"] == 0xF0C
    assert info["upstream_recording"]["edges"] == 16
    pins = (tmp_path / "manual" / "switches.hex").read_text().splitlines()
    assert pins[:5] == ["c3", "f7", "3b", "ff", "01"]
    custom = generate.generate(
        tmp_path / "custom", patches=(0xA1, 0xD9), steer=1, observer=observer
    )
    assert custom["upstream_recording"] is None and custom["rising_edges"] == 98
    assert custom["writes"][0]["led"] == 0xA08
    assert not custom["writes"][30]["cleared"]
    assert custom["writes"][29]["led"] == custom["writes"][30]["led"]


def test_native_detector_rejects_bad_synthesis_q(observer, monkeypatch):
    pins = observer.graph.next_bits
    monkeypatch.setitem(pins, "led[0]", -pins["led[0]"])
    with pytest.raises(ValueError, match="disagrees"):
        observer.run([0])


def test_muxed_steering_requires_the_actual_fetch(observer):
    for when, expected in [(3, "fc"), (4, "f3")]:
        switches = [0] * 12
        switches[when] = 6
        _, raw = observer.run(switches)
        assert f"FETCH 3 00000000 0{expected}00093\n" in raw
        assert f"STORE 11 00000100 000000{expected} f\n" in raw
