"""Topology, editable mixed readout and independent saved-image negative controls."""

from __future__ import annotations

from copy import deepcopy
import json

import pytest

from rededa.frontend import rtl
from rededa.pnr import hex_program, near_rom, program_bus, program_rom, signal_strength
from rededa.synth import hybrid_domains


def _tile(bits, width, origin=(0, 70)):
    shape = program_rom.Shape(bits, width)
    az = [6 * i - 2 for i in range(bits)]
    dz = [2 * i for i in shape.data_rows]
    image = tuple(sum(((row + lane * 5) % 16) << (4 * lane)
                      for lane in range(shape.digits)) % (1 << width) for row in range(shape.depth))
    x, y = origin
    tile = hex_program.make(image, x=x, y=y, address_z=az, data_z=dz)
    info = {k: tile[k] for k in ("hex", "size", "inputs", "outputs")}
    info.update(x=x, y=y, address_z=az, data_z=dz, mask_bits=width * shape.depth,
                format="minechip/program-rom-1", direct=True, socket=True,
                rails=[], address_probes=[], data_probes=[])
    info["mask"] = program_bus.mask_map(info)
    return {tuple(row[:3]): row[3] for row in tile["blocks"]}, info, image


@pytest.mark.parametrize("bits,width", [(2, 4), (3, 11), (4, 17), (6, 32)])
def test_real_decoder_channels_and_canonical_edits(bits, width):
    blocks, info, image = _tile(bits, width, origin=(8, -12))
    levers = [(9, -12, z) for z in info["address_z"]]
    rows = [[*p, raw] for p, raw in blocks.items()]
    rows.extend([*p, "lever[face=wall,facing=east]"] for p in levers)
    probes = [lane["bus"] for lane in info["hex"]["channels"]] + info["outputs"]
    network = signal_strength.compile_network(rows, probes)
    for r, word in enumerate(image):
        actual = network.simulate({p: bool(r >> i & 1) for i, p in enumerate(levers)})[0]
        assert actual == [word >> (4 * j) & 15 for j in range(width // 4)] + [
            15 * (word >> j & 1) for j in range(width)]
    mutable = {p for _, _, p in hex_program.contacts(info)}
    assert len(mutable) == len(image) * (2 * (width // 4) + width % 4)
    frozen = {p: s for p, s in blocks.items() if p not in mutable}
    assert hex_program.decode(blocks, info) == image
    for words in ((0,) * len(image), ((1 << width) - 1,) * len(image), image[::-1]):
        changes = list(hex_program.edits(info, words))
        assert len(changes) == len(mutable) and {p for p, _ in changes} == mutable
        for point, state in changes:
            if state == "air":
                blocks.pop(point, None)
            else:
                blocks[point] = state
        assert hex_program.decode(blocks, info) == words
        assert {p: s for p, s in blocks.items() if p not in mutable} == frozen


def test_translation_includes_references_adc_and_binary_tail():
    blocks, info, image = _tile(4, 17)
    before = set(hex_program.contacts(info))
    program_bus.translate(info, 7, -19)
    assert set(hex_program.contacts(info)) == {(r, b, (x + 7, y, z - 19))
                                               for r, b, (x, y, z) in before}
    moved = {(x + 7, y, z - 19): raw for (x, y, z), raw in blocks.items()}
    assert hex_program.decode(moved, json.loads(json.dumps(info))) == image


@pytest.mark.parametrize("fault", ["mask", "alias", "decoder", "adc", "reference", "extra"])
def test_reject_unobservable_analog_and_decoder_faults(fault):
    blocks, info, _ = _tile(3, 9)
    lane = info["hex"]["channels"][0]
    if fault == "mask":
        blocks[tuple(lane["rows"][0]["mask"])] = "comparator[mode=compare,facing=north]"
    elif fault == "alias":
        lane["rows"][0]["lo"] = lane["rows"][1]["lo"]
    elif fault == "decoder":
        blocks.pop((-2, 73, -2))
    elif fault == "adc":
        lane["out"][0], lane["out"][1] = lane["out"][1], lane["out"][0]
    elif fault == "reference":
        blocks[tuple(lane["rows"][0]["hi"])] = "composter[level=7]"
    else:
        blocks[(-1, 70, 3)] = "gold_block"
    with pytest.raises(ValueError):
        hex_program.decode(blocks, info)


def test_parameter_table_recovers_all_words_and_masks_unreachable_x(tmp_path):
    text = """module tab #(parameter [63:0] K = 0)(input [3:0] a, output [3:0] q);
assign q = K[a*4 +: 4];
endmodule
module system_top #(parameter [63:0] IMAGE = 64'hfedcba9876543210)
(input clock, input [3:0] next_a, output [3:0] y);
reg [3:0] r;
always @(posedge clock) r <= next_a;
tab #(.K(IMAGE)) u(.a(r),.q(y));
endmodule"""
    path = tmp_path / "unit.sv"
    path.write_text(text, encoding="ascii")
    g = rtl.read_design(path, "system_top", frontend="native", case_style="parallel")
    original = deepcopy(vars(g))
    opened = near_rom.open_design(g, path, "system_top")
    assert opened.program_rom["words"] == list(range(16))
    assert original == vars(g)
    plan = hybrid_domains.partition(opened)
    assert plan["read_port"]["strength_groups"] == [[0, 1, 2, 3]]
    opened.program_rom["words"] = [0] * 16
    assert hybrid_domains.partition(opened) == plan


def test_thresholds_are_electrical_and_tiny_tables_fall_back():
    assert not hybrid_domains.costs(3, 256)["eligible"]
    assert not hybrid_domains.costs(32, 4)["eligible"]
    assert hybrid_domains.costs(16, 16, adc=4)["eligible"]
    assert not hybrid_domains.costs(16, 16, dac=4, adc=12)["eligible"]
    assert hybrid_domains.partition(rtl.Graph())["mode"] == "binary"
    graph = rtl.Graph()
    a = [graph.make("IN", f"p{i}") for i in range(8)]
    b = [graph.make("IN", f"q{i}") for i in range(8)]
    graph.add(a, b)
    assert hybrid_domains.partition(graph)["carries"]
