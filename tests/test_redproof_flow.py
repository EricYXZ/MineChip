"""RedProof integration with ordered RTL, evidence replay, and hard masters."""

from __future__ import annotations

import builtins
import hashlib
import json
from pathlib import Path
import subprocess

import pytest

from minechip import verify
from rededa import (
    cellbook,
    closure,
    formal,
    macrogen,
    macrocheck,
    masterbook,
    qualify,
    redproof,
    weave,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def no_external(monkeypatch):
    """An explicit native run must fail rather than switch proof engines."""
    original = builtins.__import__
    run = subprocess.run

    def guard(module, *args, **kwargs):
        if module.split(".")[0] in ("z3", "pysat"):
            pytest.fail(f"unexpected external solver import {module}")
        return original(module, *args, **kwargs)

    def child(argv, *args, **kwargs):
        if any("yosys" in str(v).lower() or "iverilog" in str(v).lower() for v in argv):
            pytest.fail(f"unexpected reference subprocess {argv!r}")
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guard)
    monkeypatch.setattr(subprocess, "run", child)


def _full_adder(folder, engine="redproof"):
    return weave.build(
        ROOT / "examples/full_adder.sv",
        out=folder,
        offline=True,
        physical={"topology": "matrix", "effort": "fast"},
        frontend="native" if engine == "redproof-native" else "slang",
        proof_engine=engine,
    )


@pytest.mark.parametrize("engine", ["redproof", "redproof-native"])
def test_native_offline_build_and_independent_reproof(tmp_path, no_external, engine):
    out = tmp_path / "adder"
    result = _full_adder(out, engine)
    assert result["closure"]["status"] == "LAYOUT_PROVED"
    assert result["report"]["formal"]["method"] == redproof.METHOD
    assert result["report"]["formal"]["proof_engine"] == engine
    assert not (out / "formal/proof.smt2").exists()
    assert not (out / "formal/gold.ys").exists()
    assert closure.certify(out)["status"] == "LAYOUT_PROVED"
    replay = {}
    root = tmp_path / "replay"
    root.mkdir()
    verify._proof(
        out,
        result["report"],
        verify._read(out / "layout.json"),
        verify._read(out / "recipe.json"),
        root,
        rtl=True,
        replay=replay,
    )
    assert replay["status"] == "PROVED"
    assert replay["reference_match"] == "byte-identical"
    assert replay["checked_bits"] == 2 and replay["solver"] == redproof.SOLVER


@pytest.mark.parametrize("engine", ["redproof", "redproof-native"])
def test_native_ordered_files_includes_parameters_and_defines(tmp_path, no_external, engine):
    src = tmp_path / "src"
    src.mkdir()
    hdr = tmp_path / "headers"
    hdr.mkdir()
    (hdr / "outer.svh").write_text('`include "inner.svh"\n')
    (hdr / "inner.svh").write_text(
        "`ifdef TEST\n`define MASK 1'b1\n`else\n`define MASK 1'b0\n`endif\n"
    )
    top, sub = src / "wrapper.sv", src / "gates.v"
    top.write_bytes(
        b'\xef\xbb\xbf`include "outer.svh"\r\n'
        b"module dut #(parameter M=0) (input a,output y);\r\n"
        b"wire b; sub u(a,b); assign y=b ^ M[0] ^ `MASK;\r\nendmodule\r\n"
    )
    sub.write_text("module sub(input a,output b); assign b=a; endmodule\n")
    p = dict(inputs={"a": 1}, outputs={"y": 1}, nodes={1: ["IN", []]})
    out = tmp_path / "target"
    recipe = dict(
        top="dut",
        files=[top.name, sub.name],
        parameters={"M": 1},
        defines=["TEST"],
        proof_engine=engine,
    )
    proof = formal.prove(
        [top, sub],
        "dut",
        p,
        out / "formal",
        include_dirs=[hdr],
        defines=recipe["defines"],
        parameters=recipe["parameters"],
        proof_engine=recipe["proof_engine"],
    )
    assert proof["status"] == "PROVED", proof
    (out / "input.sv").write_bytes(top.read_bytes() + b"\n" + sub.read_bytes())
    (out / "physical.json").write_text(json.dumps(p))
    src.rename(tmp_path / "detached")
    hdr.rename(tmp_path / "detached-headers")
    report = dict(top="dut", formal=proof)
    layout = dict(clock=None, registers={}, inputs={"a": []}, outputs={"y": []})
    replay = {}
    check = tmp_path / "checked"
    check.mkdir()
    verify._proof(out, report, layout, recipe, check, rtl=True, replay=replay)
    assert replay["source"] == "rededa/rtl-1" and replay["roots"] == 2
    assert replay["reference_match"] == "byte-identical"
    for i, mutation in enumerate(
        [
            dict(parameters={"M": 0}),
            dict(defines=[]),
            dict(files=list(reversed(recipe["files"]))),
            dict(proof_engine="yosys-z3"),
        ]
    ):
        dest = tmp_path / f"mutated{i}"
        dest.mkdir()
        with pytest.raises(ValueError):
            verify._proof(out, report, layout, {**recipe, **mutation}, dest)


