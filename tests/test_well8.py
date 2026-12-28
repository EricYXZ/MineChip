"""Twin-well firmware, real SERV writes, physical panel and 128-bit replay."""

import builtins
import json
import shutil
import subprocess

import pytest

from examples.falling import audit8, native8, replay8, well8


def test_assembly_instruction_words_and_edge_numbers():
    model = well8.reference()
    image = [word for word, _ in model["code"]]
    assert image == [
        0x0F300093,
        0x10102023,
        *([0x10002223] * 14),
        0x0FC00093,
        0x00409093,
        0x10102423,
        *([0x10002623] * 14),
        0x10002823,
        0xF79FF06F,
    ]
    assert len(model["switches"]) == well8.EDGES == 667
    assert [model["writes"][i]["edge"] + 1 for i in (0, 14, 15, 29, 30, 31)] == [
        22,
        288,
        335,
        601,
        620,
        667,
    ]
    assert [op["pc"] for op in model["fetches"]] == [*range(0, 140, 4), 0, 4]
    assert model["writes"][15]["data"] == 0xFC0
    assert well8.rows(1 | (1 << 127))[0] == "#......."
    assert well8.rows(1 | (1 << 127))[-1] == ".......#"
    assert well8.program_switches(*well8.PATCHED) == [0xC3, 0xF7, 0x3B, 0xFF, 1]


@pytest.mark.parametrize(
    "pair,steer,upper",
    [
        (None, 0, 0xC3),
        (well8.PATCHED, 0, 0x3C),
        (None, 1, 0xCC),
        (None, 2, 0x33),
        (None, 3, 0x3C),
        ((0xF0, 0xF0), 0, 0x00),
        ((0xFF, 0xFF), 3, 0xFF),
    ],
)
def test_independent_wells_and_shared_full_line(pair, steer, upper):
    model = well8.reference(patches=pair, steer=steer)
    writes = model["writes"]
    mask = ((1 << 128) - 1) // 17
    assert all(w["led"] & (mask << 4) == 0 for w in writes[:15])
    assert all(w["led"] & mask == writes[14]["led"] for w in writes[15:30])
    assert writes[29]["led"] == (0xFF00 | upper) << 112
    assert writes[30]["led"] == upper << 120 and writes[30]["cleared"]
    assert writes[31]["led"] == writes[0]["led"]
    assert len(writes[31]["led_hex"]) == 32
    if pair is not None:
        assert model["switches"][:5] == well8.program_switches(*pair)


def test_incomplete_line_preserves_the_full_image():
    writes = well8.reference(patches=(0xC3, 0xF3))["writes"]
    assert not writes[30]["cleared"]
    assert writes[30]["led"] == writes[29]["led"] == 0xFC33 << 112
    with pytest.raises(ValueError, match="steer"):
        well8.reference(steer=4)


