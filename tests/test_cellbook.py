"""Offline, deterministic cellbook checks. No world or lab files are required."""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from rededa import cellbook as cb
from rededa import formal

ROOT = Path(__file__).resolve().parents[1]
SPECS = {s.name: s for s in cb.specifications()}


@pytest.mark.parametrize("n", range(2, 9))
def test_fanin_controls_only_two_gate_families(n):
    catalog = list(cb.specifications(n))
    assert len(catalog) == len({s.name for s in catalog}) == 17 + 2 * (n - 1)
    for positive in (True, False):
        members = [
            s for s in catalog if s.name.startswith("AND" if positive else "NAND")
        ]
        assert [len(s.inputs) for s in members] == list(range(2, n + 1))
        for spec in members:
            for bits in itertools.product((0, 1), repeat=len(spec.inputs)):
                y, d = spec.function(dict(zip(spec.inputs, bits, strict=True)), {})
                assert y == {"y": int(all(bits) == positive)} and d == {}


def test_spec_truth_covers_full_adder_and_sequential_enable_and_reset():
    for a, b, c in itertools.product((0, 1), repeat=3):
        y, n = SPECS["FA"].function({"a": a, "b": b, "cin": c}, {})
        assert 2 * y["cout"] + y["sum"] == a + b + c and n == {}
        assert SPECS["MUX2"].function({"d0": a, "d1": b, "sel": c}, {})[0]["y"] == (
            b if c else a
        )
        q = {"q": c}
        assert SPECS["DFFE"].function({"d": a, "en": b}, q) == (q, {"q": a if b else c})
        assert SPECS["DFFR"].function({"d": a, "reset": b}, q) == (
            q,
            {"q": a if not b else 0},
        )
        assert SPECS["CLK_DIV2"].function({}, q) == (q, {"q": 1 - c})


@pytest.mark.parametrize(
    "names", [[], ["OR2", "or2"], ["../OR2"], ["AND7"], ["UNKNOWN"]]
)
def test_optional_subset_rejects_aliases_and_unavailable_sizes(names):
    with pytest.raises(ValueError):
        cb._selection({"fanin": 6}, names)


def test_projection_has_one_placement_and_label_per_site():
    points = [
        [0, 70, 0, "lever"],
        [0, 70, 1, "lime_concrete"],
        [1, 70, 1, "repeater[facing=north]"],
        [1, 70, 2, "redstone_lamp"],
    ]
    layout = {
        "blocks": points,
        "pads": [
            {"name": "a", "kind": "input", "contact": points[0][:3]},
            {"name": "y", "kind": "output", "contact": points[-1][:3]},
        ],
    }
    svg = cb._svg(SPECS["BUF"], layout)
    doc = ET.fromstring(svg)
    assert len(doc.findall(".//{*}use")) == 4
    assert {n.text for n in doc.findall(".//{*}text")} == {"a", "y"}
    assert all(n.attrib["href"].startswith("#v") for n in doc.findall(".//{*}use"))


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    if not shutil.which("yosys"):
        pytest.skip("cell generation requires Yosys")
    out = tmp_path_factory.mktemp("cellbook")
    names = ["RAIL_BUF", "NAND4", "MUX2", "FA", "DFFE", "CLK_DIV2"]
    # This fixture also corrupts an archived SMT proof to exercise the legacy reader.
    book = cb.build(out, cells=names, proof_engine="yosys-z3")
    return out, book