def test_tampering_rejected_before_release(tmp_path, monkeypatch, no_external):
    out = tmp_path / "adder"
    _full_adder(out)

    def unexpected(*args, **kwargs):
        raise AssertionError("release attempted to start the game before proof checks")

    monkeypatch.setattr(qualify, "run", unexpected)
    for artifact in (
        "gold.recipe.json",
        "redproof.trace",
        "redproof.json",
        "gold.json",
        "rtl/manifest.json",
        "rtl/gold.sv",
        "gold.sv",
    ):
        path = out / "formal" / artifact
        raw = path.read_bytes()
        path.write_bytes(raw + b"bad")
        with pytest.raises(ValueError):
            weave.release(out, install=False)
        path.write_bytes(raw)
    assert closure.gate(out)["formal"]["status"] == "PROVED"


def test_rehashing_detached_gold_netlist_cannot_replace_the_source(tmp_path, no_external):
    out = tmp_path / "adder"
    result = _full_adder(out)
    folder = out / "formal"
    path = folder / "gold.json"
    net = verify._read(path)
    net["creator"] = "unrelated"
    path.write_text(json.dumps(net))
    result["report"]["formal"]["reference_json_sha256"] = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()
    (folder / "equivalence.json").write_text(json.dumps(result["report"]["formal"]))
    temp = tmp_path / "check"
    temp.mkdir()
    with pytest.raises(ValueError, match="reference differs from archived RTL"):
        verify._proof(
            out,
            result["report"],
            verify._read(out / "layout.json"),
            verify._read(out / "recipe.json"),
            temp,
        )


def test_explicit_engine_never_falls_back(tmp_path, no_external):
    src = tmp_path / "bad.sv"
    src.write_text("module bad(input clk,a,output reg q); always @(negedge clk) q<=a; endmodule")
    p = dict(
        inputs={"a": 1},
        outputs={"q": 2},
        clock="clk",
        state={"q": 2},
        next={"q": 1},
        nodes={1: ["IN", []], 2: ["STATE", []]},
    )
    result = formal.prove(src, "bad", p, tmp_path / "proof", proof_engine="redproof")
    assert result["status"] == "UNKNOWN" and result["method"] == redproof.METHOD
    assert "reason" in result and not (tmp_path / "proof/proof.smt2").exists()
    invalid = formal.prove(src, "bad", p, tmp_path / "proof", proof_engine="no_such_engine")
    assert invalid["status"] == "UNKNOWN" and "unknown proof engine" in invalid["reason"]


def test_native_master_catalogue_replay_and_rehashed_corruption(tmp_path, no_external):
    root = tmp_path / "masters"
    root.mkdir()
    name = "native_ram"
    folder = root / name
    spec = macrogen.Spec("sram", 4, 2, name)
    manifest = macrogen.generate(spec, folder, proof_engine="redproof")
    item = dict(manifest, path=name, manifest_sha256=macrogen.digest(folder / "manifest.json"))
    result = masterbook._payload(root, item, verify=True, reprove=True)
    assert result["proof"] == 10
    macrocheck._source(tmp_path, name, None)
    trace = folder / "formal/redproof.trace"
    trace.write_bytes(trace.read_bytes() + b"[]\n")
    manifest["files"]["formal/redproof.trace"] = macrogen.digest(trace)
    (folder / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="trace"):
        macrocheck._source(tmp_path, name, None)


