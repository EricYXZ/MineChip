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


@pytest.mark.parametrize("bits,width", [(2, 4), (4, 17), (6, 32)])
def test_stacked_clock_uses_real_unoccupied_apertures(bits, width):
    from types import SimpleNamespace
    from rededa.pnr import fast_trunk, near_place

    shape = program_rom.Shape(bits, width, True, True)
    program = dict(address=list(range(bits)), data=list(range(width)), hex=True, balanced=True)
    c = SimpleNamespace(program=program, program_pins={"axis": 0})
    pack = SimpleNamespace(plan=SimpleNamespace(c=c), left={(0, 0): 2})
    x0 = shape.lift_span + 4
    rows = [2 * i for i in shape.data_rows]
    tile = hex_program.make([0] * shape.depth, x=x0, y=54, address_z=[
        6 * i - 2 for i in range(bits)], data_z=rows, balanced=True)
    occupied = {(x, z) for x, _, z, *_ in tile["blocks"]}
    # Even a zero reference may become a redstone block on the next flash.
    references = {(x, z) for group in tile["hex"]["channels"] for row in group["rows"]
                  for x, _, z in [row["hi"]]}
    used = free = 0
    for x in range(5, x0, 2):
        for z in range(rows[0] - 1, rows[0] + 8 * (width // 4), 2):
            assert not near_place._strength_clear(c, x, z)
            if fast_trunk._clock_socket_clear(pack, x, z):
                assert (x, z) not in occupied
                assert references.isdisjoint({(x - 1, z), (x + 1, z), (x, z - 1), (x, z + 1)})
                free += 1
            else:
                used += 1
    assert used > free > 0
    assert fast_trunk._clock_socket_clear(pack, x0 - 3, rows[0] - 3)
    assert near_place._strength_clear(c, x0 - 3, rows[0] - 3)


@pytest.mark.parametrize("value", [None, True, "automatic", 0, ["balanced"]])
def test_checkpoint_rejects_invented_voltage_receivers(tmp_path, value):
    from rededa.pnr import checkpoint

    route = tmp_path / "route.json"
    route.write_text(json.dumps(dict(format="weave/channel-1", schedule="weave3",
                                     hybrid_receiver=value)), encoding="utf8")
    with pytest.raises(ValueError, match="voltage receiver"):
        checkpoint.settings(route)


@pytest.mark.parametrize("bits,width", [(2, 4), (3, 11), (4, 17), (6, 32)])
def test_folded_readout_matches_cut_back_collector_and_every_reference(bits, width):
    from tools.hybrid4 import folded_rom

    shape = program_rom.Shape(bits, width, True, True, True)
    opts = dict(x=27, y=64, address_z=[6*i-2 for i in range(bits)],
                data_z=[2*i for i in shape.data_rows])
    image = tuple((i * 8934211) % (1 << width) for i in range(shape.depth))
    original = folded_rom.make(image, **opts)
    tile = hex_program.make(image, **opts, balanced=True, folded=True)
    assert tile["size"][0] == 2*shape.depth + 23 == shape.span+1
    assert all(v == original[k] for k,v in tile.items() if k != "blocks")
    actual = {tuple(row[:3]): row[3] for row in tile["blocks"]}
    assert len(actual) == len(tile["blocks"])
    assert actual == {tuple(row[:3]): row[3] for row in original["blocks"]}
    info = dict(**opts, **{k:tile[k] for k in ("size", "hex", "inputs", "outputs")},
                direct=True, socket=True)
    assert program_rom.Shape.pins(info) == shape
    assert hex_program.decode(actual, info) == image
    for fill in ((1 << width)-1, 0):
        words = (fill,) * shape.depth
        for p, raw in hex_program.edits(info, words):
            if raw == "air":
                actual.pop(p, None)
            else:
                actual[p] = raw
        assert hex_program.decode(actual, info) == words
    info["hex"]["receiver"] = "balanced"
    with pytest.raises(ValueError):
        hex_program.decode(actual, info)
