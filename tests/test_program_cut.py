"""Instruction ROM cut, PC-only liveness, and tamper-resistant phase replay."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil

import pytest

from rededa import phase_proof, program_cut, redproof

TOP = "terminal"
ADDRESS = [f"pc[{i}]" for i in range(6)]
DATA = [f"rom_data[{i}]" for i in range(32)]
WORDS = [(i * 17) | ((63 - i) << 16) | ((i & 1) << 31) for i in range(64)]
RECIPE = dict(top=TOP, frontend="native", proof_engine="redproof-native", power_on=True)


def _fixtures(folder):
    # The PC has no fanout on the open side of this cut. Its liveness
    # must still follow from the external ROM connection.
    common = """module terminal(input wire clk, reset, input wire [5:0] jump,
                 %s output wire [31:0] led);
      reg [5:0] pc;
      always @(posedge clk) pc <= reset ? 6'b0 : jump;
      %s
      assign led = rom_data;
    endmodule
    """
    closed = folder / "board.sv"
    closed.write_text(
        common % ("", "wire [31:0] rom_data; program_rom imem(.addr(pc), .data(rom_data));")
    )
    opened = folder / "open.sv"
    opened.write_text(common % ("input wire [31:0] rom_data,", ""))
    rom = folder / "program.sv"
    rom.write_text(
        "module program_rom(input wire [5:0] addr, output reg [31:0] data);\n"
        "always @* case(addr)\n"
        + "".join(f"6'd{i}: data=32'h{w:08x};\n" for i, w in enumerate(WORDS))
        + "default: data=32'b0; endcase\nendmodule\n"
    )
    return [rom, closed], [opened]


def _certify(folder: Path, **options):
    opts = dict(words=WORDS, address=ADDRESS, timeout_ms=30000)
    opts.update(options)
    return program_cut.certify(
        [folder / "program.sv", folder / "board.sv"],
        [folder / "open.sv"],
        TOP,
        folder / "phase",
        **opts,
    )


@pytest.fixture(scope="module")
def signed(tmp_path_factory):
    folder = tmp_path_factory.mktemp("program")
    _fixtures(folder)
    _certify(folder)
    return folder


def test_projected_cut_is_not_an_extra_visible_port_and_replays_without_search(signed, monkeypatch):
    phase = signed / "phase"
    core = program_cut.read_core(phase, TOP)
    binding = redproof._read(phase / "binding.json")
    assert binding["full_q"] == binding["projected_q"] == 6
    assert binding["original_proof"]["bits"] == binding["projection_proof"]["bits"] == 38
    assert list(core.inputs) == ["reset", *(f"jump[{i}]" for i in range(6)), *DATA]
    assert set(core.outputs) == {f"led[{i}]" for i in range(32)}
    assert set(core.state_bits) == set(binding["rom"]["projected_address"])
    assert binding["rom"]["words"] == WORDS and binding["rom"]["address"] == ADDRESS
    assert binding["rom"]["data"] == DATA
    assert (phase / "program.hex").read_bytes() == b"".join(f"{w:08x}\n".encode() for w in WORDS)
    projected = (phase / "projected.sv").read_text()
    assert "input wire [31:0] rom_data" not in projected
    pc = ",".join(reversed(binding["rom"]["projected_address"]))
    assert f"program_rom imem(.addr({{{pc}}}), .data(rom_data));" in projected

    def refuse(*a, **kw):
        pytest.fail("replay tried to run proof search")

    monkeypatch.setattr(redproof, "Prover", refuse)
    monkeypatch.setattr(redproof, "CutProver", refuse)
    before = {p: p.read_bytes() for p in phase.rglob("*") if p.is_file()}
    src, replay = _certify(signed, replay=True)
    assert src == phase / "projected.sv" and replay == binding
    assert before == {p: p.read_bytes() for p in phase.rglob("*") if p.is_file()}


def test_every_row_and_bit_survives_composition_including_duplicate_and_empty_columns(signed):
    opened = program_cut._read_open([signed / "open.sv"], TOP, (), ADDRESS)
    graph, rows, data = program_cut._compose(opened, WORDS, ADDRESS)
    assert len(set(rows) | set(data.values())) == 96
    assert not data.keys() & graph.inputs.keys()
    for row, word in enumerate(WORDS):
        values = {1: True}
        values.update({graph.state_bits[k]: bool(row & (1 << i)) for i, k in enumerate(ADDRESS)})
        for k in [*rows, *data.values()]:
            op, args = graph.nodes[k]
            assert op == "OR"
            values[k] = any(values[abs(v)] == (v > 0) for v in args)
        assert [j for j, select in enumerate(rows) if not values[select]] == [row]
        assert sum(int(values[data[key]]) << i for i, key in enumerate(DATA)) == word


def test_wrong_address_order_fails_the_complete_board_miter(tmp_path):
    _fixtures(tmp_path)
    with pytest.raises(ValueError, match="complete instruction source not proved"):
        _certify(tmp_path, address=list(reversed(ADDRESS)))
    report = redproof._read(tmp_path / "phase/original/redproof.json")
    assert report["status"] == "COUNTEREXAMPLE"
    assert not (tmp_path / "phase/binding.json").exists()


def test_bypassing_the_data_bus_is_rejected_even_when_the_open_pc_is_live(tmp_path):
    _, opened = _fixtures(tmp_path)
    opened[0].write_text(opened[0].read_text().replace("led = rom_data", "led = {26'b0,pc}"))
    with pytest.raises(ValueError, match="bypassed"):
        _certify(tmp_path)


def test_image_cannot_differ_from_any_bit_of_the_assembled_module(tmp_path):
    _fixtures(tmp_path)
    # The bit need not be part of the instruction's active opcode fields.
    with pytest.raises(ValueError, match="word 63"):
        _certify(tmp_path, words=[*WORDS[:-1], WORDS[-1] ^ (1 << 29)])
    for wrong in (WORDS[:-1], [False, *WORDS[1:]], [-1, *WORDS[1:]], [2**32, *WORDS[1:]]):
        with pytest.raises(ValueError, match="64 unsigned"):
            _certify(tmp_path, words=wrong)


@pytest.mark.parametrize(
    "name,field",
    [
        ("program.hex", "program_sha256"),
        ("core.sv", "core_sha256"),
        ("projected.sv", "projected_sha256"),
        ("state-map.json", "state_map_sha256"),
        ("cover.json", "cover_sha256"),
    ],
)
def test_rehashing_stale_instruction_material_does_not_bless_it(signed, tmp_path, name, field):
    root = tmp_path / "copy"
    shutil.copytree(signed, root)
    folder = root / "phase"
    binding = redproof._read(folder / "binding.json")
    path = folder / name
    if name == "cover.json":
        graph = program_cut._read_open([root / "open.sv"], TOP, (), ADDRESS)
        closed, _, data = program_cut._compose(graph, WORDS, ADDRESS)
        cover = redproof._read(path)
        cover["constants"][str(closed.state_bits[ADDRESS[0]])] = 0
        cover["constants"][str(data["rom_data[1]"])] = 0
        path.write_text(json.dumps(cover))
    elif name == "state-map.json":
        pins = redproof._read(path)
        a, b = ADDRESS[:2]
        pins[a], pins[b] = pins[b], pins[a]
        path.write_text(json.dumps(pins))
    else:
        path.write_bytes(path.read_bytes() + b"\n")
    parent = binding["rom"] if field in binding["rom"] else binding
    parent[field] = hashlib.sha256(path.read_bytes()).hexdigest()
    (folder / "binding.json").write_text(json.dumps(binding))
    with pytest.raises(ValueError):
        _certify(root, replay=True)


@pytest.fixture(scope="module")
def project(signed, tmp_path_factory):
    folder = tmp_path_factory.mktemp("portable")
    src, binding = program_cut.stage(
        [signed / "program.sv", signed / "board.sv"],
        [signed / "open.sv"],
        TOP,
        signed / "phase",
        folder,
        words=WORDS,
        address=ADDRESS,
    )
    assert src == folder / "phase/projected.sv"
    assert binding == redproof._read(signed / "phase/binding.json")
    (folder / "formal/rtl").mkdir(parents=True)
    shutil.copyfile(src, folder / "input.sv")
    shutil.copyfile(src, folder / "formal/rtl/gold.sv")
    return folder


def test_portable_archive_replays_both_source_sets(project, monkeypatch):
    binding = redproof._read(project / "phase/binding.json")
    assert sorted(p.name for p in (project / "phase/rtl").iterdir()) == ["board.sv", "program.sv"]
    assert sorted(p.name for p in (project / "phase/open").iterdir()) == ["open.sv"]

    def no_search(*args, **kwargs):
        pytest.fail("phase replay may not replace archived evidence with a fresh proof")

    monkeypatch.setattr(redproof, "Prover", no_search)
    monkeypatch.setattr(redproof, "CutProver", no_search)
    for replay in (False, True):
        assert phase_proof.audit_project(project, RECIPE, replay=replay) == binding
    with pytest.raises(ValueError, match="zero-start"):
        phase_proof.audit_project(project, dict(RECIPE, power_on=False), replay=False)


def test_archive_cannot_drop_rom_identity_or_redirect_the_open_sources(project, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(project, copy)
    record = copy / "phase/binding.json"
    binding = redproof._read(record)
    rom = binding.pop("rom")
    record.write_text(json.dumps(binding))
    with pytest.raises(ValueError, match="instruction cut"):
        phase_proof.audit_project(copy, RECIPE, replay=False)
    binding["rom"] = rom
    rom["open_sources"][0]["name"] = "../rtl/board.sv"
    record.write_text(json.dumps(binding))
    with pytest.raises(ValueError, match="source name"):
        phase_proof.audit_project(copy, RECIPE, replay=False)


def test_rehashing_pc_pin_swap_still_disagrees_with_projected_rtl(project, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(project, copy)
    record = copy / "phase/binding.json"
    binding = redproof._read(record)
    pins = copy / "phase/state-map.json"
    state = redproof._read(pins)
    a, b = ADDRESS[:2]
    state[a], state[b] = state[b], state[a]
    pins.write_text(json.dumps(state))
    binding["rom"]["projected_address"] = [state[k] for k in ADDRESS]
    binding["state_map_sha256"] = hashlib.sha256(pins.read_bytes()).hexdigest()
    record.write_text(json.dumps(binding))
    with pytest.raises(ValueError, match="PC wiring"):
        phase_proof.audit_project(copy, RECIPE, replay=False)


def test_rehashing_the_hex_cannot_change_the_mask_program(project, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(project, copy)
    record = copy / "phase/binding.json"
    binding = redproof._read(record)
    hexfile = copy / "phase/program.hex"
    words = binding["rom"]["words"]
    words[60] ^= 1 << 10
    hexfile.write_bytes(program_cut._image(words))
    binding["rom"]["program_sha256"] = hashlib.sha256(hexfile.read_bytes()).hexdigest()
    record.write_text(json.dumps(binding))
    with pytest.raises(ValueError, match="word 60"):
        phase_proof.audit_project(copy, RECIPE, replay=False)


def test_stage_rejects_a_failed_proof_without_publishing_an_archive(signed, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(signed, copy)
    folder = tmp_path / "broken"
    roots = [copy / "program.sv", copy / "board.sv"]
    with pytest.raises(ValueError, match="matching open sources"):
        phase_proof.stage(roots, TOP, copy / "phase", folder)
    trace = copy / "phase/original/redproof.trace"
    trace.write_bytes(trace.read_bytes() + b"[]\n")
    with pytest.raises(ValueError, match="trailing"):
        phase_proof.stage(
            roots,
            TOP,
            copy / "phase",
            folder,
            open_files=[copy / "open.sv"],
            words=WORDS,
            address=ADDRESS,
        )
    assert not list(folder.iterdir())
