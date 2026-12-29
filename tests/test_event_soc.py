"""Physical evidence for hierarchical registers, autonomous clocks and launch links."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from minechip import eventboard
from rededa import delivery, lvs, weave
from rededa.frontend import event_soc
from rededa.frontend.events import parse
from rededa.pnr.events import build
from rededa.verify import event_clock, event_program
from rededa.verify.events import Extracted

BASE = Path(__file__).resolve().parents[1] / "examples" / "clocked"
SOC = [BASE / "soc_banks.sv", BASE / "soc_lane.sv"]


def hdl(name):
    return (BASE / (name + ".sv")).read_text(encoding="utf8")


def test_elaboration_has_no_64_state_ceiling_and_preserves_local_clocks():
    source = event_soc.sources(SOC)
    design = event_soc.parse(source, "soc_banks", {"WIDTH": 33}, copper=True)
    assert len(design.fabric().state_bits) == 66
    assert design.clocks == ["left_clk", "right_clk"]
    assert design.banks["a.stored[32]"]["clock"] == "left_clk"
    assert design.banks["b.stored[32]"]["clock"] == "right_clk"
    assert all(b["enable"] == ("write", 1) for b in design.banks.values())
    with pytest.raises(ValueError, match="clock used as process data"):
        event_soc.parse("module top(input c,output reg q);always @(posedge c) q<=c; endmodule")


def test_generate_clocks_and_child_alias_rejection():
    src = """module leaf(input c,e,d, output reg q);
    always @(posedge c) if(e) q<=d;
    endmodule
    module top(input clk, en, input [3:0] data, output [3:0] out);
    genvar i;
    generate for(i=0;i<4;i=i+1) begin : lane
    leaf ff(.c(clk),.e(en),.d(data[i]),.q(out[i]));
    end endgenerate
    endmodule"""
    d = event_soc.parse(src, "top", copper=True)
    assert len(d.banks) == 4 and all(b["clock"] == "clk" for b in d.banks.values())
    with pytest.raises(ValueError, match="clock used as process data"):
        event_soc.parse(src.replace(".d(data[i])", ".d(clk)"), "top")


def test_native_build_hierarchical_banks_and_signed_replay(tmp_path):
    out = tmp_path / "events"
    r = weave.build(SOC, out=out, parameters={"WIDTH": 2})["report"]
    assert r["registers"] == 4 and r["formal"]["status"] == "PROVED"
    assert r["clocks"] == ["left_clk", "right_clk"]
    assert "__mc_event_step" not in (out / "source/design.sv").read_text()
    assert "__mc_event_step" in (out / "input.sv").read_text()
    assert eventboard.verify(out)[2]["core"]["parameters"] == {"WIDTH": 2}
    spec = json.loads((out / "design.json").read_bytes())
    spec["parameters"]["WIDTH"] = 3
    (out / "design.json").write_text(json.dumps(spec), encoding="utf8")
    with pytest.raises(ValueError, match="differs"):
        eventboard.verify(out)


def test_two_actual_independent_rings_poweroff_restart_and_limits(tmp_path):
    out = tmp_path / "soc"
    r = weave.build(
        SOC,
        out=out,
        parameters={"WIDTH": 2},
        physical=dict(mapper="bulb", clock_source="ring", max_period_gt=336),
        clock_periods={"left_clk": 320, "right_clk": 336},
    )["report"]
    assert r["formal"]["status"] == "PROVED"
    assert r["registers"] == len(r["core"]["copper_bits"]) == 4
    assert r["constraints"]["status"] == "PASS"
    assert r["predicted"]["oscillator"]["recovery"] == "PASS"
    board, _, _ = eventboard.verify(out)
    assert "RUN.left_clk" in board.inputs and "RUN.right_clk" in board.inputs
    assert (out / "test.txt").read_text().count("pulse ") == 4
    for n, run in zip((3, 2), r["predicted"]["oscillator"]["bursts"], strict=True):
        for clock, period in (("left_clk", 320), ("right_clk", 336)):
            edges = run["roots"][clock]
            assert len(edges) == n * 2
            assert all(b[0] - a[0] == period // 2 for a, b in zip(edges, edges[1:]))
            assert [v for t, v in edges] == [1, 0] * n
    assert delivery.audit(out)["state"] == "parked-layout"
    layout = json.loads((out / "layout.json").read_bytes())
    layout["rings"]["right_clk"]["period_gt"] += 4
    with pytest.raises(ValueError, match="CLK.PERIOD"):
        Extracted(layout)


def test_held_grant_cdc_excludes_both_writers_and_rejects_unmasked_transfer(tmp_path):
    out = tmp_path / "mail"
    report = weave.build(
        BASE / "soc_mailbox.sv", out=out, physical={"clock_source": "ring", "mapper": "bulb"}
    )["report"]
    cross = [r for r in report["crossings"] if r["cross_domain"]]
    assert len(cross) == 1
    grant = cross[0]["interlock"]
    assert (
        grant["grant"] == "load" and grant["source_level"] == 1 and grant["destination_level"] == 0
    )
    rows = [c for c in eventboard.verify(out)[0].cases if c.get("pulses")]
    assert rows[0]["drive"][2] != rows[1]["drive"][2]
    assert rows[0]["state"][0] == rows[1]["state"][1]
    bad = parse(hdl("soc_mailbox").replace("!load", "load"))
    bad.rings = dict.fromkeys(bad.clocks, 512)
    with pytest.raises(ValueError, match="unprotected asynchronous CDC"):
        Extracted(build(bad, weave.load_process(weave.PDK)))


@pytest.mark.parametrize("distance", [7, 69, 256])
def test_registered_paths_reset_filter_and_recovery_from_actual_contacts(distance):
    design = parse(hdl("event_counter"))
    design.internal_span = design.reset_span = distance
    layout = build(design, weave.load_process(weave.PDK))
    net = Extracted(layout)
    assert len(net.links) == 5
    assert all(row["span"] == distance for row in net.rail_check["links"].values())
    cases, forecast, _, _ = event_program.run(design, net, event_program.program(design))
    from rededa.verify.event_links import glitches

    glitches(net, cases, forecast)
    assert forecast["reset_glitches"]["injected"] == 6
    assert forecast["reset_glitches"]["escaped"] == 0
    assert sum(len(row.get("pulses", ())) for row in cases) == 6
    bad = lvs.layout_blocks(layout)
    sensor = net.links["launch.q[1]"]["segments"][0]["observer"]
    bad[sensor] = "observer[facing=up]"
    with pytest.raises(ValueError):
        Extracted(layout, bad)
    bad = lvs.layout_blocks(layout)
    tx = net.links["reset.clear"]["source"]
    x, y, z = tx
    pin = x - 2, y - 2, z
    bad[pin] = bad[pin].replace("delay=4", "delay=3")
    with pytest.raises(ValueError, match="reset glitch filter"):
        Extracted(layout, bad)


def test_copper_mask_operates_on_changes_and_rejects_unsafe_ring_or_budget(tmp_path):
    plain = parse(hdl("bulb_bank"))
    copper = parse(hdl("bulb_bank"), copper=True)
    pdk = weave.load_process(weave.PDK)
    full = Extracted(build(plain, pdk))
    optimized = Extracted(build(copper, pdk))
    assert len(optimized.bulbs) == 4 and len(optimized.e.b) < len(full.e.b)
    for d, n in ((plain, full), (copper, optimized)):
        cases, _, _, _ = event_program.run(
            d, n, [{"mask": 15, "en": 1}, {"clk": 1}, {"mask": 0}, {"clk": 0}, {"clk": 1}]
        )
        assert cases[1]["state"] == cases[-1]["state"] == "1111"
    with pytest.raises(ValueError, match="settling budget"):
        event_clock.choose(copper, pdk, {"clk": 96})
    with pytest.raises(ValueError, match="multiples of 4"):
        event_clock.choose(copper, pdk, {"clk": 101})
    with pytest.raises(ValueError, match="budget exceeded"):
        weave.build(
            BASE / "bulb_bank.sv",
            out=tmp_path / "under",
            physical={"mapper": "bulb", "max_blocks": 10},
        )


def test_desktop_flags_preserve_order_includes_macros_and_parameter(tmp_path):
    top = tmp_path / "shell.sv"
    top.write_text(
        '`include "iface.svh"\n' + hdl("soc_banks").replace("WIDTH=4", "WIDTH=`DEFAULT_WIDTH")
    )
    (tmp_path / "iface.svh").write_text("`define DEFAULT_WIDTH 1\n")
    out = tmp_path / "out"
    eventboard.main(
        [
            str(top),
            str(SOC[1]),
            "--out",
            str(out),
            "--top",
            "soc_banks",
            "-I",
            str(tmp_path),
            "-D",
            "CHECK",
            "-P",
            "WIDTH=2",
            "--clock-source",
            "ring",
            "--clock-period",
            "left_clk=336",
            "--mapper",
            "bulb",
            "--max-blocks",
            "1200",
        ]
    )
    report = eventboard.verify(out)[2]
    assert report["registers"] == 4 and report["clock_sources"]["left_clk"]["period_gt"] == 336
