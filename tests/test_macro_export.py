"""Publishable memory views, independent of a running game or prior build tree."""

from __future__ import annotations

import csv
import hashlib
import itertools
import json
import math
import random
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET

import pytest

from rededa import macro_export as export


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf8")


def fixture(*, kind="sram", depth=13, width=7):
    aw = (depth - 1).bit_length()
    sx = 2 * (2 + aw + width) + 1
    lo = [-17, -3, 18]
    hi = [lo[0] + sx - 1, 6, 29]
    box = {"low": lo, "high": hi}
    m = {
        **box,
        "name": f"{kind}_{depth}x{width}",
        "format": "rededa/abstract-1",
        "size": [sx, 10, 12],
        "kind": kind,
        "depth": depth,
        "address_bits": aw,
        "width": width,
        "pins": [],
        "die": box,
        "core": box,
        "obstructions": [box],
        "materials": {"lime_concrete": 0, "yellow_concrete": 0, "repeater": 1},
        "timing": {
            "read_rt": 40,
            "setup_rt": 26,
            "hold_rt": 41,
            "period_rt": 95,
            "clock_to_q_rt": 62,
        }
        if kind == "sram"
        else {"read_rt": 12.5},
        "placement": {"halo": 1, "orientations": ["R0", "MY"]},
    }
    blocks = []

    def port(bus, count, mode, use):
        is_out = mode == "output"
        x = 2 * sum(p["direction"] == mode for p in m["pins"])
        material = "yellow_concrete" if is_out else "lime_concrete"
        for i in range(count):
            name = bus if count == 1 else f"{bus}[{i}]"
            site = [
                lo[0] + x + 2 * i,
                hi[1] if is_out else lo[1] + i % 2,
                hi[2] if is_out else lo[2],
            ]
            m["pins"].append(
                {
                    "name": name,
                    "use": use,
                    "direction": mode,
                    "face": "south" if is_out else "north",
                    "socket": site,
                    "position": site,
                }
            )
            blocks.append([*site, material, "net", "pin"])
            m["materials"][material] += 1

    if kind == "sram":
        port("clk", 1, "input", "clock")
        port("we", 1, "input", "control")
    port("addr", aw, "input", "address")
    if kind == "sram":
        port("din", width, "input", "data")
    port("dout" if kind == "sram" else "data", width, "output", "data")
    blocks.append([lo[0] + 1, 0, 23, "minecraft:repeater[delay=2,facing=north]"])
    return m, {"blocks": blocks}


def boxes(text):
    pin = None
    for line in text.splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "PIN":
            pin = parts[1]
        if parts[0] == "OBS":
            pin = None
        if parts[0] == "LAYER":
            plane = int(parts[1].removeprefix("MCY"))
        if parts[0] == "RECT":
            yield pin, plane, tuple(map(int, parts[1:5]))


def expand(rectangles):
    cells = []
    for a, b, c, d in rectangles:
        assert a < c and b < d
        cells.extend(itertools.product(range(a, c), range(b, d)))
    return cells


def groups(text, keyword):
    for header in re.finditer(
        r"\b" + keyword + r'\s*\(\s*"?([^"\)]*)"?\s*\)\s*\{', text
    ):
        depth = 1
        for pos in range(header.end(), len(text)):
            depth += (text[pos] == "{") - (text[pos] == "}")
            if not depth:
                yield header[1], text[header.end() : pos]
                break
        assert not depth


def test_overlap_union_and_pin_windows_have_no_duplicate_rectangles():
    rng = random.Random(1089)
    for _ in range(120):

        def rectangle():
            x, z = rng.randrange(7), rng.randrange(6)
            return (x, z, x + rng.randint(1, 6), z + rng.randint(1, 4))

        raw = [rectangle() for i in range(rng.randrange(10))]
        holes = [rectangle() for i in range(rng.randrange(8))]
        got = expand(export._stripes(raw, holes))
        assert len(got) == len(set(got))
        assert set(got) == set(expand(raw)) - set(expand(holes))


