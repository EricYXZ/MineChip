"""Physical multi-macro links, frozen stateful cores and replayable expansion boards."""

import json
from pathlib import Path
import zipfile

import pytest

from minechip import cli, link, link_overlay
from rededa import delivery, formal, weave
from rededa.export.logic_link import pack, verify_zip
from rededa.pnr import chip_network as network
from rededa.pnr.logic_link import read_master
from rededa.verify import device_lab as lab

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "links"


@pytest.fixture(scope="module")
def bank(tmp_path_factory):
    root = tmp_path_factory.mktemp("network")
    for name in ("request", "polarity", "mute", "led_bank", "led_invert", "nibble_cpu"):
        options = (
            ["--mapper", "compound"]
            if name in ("request", "polarity", "mute")
            else [
                "--mapper",
                "factor",
                "--macro",
                "logic",
                "--clock-source",
                "external",
                "--topology",
                "matrix",
            ]
        )
        assert cli.main(
            [
                str(EXAMPLES / (name + ".sv")),
                *options,
                "--effort",
                "fast",
                "--out",
                str(root / name),
            ]
        ) in (None, 0)
    return root


def test_multifile_header_and_parameter_are_bound(bank, tmp_path):
    master = tmp_path / "wide"
    weave.build(
        [EXAMPLES / "wide_request.sv", EXAMPLES / "any_bit.sv"],
        out=master,
        display=False,
        parameters={"W": 12},
        physical={"mapper": "factor", "effort": "fast"},
    )
    z = tmp_path / "wide.zip"
    pack(master, z)
    with zipfile.ZipFile(z) as archive:
        assert any(name.endswith(".svh") for name in archive.namelist())
    assert verify_zip(z)["top"] == "wide_request"
    out = tmp_path / "linked"
    link.compile_link(z, bank / "polarity", out, send="req", receive="req", io="rail")
    z.unlink()
    board, _, data = link.verify(out)
    assert len(board.inputs) == 13
    assert len(board.cases) < 500
    assert data["formal"]["status"] == "PROVED"
    assert ".W(12)" in (out / "input.sv").read_text()
    for row in board.cases:
        values = dict(zip(board.inputs, map(int, row["drive"]), strict=True))
        invert = values.pop("dst_invert")
        assert int(row["observed"]) == any(values.values()) ^ invert
    header = next((out / "masters/src/formal/rtl").glob("*.svh"))
    header.write_text("changed")
    with pytest.raises(ValueError, match="signoff"):
        link.verify(out)


@pytest.mark.parametrize("fanout", [False, True])
def test_three_macros_and_independent_boundary_wires(bank, tmp_path, fanout):
    out = tmp_path / "three"
    second = "src.req" if fanout else "dst.lamp"
    assert (
        cli.main(
            [
                "link",
                str(bank / "request"),
                str(bank / "polarity"),
                str(bank / "mute"),
                "--connect",
                "req:req",
                "--connect",
                second + ":m2.req",
                "--link-span",
                "8",
                "--out",
                str(out),
            ]
        )
        == 0
    )
    board, _, report = link.verify(out)
    assert report["incremental"]["links"] == 2 and report["incremental"]["reused_masters"] == 3
    assert all(not p["inverting"] and p["delay_rt"] > 0 for p in report["predicted"]["links"])
    for row in board.cases:
        pins = dict(zip(board.inputs, map(int, row["drive"]), strict=True))
        outputs = dict(zip(board.outputs, map(int, row["observed"]), strict=True))
        req = pins["src_a"] | pins["src_b"]
        lamp = req ^ pins["dst_invert"]
        assert outputs["m2_lamp"] == (req if fanout else lamp) & (1 - pins["m2_disable_lamp"])
        if fanout:
            assert outputs["dst_lamp"] == lamp


def test_twelve_parallel_wires_drive_all_lanes(tmp_path):
    src = tmp_path / "bus"
    weave.build(
        EXAMPLES / "bus12.sv",
        out=src,
        display=False,
        physical=dict(mapper="factor", effort="fast", topology="matrix"),
    )
    out = tmp_path / "network"
    link.compile_link(src, src, out, send="result", receive="payload", span=8)
    board, _, report = link.verify(out)
    assert len(board.inputs) == 14 and len(board.outputs) == 12
    assert report["formal"]["checked_bits"] == 12
    assert len(report["predicted"]["links"]) == 12
    assert not report["predicted"]["exhaustive_transitions"]
    for case in board.cases:
        values = dict(zip(board.inputs, map(int, case["drive"]), strict=True))
        outputs = dict(zip(board.outputs, map(int, case["observed"]), strict=True))
        for i in range(12):
            assert (
                outputs[f"dst_result_{i}"]
                == values[f"src_payload_{i}"] ^ values["src_invert"] ^ values["dst_invert"]
            )