@pytest.mark.parametrize(
    "part",
    ["formal/rtl/gold.sv", "formal/gold.sv", "formal/gold.assets.json", "formal/rtl/manifest.json"],
)
def test_native_master_raw_sources_remain_bound_after_rehashing(part):
    """Check a small in-memory manifest without generating or editing the stock PDK."""
    model = b"module ram(input a, output y); assign y=a; endmodule\n"
    digest = hashlib.sha256(len(model).to_bytes(8, "big") + model).hexdigest()
    manifest = dict(
        format="rededa/rtl-1",
        roots=["gold.sv"],
        images=[],
        rtl_sha256=digest,
        units=[
            dict(
                id="gold.sv",
                name="ram.sv",
                bytes=len(model),
                sha256=hashlib.sha256(model).hexdigest(),
                includes=[],
                images=[],
            )
        ],
    )
    files = {
        "ram.sv": model,
        "formal/rtl/gold.sv": model,
        "formal/gold.sv": model,
        "formal/gold.assets.json": b"[]",
        "formal/rtl/manifest.json": json.dumps(manifest).encode(),
    }
    proof = {"rtl_sha256": digest}
    masterbook._native_source(files.__getitem__, "ram", proof)
    files[part] = b'["unexpected"]' if part.endswith(".json") else model + b"// changed\n"
    with pytest.raises(ValueError, match="native proof source"):
        masterbook._native_source(files.__getitem__, "ram", proof)


def test_untrusted_catalogue_keys_are_not_last_writer_wins(tmp_path):
    catalogue = tmp_path / "library.json"
    catalogue.write_bytes(b'{"format":"unrelated","format":"rededa/catalog-1","masters":[]}')
    with pytest.raises(ValueError, match="duplicate key"):
        masterbook.records(tmp_path)
    with pytest.raises(ValueError, match="duplicate key"):
        cellbook._read(catalogue)


def test_replay_rejects_stale_engine_artifacts_and_detached_assets(tmp_path, no_external):
    src = tmp_path / "tap.sv"
    src.write_text("module tap(input a, output y); assign y=a; endmodule\n")
    dst = tmp_path / "formal"
    p = dict(inputs={"a": 1}, outputs={"y": 1}, nodes={1: ["IN", []]})
    proof = formal.prove(src, "tap", p, dst, proof_engine="redproof-native")
    assert proof["status"] == "PROVED", proof
    roots = [dst / "gold.sv"]
    assert formal.replay_redproof(dst, p, proof, roots)["status"] == "PROVED"
    for field, bad in (("partition_bits", False), ("timeout_ms", 0), ("elapsed_ms", -1)):
        with pytest.raises(ValueError, match="time or partition"):
            formal.replay_redproof(dst, p, {**proof, field: bad}, roots)
    for name in ("proof.smt2", "counterexample.smt2", "gold.ys"):
        (dst / name).write_text("stale")
        with pytest.raises(ValueError, match="mixed RedProof"):
            formal.replay_redproof(dst, p, proof, roots)
        (dst / name).unlink()
    (dst / "gold.assets.json").write_text('[{"name":"other.hex"}]')
    with pytest.raises(ValueError, match="asset list"):
        formal.replay_redproof(dst, p, proof, roots)


@pytest.mark.parametrize("rom, budget", [(False, 60_000), (True, 600_000)])
def test_temp_reproof_retains_socket_strategy_without_importing_a_recipe_budget(
    tmp_path, monkeypatch, no_external, rom, budget
):
    # Only _proof's search policy depends on this flag. The exact adder
    # circuit, archived reference, endpoint count and miter must stay fixed.
    root = tmp_path / "adder"
    result = _full_adder(root, "redproof-native")
    layout = verify._read(root / "layout.json")
    if rom:
        layout["program_rom"] = {"socket": True}
    recipe = verify._read(root / "recipe.json")
    recipe["timeout_ms"] = 2**61
    observed = []
    search = redproof.prove

    def watch(*args, **kw):
        observed.append((kw["lemmas"], kw["timeout_ms"]))
        return search(*args, **kw)

    monkeypatch.setattr(redproof, "prove", watch)
    temp = tmp_path / "temp"
    temp.mkdir()
    replay = {}
    verify._proof(root, result["report"], layout, recipe, temp, rtl=True, replay=replay)
    assert observed == [(rom, budget)]
    assert replay["checked_bits"] == 2 and replay["reference_match"] == "byte-identical"
    assert replay["miter_sha256"] == result["report"]["formal"]["miter_sha256"]