@pytest.mark.parametrize(
    "kind,width,depth", [("rom", 1, 2), ("sram", 1, 2), ("rom", 7, 13), ("sram", 7, 13)]
)
def test_inclusive_world_projection_is_bijective_and_directional(
    tmp_path, kind, width, depth
):
    m, layout = fixture(kind=kind, width=width, depth=depth)
    write(tmp_path / "abstract.json", m)
    write(tmp_path / "layout.json", layout)
    r = export.render(tmp_path)
    assert r == export.render(tmp_path)
    assert r["layout_checked"] is True
    assert r["blocks"] == len(layout["blocks"]) and r["pins"] == len(m["pins"])
    for path, digest in r["sha256"].items():
        assert hashlib.sha256((tmp_path / path).read_bytes()).hexdigest() == digest
    lef = (tmp_path / (m["name"] + ".lef")).read_text()
    assert "SYMMETRY Y ;" in lef and "placement halo = 1" in lef
    assert f"SIZE {m['size'][0]} BY {m['size'][2]} ;" in lef
    seen = {}
    windows = {}
    for pin, level, rect in boxes(lef):
        for x, v in expand([rect]):
            p = (x + m["low"][0], level + m["low"][1], m["high"][2] - v)
            assert p not in seen
            seen[p] = pin
            if pin:
                assert pin not in windows
                windows[pin] = p
    assert windows == {p["name"]: tuple(p["position"]) for p in m["pins"]}
    assert len(seen) == math.prod(m["size"])
    assert lef.count("USE CLOCK ;") == int(kind == "sram")
    with (tmp_path / "bom.csv").open(newline="") as f:
        items = list(csv.DictReader(f))
    assert {i["material"]: int(i["count"]) for i in items} == m["materials"]
    svg = ET.parse(tmp_path / (m["name"] + ".svg")).getroot()
    assert "PLACED VOXELS" in "".join(svg.itertext())
    parts = [n for n in svg.iter() if n.attrib.get("id", "").startswith("contact_")]
    assert len(parts) == len(m["pins"])
    assert [n[0].text.split(" | ")[0] for n in parts] == [p["name"] for p in m["pins"]]
    v = (tmp_path / (m["name"] + ".blackbox.v")).read_text()
    assert "(* blackbox *)" in v and "assign" not in v and "always" not in v
    assert ("[0:0]" not in v) and ("clk" in v) == (kind == "sram")


def test_scalar_rom_view_needs_no_clock_or_external_layout(tmp_path):
    m, _ = fixture(kind="rom", width=1, depth=2)
    write(tmp_path / "abstract.json", m)
    result = export.render(tmp_path)
    assert not result["layout_checked"]
    lib = (tmp_path / "rom_2x1.lib").read_text()
    assert set(dict(groups(lib, "pin"))) == {"addr", "data"}
    assert 'related_pin : "addr";' in lib and 'values ("1250000000.0")' in lib
    assert "setup_rising" not in lib and "minimum_period" not in lib
    assert "ABSTRACT ONLY" in (tmp_path / "rom_2x1.svg").read_text(encoding="utf8")


def test_sram_has_conditional_write_and_unconditional_asynchronous_read_arcs(tmp_path):
    m, _ = fixture()
    write(tmp_path / "abstract.json", m)
    export.render(tmp_path)
    lib = (tmp_path / "sram_13x7.lib").read_text()
    pins = dict(groups(lib, "pin"))
    assert len(pins) == 20 and set(pins) == {p["name"] for p in m["pins"]}
    for name, body in pins.items():
        arcs = [content for _, content in groups(body, "timing")]
        if name == "clk":
            assert "clock : true" in body and "minimum_period" in body
            assert len(arcs) == 1 and 'values ("9500000000.0")' in body
        elif name.startswith("dout"):
            assert len(arcs) == 5
            assert all(
                "when :" not in arc
                and f'related_pin : "addr[{i}]"' in arc
                and 'values ("4000000000.0")' in arc
                and "non_unate" in arc
                for i, arc in enumerate(arcs[:4])
            )
            assert 'related_pin : "clk"' in arcs[-1] and 'when : "we"' in arcs[-1]
            assert 'values ("6200000000.0")' in arcs[-1] and "rising_edge" in arcs[-1]
        else:
            assert len(arcs) == 2
            assert all(('when : "we"' in a) == (name != "we") for a in arcs)
            assert "setup_rising" in arcs[0] and 'values ("2600000000.0")' in arcs[0]
            assert "hold_rising" in arcs[1] and 'values ("4100000000.0")' in arcs[1]