def test_network_rejects_cycles_aliases_and_width_mismatch(bank):
    masters = {k: read_master(bank / k) for k in ("request", "led_bank")}
    with pytest.raises(ValueError, match="width"):
        network.expand(masters, ["req:data"])
    with pytest.raises(ValueError, match="duplicate"):
        network.expand(masters, ["req:blank", "req:blank"])
    with pytest.raises(ValueError, match="feedback"):
        network.expand(masters, ["req:blank", "led_bank.lights[0]:request.a"])


def test_frozen_cpu_and_extension_have_identical_real_blocks(bank, tmp_path, monkeypatch):
    cpu = bank / "nibble_cpu"
    pkg = tmp_path / "cpu.zip"
    pack(cpu, pkg)
    with zipfile.ZipFile(pkg) as archive:
        view = json.loads(archive.read("abstract.json"))
        assert view["placement"]["fixed"] and view["clock"] == "clk" and view["registers"] == 10
        assert b"timing_type : rising_edge" in archive.read("macro.lib")
    cpu_rows = lab.read(cpu, "layout.json")["blocks"]
    old_full, old_patch = None, None
    calls = []
    prove = formal.prove

    def track(path, top, *args, **kwargs):
        calls.append(top)
        return prove(path, top, *args, **kwargs)

    monkeypatch.setattr(formal, "prove", track)
    for j, name in enumerate(("led_bank", "led_invert")):
        masters = {"core": pkg, "panel": bank / name}
        routes = ["core.port:panel.data"]
        full = tmp_path / f"full{j}"
        patch = tmp_path / f"patch{j}"
        link.compile_network(masters, routes, full, span=8, reuse=old_full, top="full")
        board, _, r = link.verify(full)
        assert r["registers"] == 10 and r["clock"] == "core_clk"
        assert r["incremental"]["links"] == 4
        assert r["incremental"]["fixed"] == (["core"] if j else [])
        assert any("1" in c["state"] for c in board.cases)
        assert delivery.audit(full)["state"] == "parked-layout"
        layout = lab.read(full, "layout.json")
        assert [b[:4] for b in layout["blocks"] if b[4].startswith("core.")] == [
            b[:4] for b in cpu_rows
        ]
        link_overlay.compile_overlay(masters, routes, patch, span=8, reuse=old_patch, top="patch")
        result = link_overlay.verify(patch)
        assert lab.read(patch, "closure.json")["status"] == "BOUNDARY_PROVED"
        assert result["fixed"]["blocks"] == len(cpu_rows)
        assert result["game"]["status"] == "NOT_RUN"
        actual = lab.read(patch, "layout.json")["blocks"]
        assert actual == [b for b in layout["blocks"] if not b[4].startswith("core.")]
        if j:
            delta = lab.read(patch, "proofs/delta.json")
            assert 0 < len(delta["install"]) < len(actual) and delta["remove"]
            assert len(delta["install"]) + delta["retained"] == len(actual)
        old_full, old_patch = full, patch
    assert calls == ["full", "patch", "full", "patch"]
    path = patch / "proofs/delta.json"
    path.write_text("{}")
    with pytest.raises(ValueError, match="delta"):
        link_overlay.verify(patch)


def test_input_and_output_boundary_uses_only_real_terminals(bank, tmp_path):
    masters = {"core": bank / "nibble_cpu", "panel": bank / "led_bank", "control": bank / "request"}
    wires = ["core.port:panel.data", "control.req:core.reset"]
    out = tmp_path / "extension"
    full = tmp_path / "assembled"
    link_overlay.compile_overlay(masters, wires, out, span=8)
    link.compile_network(masters, wires, full, span=8)
    link_overlay.verify(out)
    extension = lab.read(out, "layout.json")
    entire = lab.read(full, "layout.json")
    assert {tuple(row) for row in extension["blocks"]} == {
        tuple(row) for row in entire["blocks"] if not row[4].startswith("core.")
    }
    lever = lab.read(bank / "nibble_cpu", "layout.json")["inputs"]["reset"]
    assert extension["replaced"][0][:3] == lever
    assert lab.read(out, "proofs/delta.json")["remove"] == [extension["replaced"][0][:4]]
    assert not any(row[4].endswith(".fixture") for row in extension["blocks"])
    other = tmp_path / "read"
    link_overlay.compile_overlay(
        {k: v for k, v in masters.items() if k != "control"}, wires[:1], other, span=8, reuse=out
    )
    assert extension["replaced"][0][:4] in lab.read(other, "proofs/delta.json")["install"]
