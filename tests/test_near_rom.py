"""Unmodified RTL, independent socket proof and physical full-word reprogramming."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from minechip.paths import PDK
from rededa import (
    clockaudit,
    closure,
    fabric,
    formal,
    lvs,
    pixel_panel,
    program_bus,
    program_patch,
    program_rom,
    redproof,
    registers,
    rtl,
    socket_proof,
)
from rededa.pnr import near_rom, voxel
from rededa.pnr.breakout import lift
from rededa.pnr.clocktree import straight

ROOT = Path(__file__).resolve().parents[1]
PALETTE = json.loads((PDK / "weave26.json").read_bytes())["palette"]
SOURCE = """module table64(input wire [5:0] index, output reg [31:0] bits);
always @* case (index)
6'd0: bits = 32'h00000000;
6'd1: bits = 32'hffffffff;
6'd34: bits = 32'h80008000;
default: bits = 32'h0000006f;
endcase
endmodule
module test(input wire clk, input wire [5:0] select, output wire [31:0] panel);
reg [5:0] pc;
always @(posedge clk) pc <= select;
wire [31:0] rom;
table64 img(.index(pc), .bits(rom));
assign panel = rom;
endmodule
"""
WORDS = tuple({0: 0, 1: 0xFFFFFFFF, 34: 0x80008000}.get(i, 0x6F) for i in range(64))


def _open(path, source=SOURCE):
    path.write_text(source, encoding="ascii")
    closed = rtl.read_design(path, "test", case_style="parallel")
    before = deepcopy(vars(closed))
    core = near_rom.open_design(closed, path, "test")
    assert vars(closed) == before
    assert path.read_text(encoding="ascii") == source
    return core


def test_sparse_default_table_opens_duplicate_and_constant_columns(tmp_path):
    core = _open(tmp_path / "case.sv")
    assert core.program_rom["words"] == list(WORDS)
    assert core.program_rom["address"] == [f"pc[{i}]" for i in range(6)]
    assert list(core.inputs)[-32:] == list(near_rom.DATA)
    assert len(set(core.outputs.values())) == 32
    assert not core.unused_inputs
    board = program_bus.bind(fabric.cover(core), core.program_rom)
    assert len(board.inputs) == 6 and len(board.program_pins) == 32
    assert "words" not in board.as_dict()["program_rom"]
    other = _open(tmp_path / "other.sv", SOURCE.replace("ffffffff", "80000000"))
    assert other.program_rom["words"] != core.program_rom["words"]
    assert program_bus.bind(fabric.cover(other), other.program_rom).as_dict() == board.as_dict()


@pytest.mark.parametrize(
    "old,new",
    [
        (".index(pc)", ".index(~pc)"),
        (".index(pc)", ".index({pc[0],pc[4:0]})"),
        ("panel = rom;", "panel = {1'b0,rom[30:0]};"),
        ("table64 img", "wire [31:0] spare; table64 alt(pc,spare); table64 img"),
    ],
)
def test_inexact_interfaces_leave_the_original_design_untouched(tmp_path, old, new):
    assert _open(tmp_path / "case.sv", SOURCE.replace(old, new)) is None


def test_picorv32_opens_all_instruction_bits_without_changing_the_state_cut():
    base = ROOT / "examples/picorv32"
    files = [base / name for name in ("picorv32_redstone.v", "program.sv", "pico_board.sv")]
    graph = rtl.read_design(files, "pico_board", adder="auto", case_style="parallel")
    core = near_rom.open_design(graph, files, "pico_board")
    assert len(core.state_bits) == len(graph.state_bits) == 1779
    assert len(core.outputs) == len(graph.outputs) == 24
    assert len(graph.inputs) == 8 and len(core.inputs) == 40
    assert core.program_rom["address"] == [f"cpu.mem_addr[{i}]" for i in range(2, 8)]
    assert core.program_rom["words"][-52:] == [0x6F] * 52
    assert sum(w.bit_count() for w in core.program_rom["words"]) == 448
    assert not hasattr(graph, "program_rom")


def _fixture():
    p = object.__new__(voxel.Chip)
    p.palette = PALETTE
    p.blocks, p.classes, p.tags = {}, {}, {}
    p.inputs, p.outputs, p.cells = {}, {}, []
    p.tag, p.role = "fixture", "input"
    return p


@pytest.fixture(scope="module")
def circuit(tmp_path_factory):
    """Wired six real master/slave FFs, a bare mask, 32 lifts and 32 lamp probes."""
    directory = tmp_path_factory.mktemp("socket")
    return _physical_socket(directory, SOURCE.replace("pc <= select;", "pc <= select | pc;"))


def _physical_socket(directory, rtl_source):
    source = directory / "case.sv"
    core = _open(source, rtl_source)
    c = program_bus.bind(fabric.cover(core), core.program_rom)
    p = _fixture()
    p.base, p.depth, p.top = 104, 8, 136
    p.half_rt, p.pads = 300, []
    p.clock, p.front, p.registers, p.events = "clk", False, {}, []
    p.plan = SimpleNamespace(c=c)
    p.pack = pack = SimpleNamespace(
        plan=p.plan,
        sites={k: (192, i * (i + 7)) for i, k in enumerate(c.state)},
        left={(0, v): 55 + 2 * i for i, v in enumerate(c.inputs.values())},
        fixed={},
        lamp_panel="4x6",
        tree=True,
        htree=True,
        ring=True,
        console=True,
    )
    program_bus.reserve(pack, 140, 100)
    pack.spans = {k: SimpleNamespace(launch=v) for k, v in pack.left.items()}
    pack.coord = pack.fixed
    for name, (x, z) in zip(c.inputs, pack.sites.values(), strict=True):
        p.solid((x, p.top, z), "register")
        p.solid((x + 4, p.base, z), "register")
        p.inputs[name] = x - 1, p.top, z
        p.put(p.inputs[name], "lever[face=wall,facing=west]")
    registers.columns(p)
    for x, z in pack.sites.values():
        last = lift(p, (x + 4, p.base, z), p.top, "input")
        straight(p, last, (x, p.top, z), "input", "support_io")
    program_bus.attach(p)
    for name, (x, _, z) in zip(c.outputs, p.program_rom["rails"], strict=True):
        p.solid((x, p.base, z), "input")
        p.outputs[name] = x - 1, p.base, z
        p.put(p.outputs[name], "redstone_lamp")
    layout = dict(
        top="test",
        oscillator=p.oscillator,
        inputs=p.inputs,
        outputs=p.outputs,
        registers=p.registers,
        clock=p.clock,
        cells=p.cells,
        program_rom=p.program_rom,
    )
    layout = json.loads(json.dumps(layout))
    envelope = lvs.Extractor(layout, p.blocks)
    full = envelope.extract()
    socket_proof._isolate_mask(layout["program_rom"], envelope)
    bounds = socket_proof.bounds(full.stats, layout["program_rom"])
    assert bounds["hold_rt"] > 0 and bounds["skew_rt"] == 0
    socket_proof.paint(p)
    layout["blocks"] = [[*point, value] for point, value in p.blocks.items()]
    report = dict(core=dict(socket_timing=bounds), period_gt=2 * full.stats["delay_rt"] + 24)
    assert socket_proof.all_masks(layout, report) == bounds
    e = lvs.Extractor(layout, p.blocks)
    result = e.extract()
    recipe = dict(
        top="test",
        files=["case.sv"],
        parameters={},
        defines=[],
        frontend="native",
        proof_engine="redproof-native",
    )
    (directory / "input.sv").write_bytes(source.read_bytes())
    for name, data in (
        ("recipe.json", recipe),
        ("program-rom.json", p.program_rom),
        ("netlist.json", c.as_dict()),
    ):
        (directory / name).write_text(json.dumps(data), encoding="ascii")
    trial = formal.prove(
        [source], "test", result.graph, directory / "formal", timeout_ms=20000, cut_lemmas=True
    )
    assert trial["status"] == "PROVED" and trial["checked_bits"] == len(c.state) + len(c.outputs)
    proof = near_rom.prove(directory, "test", result, p.program_rom, timeout_ms=20000)
    assert proof["checked_bits"] == trial["checked_bits"] + len(c.program["address"])
    assert proof["free_instruction_bits"] == len(c.program["data"])
    return directory, layout, e, result, bounds


def test_independent_proofs_and_blind_oracle_accept_a_renamed_eight_by_five_socket(tmp_path):
    from minechip import flash, flash_trial

    source = """module lookup(input wire [2:0] which, output wire [4:0] content);
        assign content = {which[0], which, 1'b1};
    endmodule
    module test(input wire clk, input wire [2:0] choose, output wire [4:0] observed);
        reg [2:0] pointer;
        always @(posedge clk) pointer <= choose | pointer;
        lookup tile(.which(pointer), .content(observed));
    endmodule
    """
    directory, layout, extractor, result, bounds = _physical_socket(tmp_path, source)
    proof = program_bus.audit(directory, layout, None, extractor, result, reprove=True)
    assert proof["read_bits"] == bounds["contacts"] == 40
    assert proof["socket"]["free_instruction_bits"] == 5
    assert proof["address_pins"] == 3 and proof["depth"] == 8
    assert layout["program_rom"]["mask"]["word_bytes"] == 1
    assert (directory / "firmware/program.bin").read_bytes() == bytes(
        (row & 1) << 4 | row << 1 | 1 for row in range(8)
    )
    flash.write(directory / "osc.json",
                dict(registers=[dict(name=k) for k in layout["registers"]]))
    flash.write(directory / "closure.json", dict(top=layout["top"]))
    replay = list(flash_trial.expected(directory, [12] * 8, 3))
    assert replay == [(0, 12, "000", "00110")] * 3


def test_physical_closed_and_open_proofs_replay_without_search(circuit, monkeypatch):
    directory, layout, e, result, bounds = circuit

    def no_search(*args, **kwargs):
        pytest.fail("verification may not replace a proof")

    monkeypatch.setattr(redproof, "prove", no_search)
    check = program_bus.audit(directory, layout, None, e, result)
    assert check["status"] == "PASS" and check["read_bits"] == 2048
    assert check["socket"]["status"] == "PROVED"
    assert check["used_data_bits"] == list(range(32))
    assert check["size"] == [131, 7, 97]
    assert result.stats["delay_rt"] <= bounds["delay_rt"]
    assert result.stats["max_dust"] == 0
    check["all_masks_timing"] = bounds
    contract = dict(
        top="test",
        formal=json.loads((directory / "formal/equivalence.json").read_bytes()),
        bindings=closure._bindings(directory),
    )
    closure._direct_socket(contract, check)
    check["socket"]["checked_bits"] -= 1
    with pytest.raises(ValueError, match="board signoff"):
        closure._direct_socket(contract, check)


def test_fresh_open_proof_cannot_replace_the_frozen_evidence(circuit):
    directory, layout, _, result, _ = circuit
    before = closure._bindings(directory)
    _, receipt = near_rom.verify(directory, "test", result, layout["program_rom"], reprove=True)
    assert receipt["status"] == "PROVED" and receipt["checked_bits"] == 44
    assert before == closure._bindings(directory)


def test_high_register_tap_still_drives_the_real_physical_address(circuit):
    directory, layout, e, _, _ = circuit
    blocks = e.b.copy()
    for reg in e.reg.values():
        x, y, z = reg["tap"]
        blocks[x, y + 1, z - 1] = "redstone_torch"
        blocks[x, y + 2, z - 1] = "yellow_concrete"
    raised = lvs.Extractor(layout, blocks)
    raised.extract()
    assert all("receiver" in reg and reg["q"] == reg["slave"] for reg in raised.reg.values())
    nets = json.loads((directory / "netlist.json").read_bytes())
    assert program_bus._check_port(layout["program_rom"], nets, layout, raised, WORDS) > 0


def test_each_logged_instruction_is_bound_to_the_post_edge_address(circuit, tmp_path):
    directory, layout, _, _, _ = circuit
    for name in ("program-rom.json", "firmware/socket/binding.json", "firmware/program.hex"):
        target = tmp_path / name
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_bytes((directory / name).read_bytes())
    names = list(reversed(layout["registers"]))
    spec = dict(expected=[dict(q=f"{row:06b}") for row in range(64)])
    cycles = [(0, 0, i * 500 + 450) for i in range(64)]
    trace = tmp_path / "rom-reads.csv"
    log = "edge,sample_gt,address,word\n" + "".join(
        f"{i},{at},{i},{WORDS[i]:08x}\n" for i, (_, _, at) in enumerate(cycles)
    )
    trace.write_text(log, encoding="ascii")
    report = clockaudit._program_reads(clockaudit._Evidence(tmp_path), names, spec, cycles)
    assert report["samples"] == 64 and report["addresses"] == list(range(64))
    trace.write_text(log.replace("80008000", "80008001"), encoding="ascii")
    with pytest.raises(ValueError, match="mismatch on edge 34"):
        clockaudit._program_reads(clockaudit._Evidence(tmp_path), names, spec, cycles)


@pytest.mark.parametrize("key", ["rails", "address_q", "address_probes"])
def test_free_pin_replay_rejects_swapping_equal_factory_columns_or_addresses(circuit, key):
    directory, layout, _, result, _ = circuit
    pins = deepcopy(layout["program_rom"])
    assert all((w & 1) == ((w >> 1) & 1) for w in WORDS)
    pins[key][0], pins[key][1] = pins[key][1], pins[key][0]
    with pytest.raises(ValueError):
        near_rom.verify(directory, "test", result, pins)


def test_edit_all_2048_contacts_without_touching_any_route(circuit):
    _, layout, e, _, bounds = circuit
    info = layout["program_rom"]
    pins = {k: info[k] for k in ("x", "y", "address_z", "data_z")}
    image = tuple(w ^ 0xFFFFFFFF for w in WORDS)
    edits, _ = program_patch._changes(pins, WORDS, image, 0)
    assert len(edits) == 2048
    blocks = e.b.copy()
    for edit in edits:
        pos = tuple(edit["position"])
        if edit["after"]:
            blocks[pos] = "redstone_torch"
        else:
            del blocks[pos]
    assert program_rom.decode(blocks, **pins) == image
    changed = lvs.extract(layout, blocks)
    assert changed.stats["delay_rt"] <= bounds["delay_rt"]
    for row, expected in enumerate(image):
        state = {f"pc[{i}]": (row >> i) & 1 for i in range(6)}
        value = changed.values(dict.fromkeys(changed.graph["inputs"], 0), state)
        assert sum(v << i for i, v in enumerate(value["outputs"].values())) == expected


def test_a_hidden_fanout_above_a_mask_line_violates_the_socket(circuit):
    _, layout, e, _, _ = circuit
    info = layout["program_rom"]
    blocks = e.b.copy()
    for _, _, pos in socket_proof.mask_positions(info):
        blocks[pos] = "redstone_torch"
    x, y, z = info["x"] - 2, info["y"] + 7, info["data_z"][0]
    blocks[x, y, z] = "redstone_torch"
    blocks[x, y + 1, z] = "yellow_concrete"
    extractor = lvs.Extractor(layout, blocks)
    extractor.extract()
    with pytest.raises(ValueError, match="outside the socket"):
        socket_proof._isolate_mask(info, extractor)


@pytest.mark.parametrize("drop", [134, 136])
def test_both_switch_decks_preserve_polarity_with_free_rows_in_both_directions(drop):
    p = _fixture()
    p.base, p.switch_taps = 152, {}
    for i in range(8):
        name = f"pin[{i}]"
        x, z = 162 - i * 4, 32 + i * 4
        start = x, p.base - 12, z
        p.solid(start, "input")
        contact, _ = pixel_panel._switch_pair(p, name, x, i, -18, start, p.base - drop)
        p.inputs[name] = contact
        lift(p, start, p.base - 2, "input")
        p.put((x, p.base - 1, z), "redstone_torch")
        p.solid((x, p.base, z), "input")
        assert p.switch_taps[name] == (x, p.base - drop, 4 * i)
        for deck, site in (("upper", (x, p.base, z)), ("lower", p.switch_taps[name])):
            for d in (-1, 1):
                point = x + d, site[1], site[2]
                p.put(point, "redstone_lamp")
                p.outputs[f"{deck}{d}.{name}"] = point
    result = lvs.extract(dict(inputs=p.inputs, outputs=p.outputs), p.blocks)
    for selected in p.inputs:
        values = {k: k == selected for k in p.inputs}
        outputs = result.values(values)["outputs"]
        assert all(level == key.endswith(selected) for key, level in outputs.items())
