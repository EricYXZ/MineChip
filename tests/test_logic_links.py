"""Replayable combinational macro packages, controlled links and linked-board evidence."""

from collections import Counter
from itertools import pairwise
import csv
import json
from pathlib import Path
import shutil
import zipfile
from xml.etree import ElementTree

import pytest

from minechip import cli, link
from minechip.circuit_sim import Circuit
from minechip.compare import compare
from rededa import delivery, inspector, lvs, weave
from rededa.export.logic_link import pack, package
from rededa.pnr import logic_link as pnr
from rededa.verify import device_lab as lab
from rededa.verify.logic_link import model, walk

EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "links"


@pytest.fixture(scope="module")
def masters(tmp_path_factory):
    root = tmp_path_factory.mktemp("linked")
    for name in ("request", "polarity", "mute"):
        weave.build(
            EXAMPLES / (name + ".sv"),
            out=root / name,
            display=False,
            physical={"effort": "fast", "mapper": "compound"},
        )
    return root


@pytest.fixture(scope="module")
def pair(masters):
    for mode in ("pads", "rail"):
        link.compile_link(
            masters / "request",
            masters / "polarity",
            masters / mode,
            send="req",
            receive="req",
            io=mode,
        )
    return masters


@pytest.mark.parametrize("width", [1, 2, 3, 4, 5, 6, 7])
def test_all_single_input_transitions_once(width):
    words = [int(s, 2) for s in walk(width)]
    assert words[0] == words[-1] == 0
    assert Counter(pairwise(words)) == Counter(
        (word, word ^ (1 << bit)) for word in range(1 << width) for bit in range(width)
    )


def test_packaged_logic_macro_replays_without_original(masters, tmp_path):
    root = tmp_path / "package"
    assert cli.main(["link", "pack", str(masters / "request"), "--out", str(root)]) == 0
    assert cli.main(["link", "verify", str(root)]) == 0
    view = lab.read(root, "abstract.json")
    layout = lab.read(root, "layout.json")
    assert view["obstructions"] == [layout["die"]]
    assert sum(view["materials"].values()) == len(layout["blocks"])
    assert len(view["timing"]["arcs"]) == 2
    assert "LAYER MCY1" in (root / "macro.lef").read_text()
    assert 'related_pin : "b"' in (root / "macro.lib").read_text()
    assert "output wire req" in (root / "macro.blackbox.v").read_text()
    assert ElementTree.parse(root / "outline.svg").getroot().tag.endswith("svg")
    assert "place.mcfunction" not in package(root, replay=True)["files"]
    assert not (root / "place.mcfunction").exists()
    (root / "macro.lib").write_text("edited")
    with pytest.raises(ValueError, match="package view"):
        package(root, replay=True)
    with pytest.raises(ValueError, match="package view"):
        link.compile_link(root, masters / "mute", tmp_path / "bad", send="req", receive="req")


def test_zip_is_reproducible_and_only_loads_known_payloads(masters, tmp_path):
    first, second = (tmp_path / (name + ".zip") for name in ("first", "second"))
    pack(masters / "request", first)
    pack(masters / "request", second)
    assert first.read_bytes() == second.read_bytes()
    assert cli.main(["link", "verify", str(first)]) == 0
    out = tmp_path / "linked"
    link.compile_link(first, masters / "mute", out, send="req", receive="req", io="rail")
    first.unlink()
    link.verify(out)
    with zipfile.ZipFile(second, "a") as z:
        z.writestr("../unexpected.txt", b"should not be read")
    with pytest.raises(ValueError, match="package member"):
        link.compile_link(
            second, masters / "mute", tmp_path / "bad", send="req", receive="req", io="rail"
        )
    assert not (tmp_path / "unexpected.txt").exists()


def test_directed_link_equivalence_probes_and_speed(pair, tmp_path):
    metrics = compare(pair / "pads", pair / "rail", matched=True)
    assert metrics["delta"]["delay_rt"] == -27
    assert metrics["delta"]["blocks"] == 21
    for mode in ("pads", "rail"):
        out = pair / mode
        board, _, report = link.verify(out)
        assert report["formal"]["status"] == "PROVED"
        assert report["predicted"]["directed_transitions"] == 24
        assert report["predicted"]["link_edges"] == 8
        assert not report["predicted"]["warning_counts"]
        assert len(board.cases) == 25
        assert report["incremental"]["reused_blocks"] == 48
        expected = "LAYOUT_PROVED"
        assert lab.read(out, "closure.json")["status"] == expected
        with pytest.raises(ValueError, match="not been qualified"):
            link.verify(out, published=True)
        for row in board.cases:
            a, b, invert = map(int, row["drive"])
            assert row["observed"] == str((a | b) ^ invert)
            assert row["probes"] == ("ff" if a | b else "00")
        assert Circuit.load(out).ticks(inputs={"src_a": 1})["final_outputs"] == {"dst_lamp": 1}
        layout = lab.read(out, "layout.json")
        assert [row[:4] for row in layout["blocks"] if row[4].startswith("src.")] == [
            row[:4] for row in lab.read(pair / "request", "layout.json")["blocks"]
        ]
        assert delivery.audit(out)["state"] == "parked-layout"
        data, _ = inspector.payload(out)
        assert len(data["regions"]) == 2 and len(data["trace"]["lines"]) == 25
        assert not data["trace"]["real"]
        assert data["layout"]["probe_points"] == [list(p) for p in board.probes]
        assert len(data["report"]["critical_path"]) > 32
        for angle in (90, 180, 270):
            dest = tmp_path / f"{mode}-{angle}"
            record = delivery.export(out, dest=dest, rotate=angle)
            assert record["transform_lvs"]["status"] == "PASS"
            assert delivery.audit(out, dest) == record
    with pytest.raises(ValueError, match="1.20.4"):
        delivery.export(pair / "rail", dest=tmp_path / "old", target_version="1.20.4")


