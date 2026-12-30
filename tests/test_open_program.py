"""The CPU proof and its isolated archive have no instruction image."""

import json
import shutil

import pytest

from rededa import open_program, phase_proof, redproof

PC = [f"pc[{i}]" for i in range(6)]
TOP = "slot"
RECIPE = dict(top=TOP, power_on=True, proof_engine="redproof-native", frontend="native")
SOURCE = """module slot(input wire clk, reset, input wire [5:0] jump,
        input wire [31:0] rom_data, output reg [31:0] led);
    reg [5:0] pc;
    always @(posedge clk) begin
        pc <= reset ? 6'b0 : jump;
        led <= rom_data ^ {26'b0,pc};
    end
endmodule
"""


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = tmp_path_factory.mktemp("socket")
    src = root / "open.sv"
    src.write_text(SOURCE)
    proof = root / "proof"
    _, r = open_program.certify([src], TOP, proof, address=PC)
    dest = root / "build"
    emitted, archive = open_program.stage([src], TOP, proof, dest, address=PC)
    assert archive == r
    assert "rom" not in r and "words" not in r["socket"]
    assert r["inputs"] == 39 and r["original_proof"]["bits"] == 70
    assert r["socket"]["data"] == list(open_program.DATA)
    (dest / "socket-formal/rtl").mkdir(parents=True)
    shutil.copyfile(emitted, dest / "socket-formal/rtl/gold.sv")
    (dest / "formal/rtl").mkdir(parents=True)
    (dest / "firmware").mkdir()
    return dest


def _image(project, word):
    # The enclosing hardware proof checks the physical connection. Here
    # the closed and the socket sources must remain bound independently.
    (project / "firmware/program.hex").write_text(f"{word:08x}\n" * 64)
    base = (project / "phase/projected.sv").read_bytes()
    outer = base + f"// factory image {word}\n".encode()
    (project / "input.sv").write_bytes(outer)
    (project / "formal/rtl/gold.sv").write_bytes(outer)


def test_phase_receipt_is_identical_for_different_external_images(project, tmp_path, monkeypatch):
    dest = tmp_path / "project"
    shutil.copytree(project, dest)
    phase = dest / "phase"
    saved = {p: p.read_bytes() for p in phase.rglob("*") if p.is_file()}
    graph = open_program.read_core(phase, TOP)
    assert len(graph.inputs) == 39 and not graph.unused_inputs
    assert graph.outputs.keys() == {f"led[{i}]" for i in range(32)}
    report = redproof._read(phase / "binding.json")
    assert set(report["socket"]["projected_address"]) <= graph.state_bits.keys()

    def forbidden(*args, **kwargs):
        pytest.fail("firmware replacement must not start proof search")

    monkeypatch.setattr(redproof, "Prover", forbidden)
    monkeypatch.setattr(redproof, "CutProver", forbidden)
    for word in (0, 0xFFFFFFFF, 0xA56F0123):
        _image(dest, word)
        for replay in (False, True):
            assert phase_proof.audit_project(dest, RECIPE, replay=replay) == report
    assert {p: p.read_bytes() for p in phase.rglob("*") if p.is_file()} == saved


@pytest.mark.parametrize("path", ["input.sv", "formal/rtl/gold.sv", "socket-formal/rtl/gold.sv"])
def test_independent_open_and_closed_source_bindings(project, tmp_path, path):
    dest = tmp_path / "project"
    shutil.copytree(project, dest)
    _image(dest, 0x13)
    target = dest / path
    target.write_bytes(target.read_bytes() + b"// changed\n")
    with pytest.raises(ValueError, match="differs from the circuit"):
        phase_proof.audit_project(dest, RECIPE, replay=False)


def test_no_hidden_mask_or_permuted_address_in_phase_material(project, tmp_path):
    dest = tmp_path / "project"
    shutil.copytree(project, dest)
    _image(dest, 0x13)
    image = dest / "phase/mask.hex"
    image.write_text("deadbeef\n")
    with pytest.raises(ValueError, match="unexpected files"):
        phase_proof.audit_project(dest, RECIPE, replay=False)
    image.unlink()
    receipt = dest / "phase/binding.json"
    data = redproof._read(receipt)
    data["socket"]["projected_address"].reverse()
    receipt.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="correspondence"):
        phase_proof.audit_project(dest, RECIPE, replay=False)


def test_rejects_a_tied_bit_and_an_image_supplied_as_a_hardware_source(tmp_path):
    source = tmp_path / "cpu.sv"
    source.write_text(SOURCE.replace("led <= rom_data", "led <= {1'b0,rom_data[30:0]}"))
    with pytest.raises(ValueError, match="32 instruction bits"):
        open_program.certify([source], TOP, tmp_path / "proof", address=PC)
    program = tmp_path / "program.sv"
    program.write_text(SOURCE)
    # A filename alone cannot change whether this circuit has an open bus.
    _, report = open_program.certify([program], TOP, tmp_path / "renamed", address=PC)
    assert report["socket"]["address"] == PC
    program.write_text(SOURCE.replace("endmodule", 'initial $readmemh("mask.hex", pc); endmodule'))
    with pytest.raises(ValueError, match="free of ROM"):
        open_program.certify([program], TOP, tmp_path / "bad", address=PC)


def test_a_socket_cannot_be_silently_audited_as_an_unrelated_plain_project(tmp_path):
    (tmp_path / "input.sv").write_text(SOURCE)
    (tmp_path / "socket-formal").mkdir()
    with pytest.raises(ValueError, match="missing open socket"):
        phase_proof.audit_project(tmp_path, RECIPE, replay=False)
