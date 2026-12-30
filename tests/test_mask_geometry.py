"""Variable-width mask geometry, saved-world readback and in-place mask patching."""

from hashlib import sha256
import json
import random
import re

import pytest

from minechip import cli, flash, flash_trial
from rededa import anvil, closure, lvs, program_bus, program_patch, program_readback, program_rom, weave
from test_program_patch import source


def _tile(bits, width):
    shape = program_rom.Shape(bits, width)
    rng = random.Random(bits * width)
    words = tuple(rng.getrandbits(width) for _ in range(shape.depth))
    x, y = 170, 66
    addr = [20 + 6 * i for i in range(bits)]
    data = [addr[-1] + 4 + 2 * i for i in range(width)]
    geo = dict(x=x, y=y, address_z=addr, data_z=data)
    tile = program_rom.make(words, **geo)
    blocks = lvs.layout_blocks(tile)
    assert program_rom.decode(blocks, **geo) == words
    pins = dict(inputs={f"a{i}": (x+1, y, z) for i, z in enumerate(addr)},
                outputs={f"d{i}": (x-shape.span-1, y+6, z) for i, z in enumerate(data)})
    physical = lvs.extract(pins, {
        **blocks,
        **dict.fromkeys(pins["inputs"].values(), "lever[face=wall,facing=east]"),
        **dict.fromkeys(pins["outputs"].values(), "redstone_lamp"),
    })
    physical.graph["outputs"].update(physical.ids)
    for i, word in enumerate(words):
        outputs = physical.values({f"a{b}": i >> b & 1 for b in range(bits)})["outputs"]
        assert sum(outputs[f"d{b}"] << b for b in range(width)) == word
    # Reconstruct a real settled device map at the final address from LVS.
    for pos, state in blocks.items():
        kind, props = lvs.parse(state)
        if kind in lvs.TORCH or kind == "repeater":
            field = "powered" if kind == "repeater" else "lit"
            blocks[pos] = anvil._state(kind, {**props, field: str(bool(outputs[pos])).lower()})
    return shape, words, blocks, geo


