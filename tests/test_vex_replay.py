"""Offline Vex control panel, evidence separation and projected-state probes."""

from copy import deepcopy
import json
import re
import shutil
import subprocess

import pytest

from examples.falling import well8
from examples.vexriscv import replay
from rededa.rtl import Graph


@pytest.fixture(scope="module")
def native():
    return replay.dataset()


def test_standalone_native_replay_is_not_world_evidence(native, tmp_path):
    assert native["top"] == "vex_well8" and native["board"] == {}
    boot, patch = native["runs"]
    assert [len(run["samples"]) for run in (boot, patch)] == [94, 98]
    assert boot["observed"] == patch["observed"] == {}
    assert all(run["fourState"]["status"] == "PASS" for run in (boot, patch))
    for run in (boot, patch):
        assert len(run["fetches"]) == 43 and len(run["retired"]) == 36
        assert len(run["writes"]) == 32
        assert all(re.fullmatch("[0-9A-F]{32}", s[0]) for s in run["samples"])
    assert boot["samples"][81][0] == "FFC3" + "0" * 28
    assert patch["samples"][87][0] == "3C" + "0" * 30
    path = tmp_path / "standalone.html"
    replay.write_page(path, native)
    text = path.read_text(encoding="utf8")
    assert "connect-src 'none'" in text and "<script src=" not in text
    assert "VexRiscv" in text and "SERV" not in text and "@@" not in text
    assert "SIL OPEN FONT LICENSE" in text.upper()
    assert "0xFFC30000000000000000000000000000" not in text  # no hard-coded 128-bit keyframes in JS
    assert (
        json.loads(text.split('id="data">')[1].split("</script>")[0])["runs"][0]["samples"]
        == boot["samples"]
    )
    ids = re.findall(r' id="([^"]+)"', text)
    assert len(ids) == len(set(ids))
    assert not set(re.findall(r'\$\("([A-Za-z0-9]+)"\)', text)) - set(ids)


def test_evidence_requirements_and_inert_page_data(tmp_path):
    for args in (
        dict(game=True),
        dict(console=tmp_path),
        dict(frames=tmp_path),
        dict(project=tmp_path, game=True, phase=tmp_path),
    ):
        with pytest.raises(ValueError):
            replay.dataset(**args)
    with pytest.raises(ValueError, match="lamp word"):
        replay._hex(1 << 128)
    assert replay._hex(1 << 127) == "8" + "0" * 31
    injection = "</script><img src=discard-me>"
    page = replay.render({"top": injection, "embeddedPNG": ["AA=="]})
    assert injection not in page and 'id="png-0">AA==' in page
    assert "embeddedPNG" not in page
    with pytest.raises(ValueError, match="inline image"):
        replay.render({"embeddedPNG": [injection]})


def test_phase_map_requires_unique_named_original_state(tmp_path):
    phase = tmp_path / "phase"
    phase.mkdir()
    file = phase / "state-map.json"
    entries = {"old_a": "phase_q1", "old_b": "phase_q0"}
    file.write_text(json.dumps(entries))
    parsed, info = replay._mapping(tmp_path, True, None, ["phase_q0", "phase_q1"])
    assert parsed == entries and info["bound"] is False
    with pytest.raises(ValueError, match="own phase"):
        replay._mapping(tmp_path, True, phase, ["phase_q0", "phase_q1"])
    file.write_text('{"a":"phase_q0","b":"phase_q0"}')
    with pytest.raises(ValueError, match="bijection"):
        replay._mapping(tmp_path, True, None, ["phase_q0", "phase_q1"])
    file.write_text('{"a":"phase_q0","a":"phase_q1"}')
    with pytest.raises(ValueError, match="duplicate"):
        replay._mapping(tmp_path, True, None, ["phase_q0", "phase_q1"])


def test_retained_state_order_is_checked_against_projected_logic():
    g = Graph()
    left, right = [g.make("IN", n) for n in ("x", "y")]
    g.state_bits = {"x": left, "y": right}
    g.next_bits = {"x": -left, "y": right}
    g.outputs = {"out": left}
    ctx = {
        "graph": g,
        "map": {"retained1": "y", "retained2": "x"},
        "board": {"projected": {"bound": False}},
    }
    sample = dict(edge=0, q_before="101", q_after="111", before_bits="0", input_bits="")
    summary = dict(q_order=["unused", "retained2", "retained1"])
    records, receipt = replay._project([sample], summary, ctx)
    assert (records[0]["q_before"], records[0]["q_after"]) == ("01", "11")
    assert receipt["q_order"] == ["x", "y"]
    with pytest.raises(ValueError, match="does not match"):
        replay._project([dict(sample, q_after="110")], summary, ctx)
    ctx["map"]["unknown"] = "z"
    with pytest.raises(ValueError, match="unknown full-core"):
        replay._project([sample], summary, ctx)


