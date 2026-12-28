"""Local fixture checks. Synthetic activity samples never enter a released world."""

import base64
import csv
import json
import struct

import pytest

from rededa import inspector


def save(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def design(d):
    raw = {
        "format": "weave/2",
        "top": "tiny",
        "inputs": {"a": [0, 64, 0]},
        "outputs": {"y": [2, 64, 0]},
        "blocks": [
            [0, 64, 0, "lever[face=floor,facing=west]", "IN.a", "input"],
            [1, 64, 0, "repeater[facing=west,delay=1]", "L0.3", "x"],
            [2, 64, 0, "redstone_lamp", "L0.3", "output"],
        ],
        "size": [3, 1, 1],
        "stages": [{"stage": 0, "y": 64, "axis": "X", "nets": [3]}],
        "cells": [],
        "events": [],
        "registers": {},
        "vias": [],
    }
    save(d / "layout.json", raw)
    save(d / "vectors.json", [["0", "0"], ["1", "1"]])
    save(
        d / "physical.json",
        {
            "nodes": {"1": ["IN", []], "2": ["BUF", [1]], "3": ["BUF", [2]]},
            "positions": {"1": [0, 64, 0], "2": [1, 64, 0], "3": [2, 64, 0]},
            "inputs": {"a": 1},
            "outputs": {"y": 3},
            "clock": None,
            "state": {},
            "next": {},
        },
    )
    (d / "input.sv").write_text(
        "// </script><script>throw 'unsafe'</script>\n", encoding="utf8"
    )
    return raw


def with_trace(d, bad=False):
    save(
        d / "report.json",
        {
            "top": "tiny",
            "blocks": 3,
            "game": {"status": "PASS"},
            "formal": {"status": "PROVED"},
            "activity": {
                "tests": 3,
                "changes": 8,
                "neighbor_calls": 15,
                "dust_changes": 0,
            },
        },
    )
    with (d / "reloaded.csv").open("w", encoding="ascii", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            ["tick", "inputs", "expected", "observed", "cell_power_hex", "status"]
        )
        for i, val in enumerate("010"):
            w.writerow([30 * (i + 1), val, val, "0" if bad else val, "", "PASS"])
    with (d / "reloaded_activity.csv").open("w", encoding="ascii", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(
            [
                "vector",
                "changes",
                "neighbor_calls",
                "dust_changes",
                "max_changes_per_gt",
            ]
        )
        for i in range(3):
            w.writerow([i, 4 if i else 0, 5, 0, i])


def test_portable_offline_snapshot_and_packed_data(tmp_path):
    original = design(tmp_path)
    data, bits = inspector.payload(tmp_path)
    layout = data["layout"]
    assert data["connections"]["arcs"] == [(0, 1)]
    assert data["trace"]["real"] is False and data["trace"]["lines"][1][2] is None
    assert not data["report"]["formal"]
    assert layout["n"] == sum(layout["materials"].values()) == 3
    assert layout["low"] == [0, 64, 0] and layout["high"] == [2, 64, 0]
    unpacked = list(struct.iter_unpack("<iiiiii", base64.b64decode(bits)))
    rows = [
        [x, y, z, layout["states"][s], layout["tags"][t], layout["roles"][r]]
        for x, y, z, s, t, r in unpacked
    ]
    assert rows == original["blocks"]
    path = inspector.render(tmp_path)
    result = path.read_text(encoding="utf8")
    assert "data:font/woff2;base64," in result and "connect-src 'none'" in result
    assert "__DATA__" not in result and "__VOXELS__" not in result
    assert "</script><script>throw" not in result and "\\u003c/script\\u003e" in result
    assert "<script src=" not in result
    assert inspector.render(tmp_path).read_text(encoding="utf8") == result


def test_verified_samples_and_activity(tmp_path):
    design(tmp_path)
    with_trace(tmp_path)
    data, _ = inspector.payload(tmp_path)
    assert data["trace"]["real"] and data["trace"]["restore"]
    assert data["trace"]["lines"][1] == ["1", "1", "1", 60, ""]
    assert data["activityRows"] == [[0, 5, 0, 0], [4, 5, 0, 1], [4, 5, 0, 2]]


def test_false_pass_is_downgraded(tmp_path):
    design(tmp_path)
    with_trace(tmp_path, bad=True)
    data, _ = inspector.payload(tmp_path)
    assert data["report"]["game"]["status"] == "UNCONFIRMED"
    assert not data["trace"]["real"] and data["activityRows"] is None


def test_inconsistent_proof(tmp_path):
    design(tmp_path)
    with_trace(tmp_path)
    (tmp_path / "formal").mkdir()
    save(
        tmp_path / "formal/equivalence.json",
        {"status": "PROVED", "physical_graph_sha256": "wrong"},
    )
    data, _ = inspector.payload(tmp_path)
    assert data["report"]["formal"]["status"] == "UNKNOWN"
    save(tmp_path / "formal/equivalence.json", {"status": "COUNTEREXAMPLE"})
    data, _ = inspector.payload(tmp_path)
    assert data["report"]["formal"]["status"] == "UNKNOWN"


def test_no_game_evidence_and_inconsistent_geometry(tmp_path):
    l = design(tmp_path)
    save(
        tmp_path / "report.json",
        {"top": "tiny", "blocks": 3, "game": {"status": "PASS"}},
    )
    data, _ = inspector.payload(tmp_path)
    assert data["report"]["game"]["status"] == "UNCONFIRMED"
    l["size"] = [3, 2, 1]
    save(tmp_path / "layout.json", l)
    with pytest.raises(ValueError, match="size"):
        inspector.render(tmp_path)


def test_independent_clock_edges_pause_and_arrivals(tmp_path):
    layout = design(tmp_path)
    layout.update(
        registers={"q": {"master": [0, 64, 0], "slave": [1, 64, 0]}},
        pads=[
            {
                "name": "RUN",
                "kind": "run",
                "contact": [0, 64, 0],
                "socket": [1, 64, 0],
                "facing": "west",
            }
        ],
        oscillator={"period_gt": 80, "run": [0, 64, 0], "root": [1, 64, 0]},
    )
    save(tmp_path / "layout.json", layout)
    save(
        tmp_path / "report.json",
        {
            "top": "tiny",
            "blocks": 3,
            "cts": {"skew_rt": 1, "insertion_rt": 4},
            "autonomous": {"status": "PASS", "edges": 3},
        },
    )
    edges = tmp_path / "run-trace.csv"
    skew = tmp_path / "clock-skew.csv"
    with edges.open("w", newline="") as ef, skew.open("w", newline="") as sf:
        a, b = csv.writer(ef), csv.writer(sf)
        a.writerow(
            [
                "edge",
                "segment",
                "rise_gt",
                "fall_gt",
                "period_gt",
                "high_gt",
                "low_gt",
                "sample_gt",
                "run",
                "clock",
                "root",
                "inputs",
                "expected_q",
                "observed_q",
                "expected",
                "observed",
                "status",
            ]
        )
        b.writerow(
            [
                "edge",
                "segment",
                "phase",
                "root_gt",
                "bit",
                "name",
                "master_gt",
                "slave_gt",
                "master_delay_gt",
                "slave_delay_gt",
                "skew_gt",
                "status",
            ]
        )
        for j, rise in enumerate([10, 90, 300]):
            group = "resume" if j == 2 else "run"
            a.writerow(
                [
                    j,
                    group,
                    rise,
                    rise + 40,
                    80 if j == 1 else "",
                    40,
                    40 if j == 1 else "",
                    rise + 30,
                    1,
                    0,
                    1,
                    0,
                    1,
                    1,
                    0,
                    0,
                    "PASS",
                ]
            )
            for phase, t in (("rise", rise), ("fall", rise + 40)):
                b.writerow([j, group, phase, t, 0, "q", t + 8, t + 7, 8, 7, -1, "PASS"])
    save(
        tmp_path / "osc.json",
        {
            "expected": [{"q": "1", "out": "0"}] * 3,
            "registers": [{"name": "q"}],
            "inputs": "0",
            "pauseAfter": 2,
            "sampleDelay": 30,
            "pauseTicks": 3,
            "maxSkew": 1,
        },
    )
    hold = tmp_path / "clock-hold.csv"
    stable = "tick,elapsed_gt,run,clock,root,observed_q,observed,status\n" + "".join(
        f"{150 + j},{j},0,0,0,1,0,PASS\n" for j in range(4)
    )
    hold.write_text(stable)
    data, _ = inspector.payload(tmp_path)
    assert not data["trace"]["real"]
    assert data["report"]["autonomous"]["status"] == "PASS"
    assert data["report"]["cts"]["insertion_rt"] == 4
    assert data["layout"]["pads"][0]["facing"] == "west"
    clock = data["clockTrace"]
    assert clock["issues"] == []
    assert clock["qOrder"] == ["q"]
    assert [r["period"] for r in clock["edges"]] == [None, 80, None]
    assert clock["branches"]["q"]["rise"] == [[8, 8], [7, 7], [-1, -1]]
    assert clock["pair_gt"] == clock["spread_gt"] == 1
    assert clock["hold"] == {"start": 150, "duration": 3, "samples": 4}
    hold.write_text(stable.replace("152,2,0,0,0,1", "152,2,0,0,0,0"))
    data, _ = inspector.payload(tmp_path)
    assert data["report"]["autonomous"]["status"] == "UNCONFIRMED"
    assert "hold" not in data["clockTrace"]
    hold.write_text(stable)
    skew.write_text(skew.read_text().replace("8,7,-1,PASS", "8,7,1,PASS"))
    data, _ = inspector.payload(tmp_path)
    assert data["report"]["autonomous"]["status"] == "UNCONFIRMED"
    assert not data["clockTrace"]["branches"]
    edges.write_text(edges.read_text().replace("90,130,80", "90,130,81"))
    data, _ = inspector.payload(tmp_path)
    assert data["clockTrace"]["issues"]
    assert not data["clockTrace"]["edges"]


def test_hierarchy_outlines_and_physical_precedence(tmp_path):
    layout = design(tmp_path)
    die = {"low": [-1, 61, -2], "high": [3, 65, 2]}
    core = {"low": [0, 64, 0], "high": [2, 64, 0]}
    macro = {
        "name": "mem</script>",
        "master": "bank",
        "kind": "sram",
        "orient": "MY",
        "depth": 8,
        "width": 4,
        "low": [0, 64, 0],
        "high": [1, 64, 0],
    }
    plan = {"name": "different", "die": die, "core": core, "instances": [macro]}
    save(tmp_path / "floorplan.json", plan)
    assert not inspector.payload(tmp_path)[0]["regions"]
    save(tmp_path / "floorplan.json", plan | {"name": "tiny"})
    regions = inspector.payload(tmp_path)[0]["regions"]
    assert [r["type"] for r in regions] == ["die", "core", "macro"]
    assert regions[0]["low"] == [-1, 61, -2]
    assert regions[2]["orient"] == "MY" and regions[2]["width"] == 4
    html = inspector.render(tmp_path).read_text(encoding="utf8")
    assert "mem</script>" not in html and "mem\\u003c/script" in html
    assert "location.hash==='#preview'" in html
    save(tmp_path / "layout.json", layout | {"die": core})
    assert inspector.payload(tmp_path)[0]["regions"][0]["low"] == core["low"]
    save(tmp_path / "layout.json", layout | {"die": die | {"high": [-2, 65, 2]}})
    with pytest.raises(ValueError, match="outline"):
        inspector.render(tmp_path)


def test_pulse_timestamps_preserve_distinct_rise_fall_and_absolute_gt(tmp_path):
    from rededa import bankaudit

    path = tmp_path / "bank-pulses.csv"
    stamps = [
        [0, "run", 100, 0, "A", 110, 126, 10, 16, 10, 16, "PASS"],
        [0, "run", 100, 1, "B", 122, 142, 22, 20, 22, 20, "PASS"],
        [1, "resume", 500, 0, "A", 510, 526, 10, 16, 10, 16, "PASS"],
        [1, "resume", 500, 1, "B", 522, 542, 22, 20, 22, 20, "PASS"],
    ]
    with path.open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(bankaudit._HEADER.split(","))
        writer.writerows(stamps)
    probes = [
        {"name": "A", "pos": [1, 64, 0], "delay_gt": 10, "width_gt": 16},
        {"name": "B", "pos": [2, 64, 0], "delay_gt": 22, "width_gt": 20},
    ]
    ev = bankaudit.clock._Evidence(tmp_path)
    checked = bankaudit._waves(
        ev,
        {"pulses": probes},
        [(100, 140, 152), (500, 540, 552)],
        1,
        {"skew_rt": 33, "bank_skew_rt": 6, "pulse_width_rt": 8},
    )
    audit = dict(checked, status="PASS", edges=2, evidence_sha256=ev.sha.hexdigest())
    roots = [{"rise": 100, "segment": "run"}, {"rise": 500, "segment": "resume"}]
    pulse = inspector._pulse_samples(tmp_path, roots, audit)
    assert pulse["riseSkew"] == 12 and pulse["fallSkew"] == 16
    assert pulse["count"] == 4 and pulse["digest"] == ev.sha.hexdigest()
    assert pulse["samples"] == [[[110, 126], [122, 142]], [[510, 526], [522, 542]]]
    assert "static_word_line_skew_gt" not in pulse
    # The viewer checks that the stamps embedded after the audit are the
    # stamps actually read from the same source and corresponding root.
    path.write_text(path.read_text().replace("522,542", "523,542"), encoding="utf8")
    with pytest.raises(ValueError, match="changed"):
        inspector._pulse_samples(tmp_path, roots, audit)


def test_aperture_does_not_fall_back_to_dual_latch_or_expected_values(tmp_path):
    layout = design(tmp_path)
    layout["registers"] = {"word": {"q": [2, 64, 0], "lock": [1, 64, 0]}}
    save(tmp_path / "layout.json", layout)
    report = {
        "top": "tiny",
        "blocks": 3,
        "cts": {
            "skew_rt": 26,
            "bank_skew_rt": 0,
            "pulse_sources": [{"position": [0, 64, 0], "open_rt": 5, "width_rt": 8}],
        },
        "autonomous": {"mode": "aperture", "status": "NOT_RUN"},
    }
    save(tmp_path / "report.json", report)
    clock = inspector.payload(tmp_path)[0]["clockTrace"]
    assert clock["mode"] == "aperture" and not clock["issues"]
    assert not clock["edges"] and "pulses" not in clock
    report["autonomous"]["status"] = "PASS"
    save(tmp_path / "report.json", report)
    assert (
        inspector.payload(tmp_path)[0]["report"]["autonomous"]["status"]
        == "UNCONFIRMED"
    )
    (tmp_path / "run-trace.csv").write_text(
        "edge,segment,rise_gt,fall_gt,period_gt,high_gt,low_gt,sample_gt,run,clock,root,"
        "inputs,expected_q,observed_q,expected,observed,status\n"
        "0,run,100,140,,40,,152,1,0,0,0,1,1,1,1,PASS\n",
        encoding="utf8",
    )
    (tmp_path / "clock-skew.csv").write_text("unrelated\n", encoding="utf8")
    got = inspector.payload(tmp_path)[0]
    assert got["clockTrace"]["edges"][0]["rise"] == 100
    assert any("bank-pulses.csv" in e for e in got["clockTrace"]["issues"])
    assert got["report"]["autonomous"]["status"] == "UNCONFIRMED"
    (tmp_path / "bank-pulses.csv").write_text("edge,status\n0,PASS\n", encoding="utf8")
    bad = inspector.payload(tmp_path)[0]
    assert bad["clockTrace"]["issues"]
    assert "pulses" not in bad["clockTrace"]
    assert not bad["clockTrace"]["branches"]
    assert "qOrder" not in bad["clockTrace"]
    assert bad["report"]["autonomous"]["status"] == "UNCONFIRMED"


def test_two_phase_samples_are_not_state_bits_or_writeback_skew(tmp_path):
    """The sampler is the middle CSV entry, and the two late widths differ."""
    from rededa import bankaudit

    probes = [
        {"name": "array", "pos": [4, 70, 0], "delay_gt": 44, "width_gt": 16},
        {"name": "temp", "pos": [8, 70, 0], "delay_gt": 14, "width_gt": 12},
        {"name": "control", "pos": [2, 70, 0], "delay_gt": 50, "width_gt": 14},
    ]
    plan = {
        "skew_rt": 22,
        "bank_skew_rt": 18,
        "pulse_width_rt": 6,
        "capture_bits": 4,
        "sample_source": [8, 70, 0],
        "commit_skew_rt": 3,
    }
    roots = [{"rise": 100, "segment": "run"}, {"rise": 400, "segment": "resume"}]
    with (tmp_path / "bank-pulses.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.writer(f)
        writer.writerow(bankaudit._HEADER.split(","))
        for j, row in enumerate(roots):
            for bank, probe in enumerate(probes):
                t = row["rise"]
                delay, width = probe["delay_gt"], probe["width_gt"]
                writer.writerow(
                    [
                        j,
                        row["segment"],
                        t,
                        bank,
                        probe["name"],
                        t + delay,
                        t + delay + width,
                        delay,
                        width,
                        delay,
                        width,
                        "PASS",
                    ]
                )
    ev = bankaudit.clock._Evidence(tmp_path)
    checked = bankaudit._waves(
        ev, {"pulses": probes}, [(100, 160, 176), (400, 460, 476)], 1, plan
    )
    audit = dict(checked, status="PASS", edges=2, evidence_sha256=ev.sha.hexdigest())
    view = inspector._pulse_samples(tmp_path, roots, audit)
    assert view["sampleIndex"] == 1 and view["captureBits"] == 4
    assert view["phaseGap"] == 30 and view["commitSkew"] == 6
    assert view["commitFallSkew"] == 4
    assert view["riseSkew"] == 36 and view["fallSkew"] == 38
    assert view["samples"][1] == [[444, 460], [414, 426], [450, 464]]
    for change in (
        {"sample_pulse": "array"},
        {"phase_gap_gt": 36},
        {"commit_skew_gt": 36},
    ):
        with pytest.raises(ValueError, match="phases"):
            inspector._pulse_samples(tmp_path, roots, audit | change)


def test_capture_paths_are_distinct_from_visible_registers(tmp_path):
    layout = design(tmp_path)
    layout["registers"] = {"word": {"q": [2, 64, 0], "lock": [1, 64, 0]}}
    layout["captures"] = {"$sample0": {"q": [0, 64, 0], "lock": [1, 64, 0]}}
    save(tmp_path / "layout.json", layout)
    report = {
        "top": "tiny",
        "blocks": 3,
        "registers": 1,
        "clock_paths": {"word": {"open_rt": 100, "close_rt": 108}},
        "capture_paths": {"$sample0": {"open_rt": 24, "close_rt": 32}},
        "cts": {
            "capture_bits": 1,
            "manual_to_root_rt": 5,
            "sample_source": [0, 64, 0],
            "commit_skew_rt": 2,
            "last_sample_close_rt": 32,
            "first_commit_rt": 100,
        },
        "autonomous": {"mode": "aperture", "status": "NOT_RUN"},
    }
    save(tmp_path / "report.json", report)
    data = inspector.payload(tmp_path)[0]
    assert data["report"]["registers"] == 1
    assert list(data["layout"]["registers"]) == ["word"]
    assert list(data["layout"]["captures"]) == ["$sample0"]
    assert data["report"]["capture_paths"] == report["capture_paths"]
    assert data["report"]["clock_paths"] == report["clock_paths"]
    assert "qOrder" not in data["clockTrace"] and "pulses" not in data["clockTrace"]


def test_identical_clock_tags_do_not_merge_sampling_and_writeback_networks():
    from rededa import arrayinfer, assembly, macrogen

    source = inspector.ROOT / "examples/macros/rtl/sweep.sv"
    d = arrayinfer.split(source, "sweep", allow_feedback=True)
    tech = json.loads(inspector.DEFAULT_PDK.read_text(encoding="utf8"))
    masters = {
        m.path: macrogen.make(macrogen.Spec("sram", m.depth, m.width))
        for m in d.instances
    }
    chip, phy = assembly.build(d, masters, tech, base=80)
    layout = chip.layout("sweep")
    layout.update(memories=chip.memories, captures=chip.captures)
    assert len(chip.captures) == 4 and len(chip.registers) == 27
    topology = inspector._phase_paths(layout)
    assert topology is not None
    for row in layout["blocks"]:
        row[4] = "shared"
    assert inspector._phase_paths(layout) == topology
    sample, commit = (
        {tuple(layout["blocks"][idx][:3]) for edge in topology[kind] for idx in edge}
        for kind in ("sample", "commit")
    )
    assert phy.stats["cts"]["sample_source"] in sample - commit
    assert all(reg["lock"] in sample - commit for reg in chip.captures.values())
    assert all(reg["lock"] in commit - sample for reg in chip.registers.values())
    assert layout["inputs"]["clk"] in sample & commit
    layout["captures"]["$sample0"]["lock"] = next(iter(chip.registers.values()))["lock"]
    assert inspector._phase_paths(layout) is None
