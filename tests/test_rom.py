"""Truth-table, readback and counterexample checks for the hard ROM array."""

from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest

from rededa import formal, lvs, rom, showcase

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "memory" / "rom"
requires_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="independent reference requires Yosys"
)


def check_array(image, width, **options):
    layout = rom.make(image, width, **options)
    result = lvs.extract(layout)
    n = max(1, (len(image) - 1).bit_length())
    assert len(layout["inputs"]) == n
    assert len(layout["outputs"]) == width
    assert layout["size"][1] == 7
    assert result.stats["max_dust"] == 0
    assert not any("redstone_wire" in row[3] for row in layout["blocks"])
    assert "observer" not in result.stats["materials"]
    assert len({tuple(p["contact"]) for p in layout["pads"]}) == width + n
    assert len({tuple(p["socket"]) for p in layout["pads"]}) == width + n
    actual = lvs.layout_blocks(layout)
    for pad in layout["pads"]:
        lamp = pad["kind"] == "output"
        contact = tuple(pad["contact"])
        socket = tuple(pad["socket"])
        assert actual[contact].split("[")[0] == ("redstone_lamp" if lamp else "lever")
        assert pad["facing"] == ("east" if lamp else "west")
        assert contact[0] == (layout["high" if lamp else "low"][0])
        assert socket == (contact[0] + (-1 if lamp else 1), contact[1], contact[2])
        assert lvs.conductor(actual[socket])
        assert (contact[0] + (1 if lamp else -1), contact[1], contact[2]) not in actual
    # Expected values come from the original image, independently of cube data.
    for address in range(1 << n):
        inputs = {key: (address >> j) & 1 for j, key in enumerate(layout["inputs"])}
        found = result.values(inputs)["outputs"]
        word = sum(found[k] << j for j, k in enumerate(layout["outputs"]))
        expected = image[address] if address < len(image) else 0
        assert word == expected, (address, expected, word)
    return layout


@pytest.mark.parametrize(
    "image,width",
    [
        ([0, 1], 1),
        ([1, 1], 1),
        ([1], 1),
        ([0] * 16, 8),
        ([0xFF] * 16, 8),
        ([0x8C] * 9, 8),
        ([1, 3, 6, 9, 12, 15, 0, 7, 5], 4),
        ([0xF0, 0xFF, 0xFF, 0x0F] * 4, 8),
    ],
)
def test_arrays_with_aliases_constants_and_holes(image, width):
    a = check_array(image, width)
    b = check_array(image, width, compress=False)
    assert a["macro"]["encoded_rows"] <= b["macro"]["encoded_rows"]
    assert a["macro"]["programmed_sites"] <= b["macro"]["programmed_sites"]


def test_reduction_does_not_duplicate_or_drop_sites():
    rng = random.Random(136)
    for n in range(1, 9):
        for _ in range(10):
            image = [rng.randrange(16) for _ in range(rng.randrange(1, 1 << n) + 1)]
            cubes = rom._reduce(image, n, True)
            assert len(cubes) <= sum(bool(x) for x in image)
            for addr in range(1 << n):
                matched = 0
                for care, val, mask in cubes:
                    if addr & care == val:
                        assert matched & mask == 0
                        matched |= mask
                assert matched == (image[addr] if addr < len(image) else 0)


def test_replicated_words_use_a_single_constant_row():
    l = check_array([0x81] * 64, 8)
    assert l["macro"]["encoded_rows"] == 1
    assert l["macro"]["programmed_sites"] == 2
    assert l["size"][0] == 7


def test_mem_hex_and_binary_paths(tmp_path):
    image = tmp_path / "packed.mem"
    image.write_text(
        "/* blank first two words */ @02 0x0b FF // entries\n@a 5_5 # last"
    )
    expected = [0, 0, 11, 255, 0, 0, 0, 0, 0, 0, 0x55, 0]
    assert rom.read_mem(image, 8, depth=12) == expected
    image.write_text("@0 0b1110 00_11 @a 1100")
    assert rom.read_mem(image, 4, radix=2, fill=7) == [14, 3] + [7] * 8 + [12]


@pytest.mark.parametrize(
    "bad", ["@1 xz", "1 2 @0 3", "100", "@40 1", "@-2 11", "/* absent end", ""]
)
def test_bad_memory_never_truncates(tmp_path, bad):
    p = tmp_path / "bad.hex"
    p.write_text(bad)
    with pytest.raises(ValueError):
        rom.read_mem(p, 8, depth=16)


@pytest.mark.parametrize(
    "image,width,base",
    [([], 8, 68), ([-1], 8, 68), ([0, 256], 8, 68), ([0], 0, 68), ([0], 8, 314)],
)
def test_reject_bad_dimensions(image, width, base):
    with pytest.raises(ValueError):
        rom.make(image, width, base=base)


