"""Before a lab launch, reject faulty plans even without a previous signoff seal."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from rededa import clock_preflight as check
from rededa import closure, lvs, optimize, weave

ROOT = Path(__file__).resolve().parents[1]


def read(folder, name):
    return json.loads((folder / (name + ".json")).read_bytes())


def dump(folder, name, obj):
    (folder / (name + ".json")).write_text(json.dumps(obj), encoding="utf8")


@pytest.fixture(scope="module")
def oscillator(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys needed to build a physical fixture")
    folder = tmp_path_factory.mktemp("clock-plan")
    src = folder / "flops.sv"
    src.write_text(
        """module flops(input clk, reset, en, output reg [1:0] q);
       always @(posedge clk) begin
          if (reset) q<=2'b01;
          else if(en) q<={q[0],~q[1]};
       end
    endmodule
    """,
        encoding="utf8",
    )
    out = folder / "chip"
    weave.compile_chip(
        [src],
        "flops",
        out,
        optimize.Options(effort="fast", mapper="factor", clock_source="ring", base=72),
        display=False,
        macro="logic",
        auto_edges=8,
    )
    assert closure.preflight(out, derive=True)["timing"]["status"] == "PASS"
    assert not (out / "signoff.json").exists()
    return out


@pytest.fixture(scope="module")
def memory(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("Yosys needed to build a memory fixture")
    out = tmp_path_factory.mktemp("pulse-plan")
    weave.compile_chip(
        [ROOT / "examples/macros/rtl/memory_engine.sv"],
        "memory_engine",
        out,
        optimize.Options(effort="fast", mapper="factor", clock_source="ring", base=74),
        display=False,
        macro="chip",
        auto_edges=6,
        cycles=4,
    )
    assert closure.preflight(out)["timing"]["status"] == "PASS"
    return out


@pytest.fixture()
def trial(oscillator, tmp_path):
    return shutil.copytree(oscillator, tmp_path / "trial")


@pytest.mark.parametrize(
    "failure",
    [
        "sample_early",
        "sample_after_next",
        "missing_reg",
        "same_master",
        "wrong_slave",
        "duplicate_register",
        "wrong_order",
        "missing_q",
        "bad_lamp",
        "wrong_q",
        "reset",
        "omit_reset",
        "changed_start",
        "manual_active",
        "wrong_data",
        "short_trial",
        "wrong_pause",
        "too_short_period",
        "reset_alias",
        "wrong_control",
        "bad_setup",
        "wrong_termination",
        "missing_clock",
    ],
)
def test_first_oscillator_plan_requires_bound_complete_replay(trial, failure):
    s = read(trial, "osc")
    taps = s["registers"]
    if failure == "sample_early":
        s["sampleDelay"] = 1
    if failure == "sample_after_next":
        s["sampleDelay"] = s["period_gt"]
    if failure == "missing_reg":
        taps.pop()
    if failure == "same_master":
        taps[0]["master"] = taps[1]["master"]
    if failure == "wrong_slave":
        taps[1]["slave"][1] += 1
    if failure == "duplicate_register":
        taps[1] = taps[0]
    if failure == "wrong_order":
        taps.reverse()
    if failure == "missing_q":
        s["expected"][0].pop("q")
    if failure == "bad_lamp":
        s["expected"][-1]["out"] = "00" if s["expected"][-1]["out"] != "00" else "11"
    if failure == "wrong_q":
        row = s["expected"][s["pauseAfter"]]
        row["q"] = row["out"] = "00" if row["q"] != "00" else "11"
    if failure == "reset":
        s["resetQ"] = "00"
    if failure == "omit_reset":
        s.pop("reset")
    if failure == "changed_start":
        s["resetQ"] = "1"
    if failure == "manual_active":
        s["inputs"] = s["inputs"][:-1] + "1"
    if failure == "wrong_data":
        s["inputs"] = "000"
    if failure == "short_trial":
        s["expected"].pop()
    if failure == "wrong_pause":
        s["pauseAfter"] = 1
    if failure == "too_short_period":
        s["maxPeriod"] = s["period_gt"] - 1
    if failure == "reset_alias":
        s["reset"] = s["run"]
    if failure == "wrong_control":
        s["feedback"][0] += 1
    if failure == "bad_setup":
        s["lockLimit"] = 1
    if failure == "wrong_termination":
        s["pauseTicks"] = 0
    if failure == "missing_clock":
        s["clock"] = s["run"]
    dump(trial, "osc", s)
    with pytest.raises(ValueError):
        closure.gate(trial)
    assert not (trial / "signoff.json").exists()


@pytest.mark.parametrize(
    "failure",
    [
        "master",
        "slave",
        "d",
        "column_source",
        "receiver",
        "register_names",
        "wrong_event_kind",
        "wrong_reset",
        "report_setup",
        "clock_skew",
        "critical_path",
        "wrong_idle",
        "unexpected_q",
        "report_pin",
        "miss_pin",
        "missing_map",
        "missing_cts",
        "wrong_topology",
    ],
)
def test_preflight_rebinds_register_contacts_timing_and_power_on(trial, failure):
    l = read(trial, "layout")
    r = read(trial, "report")
    regs = list(l["registers"].values())
    if failure in ("master", "slave", "d"):
        regs[0][failure], regs[1][failure] = regs[1][failure], regs[0][failure]
    if failure == "column_source":
        l["events"][0]["source"] = l["events"][1]["source"]
    if failure == "receiver":
        l["events"][0]["receiver"] = l["events"][1]["receiver"]
    if failure == "register_names":
        l["events"][0]["state"] = "other"
    if failure == "wrong_event_kind":
        l["events"][0]["kind"] = "rail"
    if failure == "wrong_reset":
        recipe = read(trial, "recipe")
        recipe["power_on"] = True
        dump(trial, "recipe", recipe)
    if failure == "report_setup":
        r["cts"]["setup_slack_rt"] = -52
    if failure == "clock_skew":
        r["clock_skew_rt"] += 4
    if failure == "critical_path":
        r["critical_path"] = []
    if failure == "wrong_idle":
        l["idle_outputs"][next(iter(l["outputs"]))] ^= 1
    if failure == "unexpected_q":
        l["idle_state"] = {next(iter(l["registers"])): 1}
    if failure == "report_pin":
        r["pads"]["contacts"] = 0
    if failure == "miss_pin":
        r.pop("pads")
    if failure == "missing_map":
        (trial / "pin-map.json").unlink()
    if failure == "missing_cts":
        r["cts"].pop("min_half_rt")
    if failure == "wrong_topology":
        r["core"]["area"] += 1
    dump(trial, "layout", l)
    dump(trial, "report", r)
    with pytest.raises(ValueError):
        closure.gate(trial)
    assert not (trial / "signoff.json").exists()


def test_historical_clock_reports_allow_only_complete_known_field_groups(oscillator):
    stats = closure._plain(lvs.extract(read(oscillator, "layout")).stats)
    r = read(oscillator, "report")
    r["formal"].pop("source_manifest_sha256")
    missing = ("feedback_rt", "guard_rt", "min_half_rt", "readout_rt", "setup_slack_rt")
    for j, field in enumerate(missing):
        r["cts"].pop(field)
        if j < len(missing) - 1:
            with pytest.raises(ValueError, match="CTS"):
                check.timing_fields(r, stats)
    check.timing_fields(r, stats)
    r["cts"]["insertion_rt"] += 1
    with pytest.raises(ValueError, match="CTS"):
        check.timing_fields(r, stats)


@pytest.mark.parametrize(
    "failure",
    [
        "empty",
        "delay",
        "width",
        "duplicate",
        "wrong_order",
        "position",
        "sample",
        "bad_inputs",
        "fake_reset",
        "shape",
        "bad_q",
        "missing_lamp",
        "weaken_cts",
    ],
)
def test_aperture_without_real_time_clock_data_requires_live_pulse_endpoints(
    memory, tmp_path, failure
):
    s = read(memory, "osc")
    layout = read(memory, "layout")
    r = read(memory, "report")
    rec = read(memory, "recipe")
    stats = closure._plain(lvs.extract(layout).stats)
    if failure == "empty":
        s["pulses"] = []
    if failure == "delay":
        s["pulses"][0]["delay_gt"] += 1
    if failure == "width":
        s["pulses"][0]["width_gt"] -= 1
    if failure == "duplicate":
        s["pulses"][1]["name"] = s["pulses"][0]["name"]
    if failure == "wrong_order":
        s["pulses"].reverse()
    if failure == "position":
        s["pulses"][0]["pos"][0] += 1
    if failure == "sample":
        s["sampleDelay"] = 1
    if failure == "bad_inputs":
        s["inputs"] = "01"
    if failure == "fake_reset":
        s["reset"] = s["root"]
    if failure == "shape":
        s["registers"] = [{}]
    if failure == "bad_q":
        s["expected"][1]["q"] = "0" * 40
    if failure == "missing_lamp":
        s["expected"][0]["out"] = ""
    if failure == "weaken_cts":
        r["cts"]["pulse_width_rt"] = 5
    dump(tmp_path, "osc", s)
    for file in ("layout.json", "physical.json"):
        shutil.copyfile(memory / file, tmp_path / file)
    with pytest.raises(ValueError):
        check.timing_fields(r, stats)
        check._oscillator(tmp_path, layout, r, rec, stats)


def test_floorplan_and_machine_readable_master_timing_are_semantically_bound(
    memory, tmp_path
):
    out = shutil.copytree(memory, tmp_path / "fixture")
    plan = read(out, "floorplan")
    original = copy.deepcopy(plan)
    plan["timing"] = {"period_rt": 1, "read_rt": 1}
    dump(out, "floorplan", plan)
    with pytest.raises(ValueError, match="floorplan timing"):
        closure.gate(out)
    dump(out, "floorplan", original)
    library = read(out, "library")
    row = library["masters"][0]
    folder = out / row["path"]
    view = folder / (row["module"] + ".lib")
    view.write_bytes(b"library (other) {}\n")
    manifest = read(folder, "manifest")
    manifest["files"][view.name] = closure.digest(view)
    dump(folder, "manifest", manifest)
    row["manifest_sha256"] = closure.digest(folder / "manifest.json")
    dump(out, "library", library)
    with pytest.raises(ValueError, match="macro view"):
        closure.gate(out)


@pytest.mark.parametrize(
    "name",
    ["bcd_counter", "sram_8x8", "banked_sram", "serv_compact", "pixel_count", "sweep"],
)
def test_older_published_contracts_are_rechecked_without_rewriting_them(name):
    out = ROOT / "build/v2" / name
    if not (out / "signoff.json").exists():
        pytest.skip("optional signed release")
    layout = read(out, "layout")
    expected = read(out, "signoff")
    assert (
        closure.implementation(out, read(out, "report"), layout, read(out, "recipe"))
        == expected
    )


@pytest.mark.parametrize(
    "fault", ["wrong_lamp", "extra_clock", "wrong_state", "missing"]
)
def test_bad_cold_program_is_rejected_before_an_initial_launch(memory, tmp_path, fault):
    out = shutil.copytree(memory, tmp_path / "unchecked")
    data = read(out, "cold-program")
    if fault == "missing":
        (out / "cold-program.json").unlink()
    else:
        row = data["samples"][1]
        if fault == "wrong_lamp":
            row[1] = str(1 - int(row[1][0])) + row[1][1:]
        if fault == "wrong_state":
            row[2] = str(1 - int(row[2][0])) + row[2][1:]
        if fault == "extra_clock":
            row[0] = row[0][:-1] + "1"
        dump(out, "cold-program", data)
    with pytest.raises(ValueError, match="cold"):
        closure.gate(out)
    assert not (out / "signoff.json").is_file()