def test_every_placed_fixture_has_real_contacts_matching_pin_map(library):
    out, book = library
    assert book["format"] == cb.FORMAT
    assert book["totals"]["cells"] == book["totals"]["proved"] == 6
    assert book["totals"]["dust"] == 0
    all_tables = {}
    for k in ["cells", "pins", "bom", "arcs", "truth"]:
        with (out / (k + ".csv")).open(encoding="utf8", newline="") as f:
            all_tables[k] = list(csv.DictReader(f))
    assert len(all_tables["pins"]) == book["totals"]["contacts"]
    assert len(all_tables["arcs"]) == book["totals"]["arcs"]
    assert len(all_tables["truth"]) == book["totals"]["truth_rows"]
    for record in book["cells"]:
        name = record["name"]
        g = record["geometry"]
        folder = out / name
        layout = cb._read(folder / "layout.json")
        voxel = {tuple(b[:3]): b[3].split("[")[0] for b in layout["blocks"]}
        assert len(voxel) == g["blocks"] == sum(record["bom"].values())
        assert (
            g["size"][0] * g["size"][2] == g["area"]
            and g["area"] * g["size"][1] == g["volume"]
        )
        assert g["occupied_xz"] == len({(x, z) for x, y, z in voxel})
        assert len(record["truth"]) == 1 << (
            len(record["inputs"]) + len(record["state"])
        )
        assert not record["hard_macro"] and record["game"] == "NOT_RUN"
        for pin in record["pads"]:
            contact = voxel[tuple(pin["contact"])]
            assert contact == ("redstone_lamp" if pin["kind"] == "output" else "lever")
            assert pin["material"] == voxel[tuple(pin["socket"])]
            assert pin["connection"] != "NC"
        assert all(
            (folder / file).is_file()
            for file in [
                "projection.svg",
                "index.html",
                "macro.html",
                "cell.json",
                "formal/proof.smt2",
                "formal/gold.json",
                "formal/equivalence.json",
            ]
        )
        assert (folder / "input.sv").read_text() == SPECS[name].rtl
        assert cb._read(folder / "formal/equivalence.json")["status"] == "PROVED"
        assert cb._read(folder / "signoff.json")["drc"] == "PASS"
        assert cb._read(folder / "cell.json") == record
        assert (
            sum(int(r["count"]) for r in all_tables["bom"] if r["cell"] == name)
            == g["blocks"]
        )
        assert len(ET.parse(folder / "projection.svg").findall(".//{*}use")) == len(
            voxel
        )
        assert sorted(record["pads"], key=lambda p: p["name"]) == sorted(
            cb._read(folder / "pin-map.json")["pins"], key=lambda p: p["name"]
        )
    by_name = {r["name"]: r for r in book["cells"]}
    assert by_name["RAIL_BUF"]["bom"]["powered_rail"] == 9
    assert by_name["NAND4"]["mapping"]["gate_counts"] == {"NAND": 1}
    assert len(by_name["FA"]["mapping"]["logic_cells"]) > 1


def test_clock_source_is_not_an_extra_functional_input(library):
    _, book = library
    c = next(r for r in book["cells"] if r["name"] == "CLK_DIV2")
    assert {p["kind"] for p in c["pads"]} == {"run", "clock", "output"}
    assert c["inputs"] == [] and c["clock"] == "clk"
    assert c["truth"] == [
        {
            "inputs": {},
            "state": {"q": value},
            "outputs": {"q": value},
            "next": {"q": 1 - value},
        }
        for value in (0, 1)
    ]
    tree = c["timing"]["clock_tree"]
    assert tree["source"]["period_gt"] == 4 * tree["source"]["half_rt"]
    assert tree["skew_rt"] == 0 and tree["sinks"] == 2
    assert c["signoff"]["formal"]["scope"] == "single_clock_induction"


def test_arc_delays_come_from_device_chain_and_referenced_launch(library):
    _, book = library
    for record in book["cells"]:
        timing = record["timing"]
        assert timing["sample_gt"] >= timing["settle_gt"] == timing["delay_rt"] * 2 + 4
        for arc in timing["arcs"]:
            assert (
                arc["arrival_rt"]
                == arc["launch_rt"] + arc["path_rt"]
                <= timing["delay_rt"]
            )
            assert arc["path_rt"] == sum(node[4] for node in arc["path"])
            if arc["from_role"] == "state":
                assert arc["launch_rt"] > 0 and arc["path"][0][4] == 0
            else:
                assert arc["launch_rt"] == 0
            if record["name"] == "FA" and arc["target"] == "cout":
                assert arc["sense"] == "positive" and arc["sensitive_pairs"] == 2
            if record["name"] == "FA" and arc["target"] == "sum":
                assert arc["sense"] == "mixed" and arc["sensitive_pairs"] == 4
            if record["name"] == "DFFE" and arc["source"] == "en":
                assert arc["to_role"] == "d" and arc["sense"] == "mixed"
            if record["name"] == "MUX2" and arc["source"] == "sel":
                assert arc["sense"] == "mixed" and arc["sensitive_pairs"] == 2