@requires_yosys
def test_extra_program_torch_yields_unique_silicon_counterexample(tmp_path):
    src = tmp_path / "rom.sv"
    words = [1, 3, 2, 3]
    layout = rom.make(words, 2, compress=False)
    src.write_text(rom.verilog(words, 2))
    # Existing row and bitline intersect with no torch at address 2, bit 0.
    # The occupied gold bits and tags remain unchanged throughout the fault.
    p = (6, 73, 8)
    blocks = lvs.layout_blocks(layout)
    assert p not in blocks
    blocks[p] = "redstone_torch"
    bad = lvs.extract(layout, blocks)
    result = formal.prove(src, "rom", bad.graph, tmp_path / "proof")
    assert result["status"] == "COUNTEREXAMPLE", result
    c = result["counterexample"]
    assert c["inputs"] == {"addr[0]": 0, "addr[1]": 1}
    assert c["mismatches"][0]["name"] == "data[0]"
    assert any(tuple(t["position"]) == p for t in c["trace"]["nodes"])


def test_public_display_words():
    image = rom.read_mem(EXAMPLES / "display64.hex", 32)
    assert len(image) == 64
    segments = [0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F]
    for i, v in enumerate(image):
        tens, units = divmod(i, 10)
        assert v >> 24 == i ^ (i >> 1)
        assert v >> 16 & 255 == tens * 16 + units
        assert v >> 8 & 255 == (segments[tens] if tens else 0)
        assert v & 255 == segments[units]
    font = rom.read_mem(EXAMPLES / "hex_font16.mem", 8)
    assert len(font) == 16
    assert all(v.bit_count() % 2 == 0 for v in font)


@requires_yosys
@pytest.mark.parametrize(
    "name,width,depth", [("hex_font16.mem", 8, 16), ("display64.hex", 32, 64)]
)
def test_build_full_offline_project(tmp_path, name, width, depth):
    words = rom.read_mem(EXAMPLES / name, width)
    out = tmp_path / Path(name).stem
    report = rom.build(words, width, out, top=out.name, proof_engine="yosys-z3")
    assert report["formal"]["status"] == "PROVED"
    assert report["coverage"] == "exhaustive"
    assert report["vectors"] == depth
    assert report["game"]["status"] == "NOT_RUN"
    assert report["formal"]["checked_bits"] == width
    assert report["max_dust"] == 0
    for f in (
        "index.html",
        "physical.json",
        "recipe.json",
        "lab.json",
        "formal/proof.smt2",
        "test.txt",
        "input.sv",
        "image.hex",
        "report.json",
        "showcase.json",
        "place.mcfunction",
    ):
        assert (out / f).is_file()
    stored = json.loads((out / "layout.json").read_text(encoding="utf8"))
    assert stored == json.loads(json.dumps(stored))
    assert stored["blocks"] == check_array(words, width, top=out.name)["blocks"]
    assert len(stored["pads"]) == width + depth.bit_length() - 1
    assert stored["display"] == showcase.design(stored)["stats"]
    program = (out / "test.txt").read_text().splitlines()
    tests = [line for line in program if line.startswith("test ")]
    assert len(tests) == depth + 1 and tests[-1] == tests[0]
    with pytest.raises(ValueError, match="fresh"):
        rom.build(words, width, out)


def test_programmed_sites_can_be_read_from_above():
    layout = check_array([1, 3, 2, 3], 2, compress=False)
    blocks = lvs.layout_blocks(layout)
    for row in layout["macro"]["cubes"]:
        for bit in range(2):
            x = row["x"]
            selection_z = 4 * bit + 2 * (row["value"] >> bit & 1)
            assert blocks[x, 72, selection_z] == "orange_concrete"
            assert blocks[x, 71, selection_z].startswith("redstone_torch")
            z = 8 + 2 * bit
            set_bit = bool(row["mask"] >> bit & 1)
            assert (blocks.get((x, 74, z)) == "yellow_concrete") == set_bit
            assert ((x, 73, z) in blocks) == set_bit
    labels = "\n".join(showcase.design(layout)["commands"])
    assert "橙 · 译码" in labels and "黄 · 掩模" in labels


def test_bit_plane_truth_tables_cover_every_supported_yosys_primitive():
    from itertools import product

    from rededa import gold, patterns

    for op, pins in gold._PINS.items():
        for args in product(((1, 0), (0, 1), (1, 1)), repeat=len(pins)):
            choices = [[bool(i) for i, x in enumerate(plane) if x] for plane in args]
            expected = {
                formal._gold_gate(patterns.Bool, op, p) for p in product(*choices)
            }
            assert rom._plane(op, args) == (
                int(False in expected),
                int(True in expected),
            )