def test_registered_8x16_panel_coordinates_and_trace_order():
    pins = []
    test = []
    for i, name in enumerate(
        ["reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4)), "clk", "RUN"]
    ):
        point = [102 - 2 * i, 66, -22]
        kind = {"RUN": "run", "clk": "clock"}.get(name, "input")
        pins.append(dict(name=name, contact=point, kind=kind, facing="north", material="lever"))
        if name != "RUN":
            test.append("in " + " ".join(map(str, point)))
        if name == "clk":
            test.append("clock " + " ".join(map(str, point)))
    for i in reversed(range(128)):
        point = [102 - 2 * (i % 8), 109 - 2 * (i // 8), -22]
        pins.append(
            dict(
                name=f"led[{i}]",
                contact=point,
                kind="output",
                facing="north",
                material="redstone_lamp",
            )
        )
        test.append("out " + " ".join(map(str, point)))
    pin_map = dict(status="PASS", pins=pins)
    inputs, outputs, positions = audit8.panel(pin_map, "\n".join(test))
    assert (
        inputs[-1] == "clk" and outputs[0] == "led[127]" and positions["led[127]"] == [88, 79, -22]
    )
    pins[-1]["contact"][0] += 1
    with pytest.raises(ValueError, match="coordinate"):
        audit8.panel(pin_map, "\n".join(test))


def test_high_pixel_bits_never_pass_through_browser_numbers():
    value = (1 << 127) | (1 << 64) | 1
    data = {
        "camera": {"entries": [{"edge": 1, "led": value}]},
        "runs": [
            {
                "samples": [[value, 0, 0, 0]],
                "writes": [[0, 0x100, 0, value, False]],
                "observed": {0: [value, 1, 0, 0]},
            }
        ],
    }
    encoded = replay8.encode_pixels(data)
    expected = "80000000000000010000000000000001"
    assert encoded["runs"][0]["samples"][0][0] == expected
    assert encoded["runs"][0]["writes"][0][3] == expected
    assert encoded["runs"][0]["observed"][0][0] == expected
    assert encoded["camera"]["entries"][0]["led"] == expected
    assert expected in replay8.render(encoded)
    with pytest.raises(ValueError, match="LED word"):
        replay8._hex(1 << 128)


@pytest.mark.skipif(not shutil.which("node"), reason="requires Node for the isolated browser model")
def test_js_prediction_matches_independent_isa_with_mirror_and_gap():
    cases = []
    for pair in (well8.PATCHED, (0xE1, 0xF7), (0xF2, 0xF9), (0, 0)):
        for steer in range(4):
            model = well8.reference(patches=pair, steer=steer)
            cases.append([pair, steer, [w["led_hex"] for w in model["writes"]]])
    base = well8.reference(patches=well8.PATCHED)
    basis = {
        "samples": [[]] * len(base["switches"]),
        "fetches": [[f["edge"], f["pc"], int(f["word"], 16)] for f in base["fetches"]],
        "writes": [[w["edge"]] for w in base["writes"]],
    }
    code = "const window={};\n" + replay8.extension().split("<script>")[1].split("</script>")[0]
    code += "\nconst cases=" + json.dumps(cases) + ",basis=" + json.dumps(basis) + ";\n"
    code += """
      for(const [tiles,steer,expected] of cases){
        const model=window.EmberTwin; model.steer=steer;
        const result=model.predict(tiles,basis,[]);
        const words=result.writes.map(r=>r[3].toString(16).padStart(32,'0').toUpperCase());
        if(words.join()!==expected.join() || result.rf.length!==0)throw Error('bad model');
      }
    """
    subprocess.run(["node", "--max-old-space-size=32"], input=code.encode(), timeout=10, check=True)


@pytest.mark.parametrize("patch,steer", [(None, 0), (well8.PATCHED, 0), ((0xF3, 0xEA), 1)])
def test_raw_serv_execution_and_mutation(tmp_path, patch, steer):
    summary = well8.generate(tmp_path, patches=patch, steer=steer)
    assert summary["engine"] == "native" and not summary["icarus_crosscheck"]
    assert len(summary["rf"]) == 32 and summary["rf"][0]["rd"] == 1
    assert not (tmp_path / "bench.vvp").exists()
    assert summary["rising_edges"] == (671 if patch else 667)
    assert summary["firmware_crosscheck"] == summary["frontend_crosscheck"] == "PASS"
    assert len(summary["q_order"]) == 356 and summary["output_order"][-1] == "led[127]"
    if steer:
        assert not summary["writes"][30]["cleared"]
        assert summary["writes"][0]["led"] == 0xF0C
    if patch is None:
        log = (tmp_path / "simulation.log").read_text()
        graph = well8.read_design(well8.sources(), well8.TOP, case_style="parallel")
        model = well8.reference()
        assert "STORE 21 00000100" in log
        with pytest.raises(ValueError, match="transaction"):
            well8.replay(log.replace("STORE 21 00000100", "STORE 21 00000108", 1), graph, model)


def test_live_steering_is_sampled_by_rtl_only_on_the_actual_fetch(monkeypatch):
    """A one-edge pulse is not part of the fixed-tile ISA reference."""
    sources = well8.sources()
    graph = well8.read_design(sources, well8.TOP, case_style="parallel")

    def forbidden(*args, **kwargs):
        raise AssertionError("an ISA path was called inside the observer")

    monkeypatch.setattr(well8, "reference", forbidden)
    monkeypatch.setattr(well8, "firmware", forbidden)
    for when, byte in [(1, "fc"), (2, "f3")]:
        switches = [0] * 22
        switches[when] = 6  # prog=1 and slot[0]=1, with reset low
        raw = native8.observe(sources, well8.TOP, 4, graph, switches)
        assert f"FETCH 1 00000000 0{byte}00093 00000000\n" in raw
        assert f"RF 3 01 {byte[-1]}\n" in raw
        assert f"STORE 21 00000100 000000{byte} f\n" in raw
        assert raw.endswith("DONE 22\n")


def test_unknowns_propagate_unless_masked():
    values = {"x": native8._X, "0": 0, "1": 1}
    native8._settle(
        [
            (2, "XOR", ("x", "1")),
            (3, "AND", (2, "0")),
            (4, "OR", (2, "1")),
            (5, "MUX", (3, 4, "x")),
            (6, "MUX", (3, 3, "x")),
            (7, "MUX", ("x", 4, "1")),
        ],
        values,
    )
    assert [values[i] for i in range(2, 8)] == [native8._X, 0, 1, native8._X, 0, 1]


def test_native_player_needs_no_external_tools(monkeypatch):
    original = builtins.__import__

    def block_import(name, *args, **kwargs):
        if name.split(".")[0] in {"pyslang", "z3", "pyosys", "yosys"}:
            raise AssertionError(f"imported {name} on the native path")
        return original(name, *args, **kwargs)

    def reject_subprocess(*args, **kwargs):
        raise AssertionError("native player launched an external process")

    monkeypatch.setenv("PATH", "")
    monkeypatch.setattr(subprocess, "Popen", reject_subprocess)
    monkeypatch.setattr(builtins, "__import__", block_import)
    data = replay8.dataset()
    assert data["engine"] == "native" and not data["icarusCrosscheck"]
    assert [len(run["samples"]) for run in data["runs"]] == [667, 671]
    assert [run["rf"][0] for run in data["runs"]] == [[3, 1, 3], [7, 1, 12]]
    assert all(not run["observed"] and "icarusDigest" not in run for run in data["runs"])
    assert data["runs"][0]["writes"][29][3] == "FFC3" + "0" * 28
    assert '"engine":"native"' in replay8.render(data)


@pytest.mark.skipif(not all(shutil.which(t) for t in ("iverilog", "vvp")), reason="requires Icarus")
@pytest.mark.parametrize("width,patch,steer", [(4, (0xF1, 0xEA), 1), (1, None, 0)])
def test_native_and_icarus_agree_on_all_observations(tmp_path, width, patch, steer):
    summary = well8.generate(
        tmp_path, width=width, patches=patch, steer=steer, stores=2, engine="both"
    )
    assert summary["engine"] == "both" and summary["icarus_crosscheck"]
    native = (tmp_path / "simulation.log").read_text()
    other = (tmp_path / "icarus.log").read_text()
    assert summary["icarus_log_sha256"] == well8.board.sha(tmp_path / "icarus.log")
    assert native.splitlines() == other.splitlines()[: len(native.splitlines())]
    for old, new in [
        ("RF ", "RF 0"),
        ("FETCH ", "FETCH 0"),
        ("STORE ", "STORE 0"),
        ("EDGE ", "EDGE 0"),
    ]:
        with pytest.raises(ValueError, match="native and Icarus differ"):
            well8._compare_logs(native, other.replace(old, new, 1))
