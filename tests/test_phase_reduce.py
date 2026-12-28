"""Check the producer separately from the independent ternary-cover checker."""

from __future__ import annotations

import itertools
import json
import shutil

import pytest

from examples.frontend.serv_trace.generate import simulate
from rededa import phase_proof, phase_reduce, rtl

SOURCE = """
module gates(input wire clk, reset, input wire [2:0] in, output wire [2:0] y);
    reg toggle, duplicate, dead, data, muted;
    always @(posedge clk) begin
        if (reset) begin
            toggle <= 1;
            duplicate <= 1;
            dead <= 0;
        end else begin
            toggle <= !toggle;
            duplicate <= !duplicate;
            dead <= dead & in[0];
        end
        muted <= in[1];
        data <= |in;
    end
    assign y = {data, (dead & muted) | toggle, duplicate & in[0]};
endmodule
"""


def design(tmp_path):
    source = tmp_path / "gates.sv"
    source.write_text(SOURCE, encoding="ascii")
    return source, rtl.read_design(source, "gates", adder="prefix")


@pytest.mark.parametrize("phases,loop", [(3, 2), (7, 1), (9, 4)])
def test_specialization_all_inputs_repeated_and_midcycle_resets(tmp_path, phases, loop):
    _, graph = design(tmp_path)
    cert = phase_reduce.cover(graph, reset="reset", phases=phases, loop=loop)
    pared = phase_reduce.specialize(graph, cert)
    assert {"dead", "muted"}.isdisjoint(pared.state_bits)
    if loop % 2 == 0:
        assert len(pared.state_bits) == 2
    sv, names = phase_reduce.emit(pared, "gates")
    assert "|{" in sv
    dest = tmp_path / "reduced.sv"
    dest.write_bytes(sv.encode())
    reduced = rtl.read_design(dest, "gates")
    assert list(reduced.inputs) == list(graph.inputs)
    assert list(reduced.outputs) == list(graph.outputs)
    remap = {v: k for k, v in names.items()}
    indices = [list(graph.state_bits).index(remap[k]) for k in reduced.state_bits]
    seen, todo = set(), ["0" * len(graph.state_bits)]
    while todo:
        q = todo.pop()
        if q in seen:
            continue
        seen.add(q)
        for bits in itertools.product("01", repeat=len(graph.inputs)):
            pins = "".join(bits)
            out, nxt = simulate(graph, pins, q)
            cut, after = simulate(reduced, pins, "".join(q[i] for i in indices))
            assert out == cut and after == "".join(nxt[i] for i in indices)
            todo.append(nxt)
    assert len(seen) >= 6


@pytest.mark.parametrize("n,loop", [(1, 1), (2, 2), (10, 0), (10, True), (4097, 10)])
def test_bounds(tmp_path, n, loop):
    _, g = design(tmp_path)
    with pytest.raises(ValueError):
        phase_reduce.cover(g, reset="reset", phases=n, loop=loop)


def test_incomplete_cover_is_never_used(tmp_path):
    _, g = design(tmp_path)
    with pytest.raises(TimeoutError):
        phase_reduce.cover(g, reset="reset", phases=12, loop=2, max_steps=2)
    cert = phase_reduce.cover(g, reset="reset", phases=6, loop=2)
    cert["constants"][str(g.state_bits["data"])] = 0
    with pytest.raises(ValueError):
        phase_reduce.specialize(g, cert)


def test_project_replays_source_and_projection_and_binds_zero_start(tmp_path):
    source, g = design(tmp_path)
    proof = tmp_path / "proof"
    project = tmp_path / "project"
    _, receipt = phase_proof.certify([source], "gates", proof, phases=8, loop=2)
    generated, result = phase_proof.stage([source], "gates", proof, project, phases=8, loop=2)
    assert result == receipt
    assert receipt["original_proof"]["bits"] == len(g.state_bits) + 3
    assert receipt["projection_proof"]["bits"] == len(g.state_bits) - 3 + 3
    root = project / "formal/rtl"
    root.mkdir(parents=True)
    shutil.copyfile(generated, project / "input.sv")
    shutil.copyfile(generated, root / "gold.sv")
    spec = dict(top="gates", power_on=True, frontend="native", proof_engine="redproof-native")
    assert phase_proof.audit_project(project, spec, replay=True) == receipt
    with pytest.raises(ValueError):
        phase_proof.audit_project(project, dict(spec, power_on=False), replay=False)
    for name in (
        "rtl/gates.sv",
        "state-map.json",
        "projection/redproof.trace",
        "original/redproof.trace",
        "projected.sv",
        "cover.json",
    ):
        f = project / "phase" / name
        saved = f.read_bytes()
        f.write_bytes(saved + b" ")
        with pytest.raises(ValueError):
            phase_proof.audit_project(project, spec, replay=False)
        f.write_bytes(saved)
    rename = json.loads((proof / "state-map.json").read_bytes())
    cover = json.loads((proof / "cover.json").read_bytes())
    bad = tmp_path / "bad.sv"
    bad.write_text(
        generated.read_text().replace("assign y[2] = ", "assign y[2] = ~"), encoding="ascii"
    )
    assert (
        phase_proof.projection(g, cover, rename, bad, "gates", tmp_path / "fault")["status"]
        == "COUNTEREXAMPLE"
    )


def test_phase_source_requires_a_proof(tmp_path):
    (tmp_path / "input.sv").write_text(phase_reduce.HEADER + "\n", encoding="ascii")
    with pytest.raises(ValueError, match="missing phase certificate"):
        phase_proof.audit_project(tmp_path, {}, replay=False)