@pytest.mark.parametrize(("bits", "width"), [(1, 1), (2, 3), (3, 13), (5, 39)])
def test_variable_mask_decoder_and_lvs_agree_on_every_address(bits, width):
    shape, words, blocks, geo = _tile(bits, width)
    assert program_rom.decode(blocks, **geo) == words
    assert len(shape.binary(words)) == shape.depth * ((width + 7) // 8)
    assert all(len(row) == (width + 3) // 4 for row in shape.hex(words).splitlines())
    with pytest.raises(ValueError, match="unsigned"):
        shape.validate([*words[:-1], 1 << width])


@pytest.mark.parametrize("extension", ["hex", "bin"])
def test_hot_patch_and_archive_discovery_use_geometry_and_metadata(tmp_path, extension):
    shape, words, blocks, geo = _tile(3, 13)
    project = tmp_path / "board"
    firmware = project / "firmware"
    firmware.mkdir(parents=True)
    before = source(tmp_path, blocks)
    prior = sha256(before.read_bytes()).hexdigest()
    program = [word ^ 0x1001 for word in words]
    pins = dict(**geo, direct=True, socket=True, mask=program_bus.mask_map(geo), top="renamed")
    flash.write(project / "program-rom.json", pins)
    path = project / "renamed.zip"
    change = program_patch.patch(before, path, pins, program)
    assert change["changed_bits"] == 2 * shape.depth
    assert change["source_sha256"] == sha256(before.read_bytes()).hexdigest() == prior
    (project / "unrelated.zip").write_bytes(b"must not be opened")
    (firmware / "program.hex").write_bytes(shape.hex(program))
    (firmware / "program.bin").write_bytes(shape.binary(program))
    observed = program_readback.readback(project)
    assert observed["status"] == "PASS" and observed["assembly"] == "NOT_PROVIDED"
    assert observed["words"] == program and observed["width"] == shape.width
    assert observed["binary_sha256"] == change["binary_sha256"]
    assert observed["hex_sha256"] == change["hex_sha256"]
    image, assembly, count = flash.socket_image(project, firmware / f"program.{extension}")
    assert image.words == tuple(program) and assembly is None and count == shape.depth
    pins["mask"]["depth"] *= 2
    with pytest.raises(ValueError, match="mask map"):
        program_readback._pins(json.dumps(pins).encode())


def test_default_cli_registered_mask_is_rename_invariant_and_can_be_reprogrammed(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(weave, "ROOT", tmp_path)
    body = """module store(input wire [2:0] point, output reg [4:0] value);
        always @* case (point)
            3'd0: value = 5'd21;
            3'd2: value = 5'd9;
            3'd7: value = 5'd31;
            default: value = 5'd0;
        endcase
    endmodule
    module system_under_test(input wire timebase, input wire [2:0] channel,
                             output wire [4:0] visible);
        reg [2:0] pointer;
        always @(posedge timebase) pointer <= channel | pointer;
        store leaf(.point(pointer), .value(visible));
    endmodule
    """
    rng = random.Random(712934)
    mapping = {k: f"m{rng.getrandbits(56):014x}" for k in
               "store point value system_under_test timebase channel visible pointer leaf".split()}
    fingerprints = []
    for i, names in enumerate(({}, mapping)):
        folder = tmp_path / f"source-{i}"
        folder.mkdir()
        rtl = folder / f"arbitrary-file-{i}.sv"
        rtl.write_text(re.sub(r"\b\w+\b", lambda m: names.get(m[0], m[0]), body), encoding="ascii")
        assert cli.main([str(rtl)]) in (None, 0)
        project = tmp_path / "build/v3" / names.get("system_under_test", "system_under_test")
        report = flash.read(project / "closure.json")
        assert report["status"] == "LAYOUT_PROVED" and report["game"] == "NOT_RUN"
        assert closure.gate(project)["program_rom"] == report["program_rom"]
        assert report["formal"]["status"] == report["program_rom"]["socket"]["status"] == "PROVED"
        assert report["program_rom"]["read_bits"] == 40
        layout = flash.read(project / "layout.json")
        phy = lvs.extract(layout)
        assert phy.stats["cts"]["skew_rt"] == 0
        assert phy.stats["max_dust"] == 0
        fingerprints.append((report["blocks"], report["size"], report["timing"],
                             sorted(row[:4] for row in layout["blocks"])))
    assert fingerprints[0] == fingerprints[1]
    replacement = tmp_path / "independent.hex"
    replacement.write_bytes(program_rom.Shape(3, 5).hex([17] * 8))
    before = closure._bindings(project)
    output = tmp_path / "burn"
    receipt = flash.burn(project, replacement, output)
    assert receipt == flash.verify_burn(project, output)
    assert receipt["status"] == "EXPORTED" and not receipt["archive_sha256"]
    assert receipt["supplied_words"] == 8 and not receipt["nop_padding"]
    assert closure._bindings(project) == before
    assert list(flash_trial.expected(project, [17] * 8, 2)) == [(0, 17, "000", "10001")] * 2


def test_default_cli_infers_standalone_case_rom_without_keyword_port_names(tmp_path, monkeypatch):
    monkeypatch.setattr(weave, "ROOT", tmp_path)
    file = tmp_path / "arbitrary_lookup.sv"
    file.write_text("""module decode_unit(input wire [2:0] code, output reg [5:0] lights);
        always @* case (code)
            3'd0: lights = 6'd23;
            3'd4: lights = 6'd5;
            3'd7: lights = 6'd63;
            default: lights = 6'd12;
        endcase
    endmodule""", encoding="ascii")
    assert cli.main([str(file)]) in (None, 0)
    project = tmp_path / "build/v3/decode_unit"
    assert flash.read(project / "closure.json")["status"] == "LAYOUT_PROVED"
    layout = flash.read(project / "layout.json")
    assert layout["macro"]["kind"] == "ROM" and layout["macro"]["depth"] == 8
    assert len(layout["inputs"]) == 3 and len(layout["outputs"]) == 6
    assert closure.gate(project)["formal"]["status"] == "PROVED"