@pytest.mark.parametrize(
    "fault",
    [
        "format",
        "path",
        "width",
        "address",
        "inverted",
        "geometry",
        "duplicate",
        "face",
        "missing",
        "typo",
        "negative",
        "infinite",
        "period",
        "material",
        "overlap",
        "socket",
        "bounds",
        "obstacle",
    ],
)
def test_invalid_abstract_fails_before_writing_views(tmp_path, fault):
    m, layout = fixture()
    if fault == "format":
        m["format"] = "floorplan/1"
    if fault == "path":
        m["name"] = "../stolen"
    if fault == "width":
        m["width"] = 10**9
    if fault == "address":
        m["address_bits"] = 3
    if fault == "inverted":
        m["high"][2] = 0
    if fault == "geometry":
        m["size"][1] += 1
    if fault == "duplicate":
        m["pins"].append(m["pins"][0])
    if fault == "face":
        m["pins"][0]["face"] = "south"
    if fault == "missing":
        m["pins"].pop()
    if fault == "typo":
        m["pins"][2]["use"] = "clock"
    if fault == "negative":
        m["timing"]["hold_rt"] = -3
    if fault == "infinite":
        m["timing"]["read_rt"] = float("inf")
    if fault == "period":
        m["timing"]["period_rt"] = 0
    if fault == "material":
        m["materials"]["repeater"] = 2
    if fault == "overlap":
        layout["blocks"].append(layout["blocks"][1])
    if fault == "socket":
        layout["blocks"][0][2] += 1
    if fault == "bounds":
        layout["blocks"][0][0] -= 5
    if fault == "obstacle":
        m["obstructions"] = [{"low": [-700, 0, 0], "high": [800, 1, 1]}]
    write(tmp_path / "abstract.json", m)
    write(tmp_path / "layout.json", layout)
    with pytest.raises(ValueError):
        export.render(tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {"abstract.json", "layout.json"}


@pytest.mark.parametrize("kind", ["rom", "sram"])
def test_actual_non_power_of_two_macro_directly_from_geometry(tmp_path, kind):
    from rededa import macrogen

    spec = macrogen.Spec(kind, 13, 7, words=tuple(range(13)) if kind == "rom" else ())
    master = macrogen.make(spec)
    m = macrogen.abstract(master)
    write(tmp_path / "abstract.json", m)
    write(tmp_path / "layout.json", master.layout(spec.name))
    info = export.render(tmp_path)
    assert info["pins"] == (20 if kind == "sram" else 11)
    assert info["blocks"] == len(master.blocks)
    assert len(info["files"]) == 5 and info["layout_checked"]
    assert info["layers"] == master.size[1]


def wrapper(tmp_path):
    m, _ = fixture()
    write(tmp_path / "abstract.json", m)
    export.render(tmp_path)
    (tmp_path / "top.v").write_text(
        """module top(input clk,we,input [3:0] addr,input [6:0] din,output [6:0] dout);
sram_13x7 u(.clk(clk),.we(we),.addr(addr),.din(din),.dout(dout));
endmodule\n""",
        encoding="ascii",
    )


def invoke(tmp_path, tool, args):
    cp = subprocess.run(
        [shutil.which(tool), *args],
        cwd=tmp_path,
        capture_output=True,
        check=False,
        timeout=90,
    )
    text = (cp.stdout + cp.stderr).decode("utf8", "replace").replace("\x00", "")
    assert cp.returncode == 0, text[-3000:]
    return text


@pytest.mark.skipif(not shutil.which("yosys"), reason="optional Yosys link check")
@pytest.mark.parametrize(
    "source",
    ["read_liberty -lib sram_13x7.lib", "read_verilog -lib sram_13x7.blackbox.v"],
)
def test_yosys_links_both_adapter_views(tmp_path, source):
    wrapper(tmp_path)
    text = invoke(
        tmp_path,
        "yosys",
        [
            "-p",
            source + "; read_verilog top.v; hierarchy -check -top top; check -assert",
        ],
    )
    assert "Warning: Resizing cell port" not in text


@pytest.mark.skipif(
    not shutil.which("openroad"), reason="optional OpenROAD and OpenSTA check"
)
def test_openroad_recognizes_geometry_and_quantized_timing(tmp_path):
    wrapper(tmp_path)
    script = """read_lef sram_13x7.lef
read_liberty sram_13x7.lib
read_verilog top.v
link_design top
puts "CONTACTS [llength [get_pins u/*]]"
create_clock -name root -period 20000000000 [get_ports clk]
set_input_delay -clock root 0 [get_ports {we addr* din*}]
set_output_delay -clock root 0 [get_ports dout*]
report_checks -from [get_ports {addr[0]}] -to [get_ports {dout[0]}] -path_delay max -digits 2
report_checks -from [get_ports {din[0]}] -path_delay max -digits 2
report_checks -from [get_ports {din[0]}] -path_delay min -digits 2
set_case_analysis 1 [get_ports we]
report_checks -from [get_pins u/clk] -to [get_ports {dout[0]}] -path_delay max -digits 2
report_check_types -min_period -verbose
exit
"""
    (tmp_path / "check.tcl").write_text(script, encoding="ascii")
    got = invoke(tmp_path, "openroad", ["-no_init", "-exit", "check.tcl"])
    assert "CONTACTS 20" in got and "No paths found" not in got
    for expected, marker in [
        (40, "data arrival time"),
        (62, "data arrival time"),
        (26, "library setup time"),
        (41, "library hold time"),
        (95, "min period"),
    ]:
        lines = [s for s in got.splitlines() if marker in s]
        assert any(
            abs(float(s.split()[0])) == pytest.approx(expected * 1e8, rel=2e-6)
            for s in lines
        ), (marker, expected, lines)