def test_programmed_lamp_only_records_do_not_replace_measured_manual_q(native, tmp_path):
    # Synthetic CSV material for the verifier only, never used in a deliverable.
    boot, patch = deepcopy(native["runs"])
    archive = "1" * 64
    closure = dict(
        top="vex_well8",
        archive_sha256=archive,
        clock=dict(edges=94, period_gt=100, sample_delay_gt=92),
    )
    status = dict(
        status="PASS",
        running=False,
        clock=False,
        world_sha256=archive,
        samples=93,
        program_inputs=[0xC3, 0xF7, 0x3B, 0xFF, 1],
    )
    (tmp_path / "closure.json").write_text(json.dumps(closure))
    (tmp_path / "play-status.json").write_text(json.dumps(status))
    rows = ["edge,status,observed"]
    for edge, sample in enumerate(boot["samples"]):
        lamps = f"{int(sample[0], 16):0128b}"[::-1]
        rows.append(f"{edge},PASS,{lamps}")
    (tmp_path / "run-trace.csv").write_text("\n".join(rows))
    rows = ["edge,rise_gt,sample_gt,led_hex"]
    for edge, sample in enumerate(patch["samples"][5:], 1):
        rows.append(f"{edge},{edge * 100},{edge * 100 + 92},{sample[0]}")
    lamps = tmp_path / "player-lamps.csv"
    lamps.write_text("\n".join(rows))
    patch["observed"] = {
        i: [int(s[0], 16), i + 1, "manual"] for i, s in enumerate(patch["samples"][:16])
    }
    receipt = replay._console(tmp_path, tmp_path, closure, patch)
    assert receipt["additional"] == 82 and receipt["changes"] == 32
    assert len(patch["observed"]) == 98
    assert patch["observed"][15][2] == "manual" and patch["observed"][16][2] == "console"
    rows[32] = rows[32].split(",")[0] + ",3200,3293,0"
    lamps.write_text("\n".join(rows))
    with pytest.raises(ValueError, match="differs"):
        replay._console(tmp_path, tmp_path, closure, patch)
    (tmp_path / "play-status.json").write_text(json.dumps(dict(status, running=True)))
    with pytest.raises(ValueError, match="parked"):
        replay._console(tmp_path, tmp_path, closure, patch)


@pytest.mark.skipif(not shutil.which("node"), reason="optional JavaScript model check")
def test_page_forecast_has_no_fake_cpu_probes_and_never_loses_high_bits(native):
    script = replay.render(native).split("<script>")[-1].split("</script>")[0]
    subprocess.run(["node", "--check"], input=script.encode(), check=True, timeout=10)
    model = script.split("// END VEX MODEL")[0]
    trials = []
    for tiles in ((0, 0), (0xF3, 0xFC), (0xFC, 0xF3), (0xE1, 0xF8), (0xFF, 0xFF), (0x21, 0x80)):
        for steer in range(4):
            ref = well8.reference(patches=tiles, steer=steer)
            words = [w["led_hex"] for w in ref["writes"]]
            command = "/well play %02X %02X" % well8.effective(*tiles, steer)
            trials.append([tiles, steer, words, command])
    basis = native["runs"][1]
    model += "\nconst basis=" + json.dumps(basis) + ",trials=" + json.dumps(trials) + ";\n"
    model += """
      for(const [tiles,steer,words,cmd] of trials){
        const result=VexModel.forecast(tiles,steer,basis);
        if(VexModel.play(tiles,steer)!==cmd)throw Error("bad command");
        if(result.rf.length||result.retired.length||result.fetches.length||
           Object.keys(result.observed).length||result.samples.some(s=>s[1]!==null))throw Error("fake probe");
        result.writes.forEach((w,i)=>{
          if(w.led_hex!==words[i]||result.samples[w.edge][0]!==words[i])throw Error("wrong frame");
        });
      }
      if(VexModel.levers([252,243]).map(v=>v.pins).join()!=="195,247,59,255,1")throw Error("DIP");
    """
    subprocess.run(
        ["node", "--max-old-space-size=32"], input=model.encode(), check=True, timeout=10
    )