def test_swap_peripheral_without_solving_again(pair, tmp_path, monkeypatch):
    from rededa import formal

    searched = []
    original = formal.prove

    def prove(path, top, *args, **kwargs):
        searched.append(top)
        return original(path, top, *args, **kwargs)

    monkeypatch.setattr(formal, "prove", prove)
    source = pair / "rail" / "masters" / "src"
    packed = tmp_path / "independent"
    pack(source, packed)
    out = tmp_path / "next"
    assert (
        cli.main(
            [
                "link",
                str(packed),
                str(pair / "mute"),
                "--connect",
                "req:req",
                "--io",
                "rail",
                "--out",
                str(out),
            ]
        )
        == 0
    )
    shutil.rmtree(packed)
    board, _, r = link.verify(out)
    assert searched == ["linked"]
    assert (
        r["incremental"]["masters"]["src"]
        == lab.read(pair / "rail", "layout.json")["masters"]["src"]
    )
    for row in board.cases:
        a, b, mute = map(int, row["drive"])
        assert row["observed"] == str(int((a or b) and not mute))


def test_repeat_one_master_and_reject_reconvergent_source(masters, tmp_path):
    from rededa.pnr.logic_link import read_master

    source = read_master(masters / "request")
    sink = read_master(masters / "polarity")
    out = tmp_path / "reuse"
    link.compile_link(
        masters / "request", masters / "request", out, send="req", receive="b", span=7, io="rail"
    )
    link.verify(out)
    assert (out / "input.sv").read_text().count("module request(") == 1
    spec = dict(send="lamp", receive="a", top="example", span=32, io="rail")
    layout = pnr.build(spec, sink, source)
    with pytest.raises(lvs.RuleError, match="LINK.GLITCH"):
        model(layout, sink, source)
    spec["io"] = "pads"
    model(pnr.build(spec, sink, source), sink, source)


def test_link_ranges_and_tampered_rail(masters):
    src, dst = (pnr.read_master(masters / k) for k in ("request", "polarity"))
    for n in (7, 8, 14, 15, 69, 256):
        spec = dict(send="req", receive="req", top="example", span=n, io="rail")
        layout = pnr.build(spec, src, dst)
        _, phy, _, forecast = model(layout, src, dst)
        assert forecast["rail"]["links"]["@link"]["span"] == n
        chain = phy.graph["rail_paths"]["@link"]
        assert all(2 <= len(s["rails"]) <= 9 for s in chain["segments"])
        blocks = lvs.layout_blocks(layout)
        blocks[chain["segments"][0]["observer"]] = "observer[facing=south]"
        with pytest.raises(lvs.RuleError):
            lvs.extract(layout, blocks)
    for invalid in (True, 0, 6, 257, 13.5):
        with pytest.raises(ValueError, match="span"):
            pnr.build({**spec, "span": invalid}, src, dst)


@pytest.mark.parametrize(
    "file",
    [
        "input.sv",
        "place.mcfunction",
        "layout.json",
        "physical.json",
        "masters/src/layout.json",
        "masters/dst/formal/redproof.trace",
    ],
)
def test_changed_voxels_or_master_evidence_fail_even_after_rehash(pair, tmp_path, file):
    out = tmp_path / "bad"
    shutil.copytree(pair / "rail", out)
    path = out / file
    if file.endswith(".json"):
        data = lab.read(out, file)
        if file.endswith("layout.json"):
            data["blocks"][1][0] += 1
        else:
            data["rail_paths"]["@link"]["delay_rt"] += 1
        path.write_text(json.dumps(data))
    else:
        path.write_bytes(path.read_bytes() + b"\n// changed")
    seal = lab.read(out, "closure.json")
    seal["files"][file] = lab.digest(path)
    (out / "closure.json").write_text(json.dumps(seal))
    with pytest.raises(ValueError):
        link.verify(out)