@requires_yosys
@pytest.mark.parametrize(
    "name,image,width,first,last",
    [
        ("hex_font16", "hex_font16.mem", 8, "digit[0]", "parity"),
        ("display64", "display64.hex", 32, "number[0]", "gray[7]"),
    ],
)
def test_infer_real_rtl_and_preserve_original_ports(
    tmp_path, name, image, width, first, last
):
    rtl = EXAMPLES / (name + ".sv")
    out = tmp_path / name
    expected = rom.read_mem(EXAMPLES / image, width)
    rom.main(["rtl", str(rtl), "--out", str(out)])
    report = json.loads((out / "report.json").read_text(encoding="utf8"))
    layout = json.loads((out / "layout.json").read_text(encoding="utf8"))
    assert (out / "input.sv").read_bytes() == rtl.read_bytes()
    assert rom.read_mem(out / "image.hex", width) == expected
    assert report["formal"]["status"] == "PROVED"
    assert report["formal"]["rtl_sha256"] == layout["macro"]["rtl_sha256"]
    assert report["vectors"] == len(expected)
    assert report["game"]["status"] == "NOT_RUN"
    assert layout["macro"]["address_order"] == list(layout["inputs"])
    assert layout["macro"]["word_order"] == list(layout["outputs"])
    assert layout["pads"][0]["name"] == first
    assert layout["pads"][-1]["name"] == last
    assert (
        len({tuple(p["contact"]) for p in layout["pads"]})
        == len(layout["inputs"]) + width
    )
    extracted = lvs.extract(layout)
    for i, value in enumerate(expected):
        inp = {name: (i >> k) & 1 for k, name in enumerate(layout["inputs"])}
        actual = extracted.values(inp)["outputs"]
        assert sum(actual[n] << b for b, n in enumerate(layout["outputs"])) == value


@requires_yosys
def test_infer_preserves_mixed_ranges_aliases_and_preprocessing(tmp_path):
    headers = tmp_path / "defs"
    headers.mkdir()
    (headers / "params.svh").write_text("\x60define BIAS 2\n")
    rtl = tmp_path / "pins.sv"
    rtl.write_text(
        '\x60include "params.svh"\n'
        "module pins #(parameter W=1) (input [4:4+W-1] idx, output [7:6] hi, "
        "output [0:1] lo, output mirror, output valid); "
        "wire [3:0] r = idx + \x60BIAS + \x60SHIFT; "
        "assign {hi,lo}=r; assign mirror=hi[6]; assign valid=1'b1; endmodule"
    )
    ref = rom.infer(
        rtl, "pins", parameters={"W": 3}, include_dirs=headers, defines={"SHIFT": 1}
    )
    assert ref.inputs == ("idx[6]", "idx[5]", "idx[4]")
    assert ref.outputs == ("hi[6]", "hi[7]", "lo[1]", "lo[0]", "mirror", "valid")
    for i, word in enumerate(ref.words):
        r = i + 3
        assert word == (r >> 2 | (r & 3) << 2 | (r >> 2 & 1) << 4 | 32)


@requires_yosys
@pytest.mark.parametrize(
    "body,reason",
    [
        ("(input a,b,output q); assign q=a|b;", "one input bus"),
        ("(input a,output reg q); always @(posedge a) q<=~q;", "stateless"),
        ("(input [199:0] a,output q); assign q=^a;", "address width"),
        ("(input [7:0] a, output [64:0] q); assign q={65{^a}};", "table exceeds"),
        ("(input a,output y); assign y=a ? 1'bx : 1'b1;", "unresolved RTL X/Z"),
        (
            "(input [1:0] a,output y); reg [31:0] mem[0:4095]; initial mem[0]=1; assign y=mem[a][0];",
            "memory exceeds",
        ),
    ],
)
def test_bounded_inference_rejects_non_tables(tmp_path, body, reason):
    src = tmp_path / "bad.sv"
    src.write_text("module bad" + body + " endmodule")
    with pytest.raises(ValueError, match=reason):
        rom.infer(src, "bad")


def test_inference_has_hard_budgets_even_if_user_raises_soft_limits(tmp_path):
    for opts in ({"max_address_bits": 100}, {"max_table_bits": 1 << 24}):
        with pytest.raises(ValueError, match="must be in"):
            rom.infer(tmp_path / "not_read.sv", "bad", **opts)


@requires_yosys
def test_corrupt_inference_cannot_prove_against_itself(tmp_path, monkeypatch):
    from dataclasses import replace

    src = tmp_path / "orig.sv"
    src.write_text(
        "module orig(input [1:0] select_i,output val); assign val=^select_i; endmodule"
    )
    out = tmp_path / "proof"
    table = rom.infer(src, "orig")
    monkeypatch.setattr(
        rom, "infer", lambda *a, **kw: replace(table, words=(0, 1, 0, 0))
    )
    with pytest.raises(ValueError, match="COUNTEREXAMPLE"):
        rom.build_rtl(src, "orig", out)
    witness = json.loads((out / "formal/counterexample.json").read_text())
    assert witness["inputs"] == {"select_i[0]": 0, "select_i[1]": 1}
    assert witness["mismatches"][0]["name"] == "val"
    assert not (out / "place.mcfunction").exists()