def test_verify_and_repeated_generation_are_read_only(library, monkeypatch, capsys):
    out, book = library

    def snapshot():
        return {
            f: (f.stat().st_mtime_ns, hashlib.sha256(f.read_bytes()).hexdigest())
            for f in out.rglob("*")
            if f.is_file()
        }

    def unexpected(*args, **kw):
        raise AssertionError("unexpected recompile")

    monkeypatch.setattr(formal, "prove", unexpected)
    before = snapshot()
    assert cb.verify(out) == book
    assert cb.build(out, cells=[r["name"] for r in book["cells"]]) == book
    assert cb.main(["--check", "--json", "--out", str(out)]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "LAYOUT_PROVED"
    with pytest.raises(ValueError, match="different selection"):
        cb.build(out, cells=["FA"])
    assert snapshot() == before


@pytest.fixture()
def one(library, tmp_path):
    out, book = library
    shutil.copytree(out / "FA", tmp_path / "FA")
    data = cb._book(
        book["process"], [next(r for r in book["cells"] if r["name"] == "FA")]
    )
    for file, body in cb._catalog_files(data).items():
        cb._put(tmp_path / file, body)
    cb._put(tmp_path / "manifest.json", cb._json(cb._digest_index(tmp_path, data)))
    return tmp_path


@pytest.mark.parametrize(
    "file",
    [
        "arcs.csv",
        "pins.csv",
        "truth.csv",
        "bom.csv",
        "cells.csv",
        "FA/projection.svg",
        "FA/formal/proof.smt2",
        "FA/rtl/wv_fa.sv",
        "FA/physical.json",
        "FA/layout.json",
    ],
)
def test_bound_evidence_cannot_be_changed(one, file):
    with (one / file).open("ab") as fp:
        fp.write(b"\n")
    with pytest.raises(ValueError, match="changed evidence"):
        cb.verify(one)


@pytest.mark.parametrize(
    "field", ["pin", "pin_route", "bom", "next", "delay", "timing_view", "status"]
)
def test_rehashing_a_false_cellbook_cannot_bypass_extraction(one, field):
    data = cb._read(one / "book.json")
    c = data["cells"][0]
    if field == "pin":
        c["pads"][0]["contact"][0] += 1
    if field == "pin_route":
        c["timing"]["arcs"][0]["path"][0][1] += 1
    if field == "bom":
        c["bom"]["redstone_wire"] = 1
    if field == "next":
        c["truth"][0]["outputs"]["sum"] ^= 1
    if field == "delay":
        c["timing"]["delay_rt"] += 1
    if field == "status":
        c["game"] = "PASS"
    cb._put(one / "FA/cell.json", cb._json(c))
    for file, body in cb._catalog_files(data).items():
        cb._put(one / file, body)
    if field == "timing_view":
        cb._put(one / "arcs.csv", "forged\n")
    cb._put(one / "manifest.json", cb._json(cb._digest_index(one, data)))
    with pytest.raises(ValueError, match="incorrect"):
        cb.verify(one)


def test_incomplete_library_does_not_claim_signoff(tmp_path, monkeypatch):
    def stop(*a, **k):
        raise ValueError("equivalence UNKNOWN")

    monkeypatch.setattr(cb.weave, "compile_chip", stop)
    with pytest.raises(ValueError, match="UNKNOWN"):
        cb.build(tmp_path, cells=["FA"])
    assert (
        not (tmp_path / "book.json").exists()
        and not (tmp_path / "manifest.json").exists()
    )


def test_catalogue_accepts_neither_untrusted_embedded_fonts_nor_changed_pages():
    from rededa.skin import matches_saved_view, resources

    font = resources()["__FONT__"].encode()
    page = b"data:font/woff2;base64," + font + b") format('woff2');"
    assert matches_saved_view(page, page)
    assert not matches_saved_view(page.replace(font, b"YQ=="), page)
    assert not matches_saved_view(page.replace(font, b"bad!"), page)
    assert not matches_saved_view(b"<script>" + page, page)
    assert not matches_saved_view(page + b"<script>", page)


def test_optional_complete_reference_library():
    folder = ROOT / "build/pdk/cells"
    if not (folder / "manifest.json").is_file():
        pytest.skip("optional prebuilt cellbook absent")
    data = cb.verify(folder)
    assert data["totals"] == {
        "cells": 27,
        "contacts": 106,
        "arcs": 98,
        "truth_rows": 332,
        "proved": 27,
        "dust": 0,
    }
    byname = {r["name"]: r for r in data["cells"]}
    assert byname["DFF"]["events"][0]["kind"] == "column"
    assert byname["DFF_WALL"]["events"][0]["kind"] == "wall"