def test_matrix_bus_contacts_keep_ascending_and_offset_ranges(masters, tmp_path):
    rtl = tmp_path / "ascending.sv"
    rtl.write_text(
        "module ascending(input [2:3] ab, input mode, output [5:4] out);"
        "assign out = ab ^ {mode,~mode}; endmodule"
    )
    base = tmp_path / "matrix"
    weave.build(
        rtl,
        out=base,
        display=False,
        physical={"effort": "fast", "mapper": "factor", "topology": "matrix"},
    )
    packed = tmp_path / "packed"
    pack(base, packed)
    blackbox = (packed / "macro.blackbox.v").read_text()
    assert "input wire [2:3] ab" in blackbox and "output wire [5:4] out" in blackbox
    out = tmp_path / "connected"
    assert (
        cli.main(
            [
                "link",
                str(masters / "request"),
                str(packed),
                "--connect",
                "req:ab[3]",
                "--link-span",
                "14",
                "--io",
                "rail",
                "--out",
                str(out),
            ]
        )
        == 0
    )
    board, _, report = link.verify(out)
    assert report["formal"]["checked_bits"] == 2 and len(board.cases) == 65
    for row in board.cases:
        words = dict(zip(board.inputs, map(int, row["drive"]), strict=True))
        values = dict(zip(board.outputs, map(int, row["observed"]), strict=True))
        mode = words["dst_mode"]
        assert values["dst_out_4"] == ((words["src_a"] | words["src_b"]) ^ (1 - mode))
        assert values["dst_out_5"] == (words["dst_ab_2"] ^ mode)
    tx = tmp_path / "reverse"
    link.compile_link(base, masters / "mute", tx, send="out[4]", receive="req", span=8)
    assert link.verify(tx)[2]["formal"]["checked_bits"] == 2


@pytest.mark.parametrize("mode", ["pads", "rail"])
def test_pulse_metadata_is_not_inferred_from_settled_vectors(pair, mode):
    """An intentionally synthetic, one-transition fixture covers the event audit."""
    board, _, _ = link.verify(pair / mode)
    n = len(board.watches) - 3
    rows = [
        dict(drive="000", probes="00"),
        dict(drive="100", probes="ff"),
        dict(drive="000", probes="00"),
    ]
    timing = [dict(start_tick=str(i * 200), sample_tick=str(i * 200 + 190)) for i in range(3)]
    events = []

    def event(i, t, kind, detail):
        events.append(dict(vector=str(i), tick=str(t + 200 * i), kind=kind, detail=detail))

    def watch(i, j, t, high, lit=None):
        q = board.watches[j]
        raw = board.blocks[q].replace("powered=false", "powered=" + str(high).lower())
        if lit is not None:
            raw = raw.replace("lit=false", "lit=" + str(lit).lower())
        block, states = raw.split("[", 1)
        event(i, t, f"W{j}", ", ".join(map(str, q)) + " Block{minecraft:" + block + "}[" + states)

    for i, row in enumerate(rows):
        event(i, 0, "DRIVE", row["drive"])
        if i:
            high = i == 1
            watch(i, 0, 6, high)
            if mode == "rail":
                for j in range(n):
                    watch(i, 2 + j, 8 + j * 2, True)
                    watch(i, 2 + j, 10 + j * 2, False)
                watch(i, 2 + n, 6 + n * 2, True, high)
                watch(i, 2 + n, 8 + n * 2, False, high)
            watch(i, 1, 6 + board.link_delay_gt, high)
        event(i, 190, "SAMPLE", "PASS fixture")
    event(2, 191, "COMPLETE", "")
    board._check_events(events, rows, timing, "fixture")
    wrong = next(row for row in events if row["kind"] == ("W2" if mode == "rail" else "W1"))
    wrong["tick"] = str(int(wrong["tick"]) + 1)
    with pytest.raises(ValueError, match="pulse|delay"):
        board._check_events(events, rows, timing, "fixture")


def test_viewer_rejects_changed_probe_and_archive_paths(pair, tmp_path):
    """Use synthetic readouts only in a temporary inspector fixture."""
    root = tmp_path / "ui"
    shutil.copytree(pair / "pads", root)
    report = lab.read(root, "report.json")
    report["game"] = dict(status="PASS", runs=["load0", "load1"], vectors_per_run=25)
    (root / "report.json").write_text(json.dumps(report))

    def trace(wrong):
        with (root / "load1.csv").open("w", encoding="utf8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("tick", "inputs", "expected", "observed", "cell_power_hex", "status"))
            for i, row in enumerate(lab.read(root, "vectors.json")):
                probe = "0f" if i == 1 and wrong else row["probes"]
                writer.writerow(
                    (10 + i, row["drive"], row["observed"], row["observed"], probe, "PASS")
                )

    trace(False)
    assert inspector.payload(root)[0]["trace"]["real"]
    trace(True)
    assert not inspector.payload(root)[0]["trace"]["real"]
    trace(False)
    report["game"]["runs"] = ["../outside"]
    (root / "report.json").write_text(json.dumps(report))
    assert not inspector.payload(root)[0]["trace"]["real"]
