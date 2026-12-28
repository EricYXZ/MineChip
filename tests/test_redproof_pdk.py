"""Explicit engine selection, read-only PDK reuse, and parser provenance."""

from __future__ import annotations

import builtins
import hashlib
import json
from pathlib import Path
import sys
import types

import pytest

from minechip import technology, verify
from rededa import cellbook, formal, gold, macrogen, masterbook


def _snapshot(root):
    return {
        file.relative_to(root): (
            file.stat().st_mtime_ns,
            hashlib.sha256(file.read_bytes()).hexdigest(),
        )
        for file in root.rglob("*")
        if file.is_file()
    }


def test_explicit_library_engine_is_checked_before_writing(tmp_path):
    spec = tmp_path / "library.json"
    spec.write_text(json.dumps([{"kind": "sram", "depth": 4, "width": 2, "name": "scratch4"}]))
    out = tmp_path / "isolated"
    args = ["--out", str(out), "--proof-engine", "redproof"]
    masterbook.main(["--spec", str(spec), *args])
    before = _snapshot(out)
    masterbook.main(["--check", "--reprove", *args])
    assert _snapshot(out) == before
    for engine in ("yosys-z3", "redproof-native"):
        with pytest.raises(ValueError, match="proof engine differs"):
            masterbook.main(["--out", str(out), "--check", "--proof-engine", engine])
        with pytest.raises(ValueError, match="proof engine differs"):
            macrogen.main(
                ["library", "--spec", str(spec), "--out", str(out), "--proof-engine", engine]
            )
    assert _snapshot(out) == before


@pytest.mark.parametrize("engine", ["redproof", "redproof-native"])
def test_technology_stages_and_checks_both_native_views(tmp_path, monkeypatch, engine):
    # One matrix-only cell and one memory keep this CLI test portable and
    # lightweight. The user's PDK and all of its existing views are untouched.
    spec_dir = tmp_path / "spec"
    spec_dir.mkdir()
    (spec_dir / "library.json").write_text(
        json.dumps([{"kind": "sram", "depth": 4, "width": 2, "name": "scratch4"}])
    )
    monkeypatch.setattr(technology, "PDK", spec_dir)
    if engine == "redproof-native":
        _strict_import(monkeypatch)
    selected = [s for s in cellbook.specifications() if s.name == "RAIL_BUF"]
    monkeypatch.setattr(cellbook, "specifications", lambda fanin: iter(selected))
    target = tmp_path / "isolated"
    args = ["--out", str(target), "--proof-engine", engine]
    assert technology.main(args) == 0
    page = (target / "pdk/cells/index.html").read_text(encoding="utf8")
    assert "formal/redproof.trace" in page and "formal/proof.smt2" not in page
    assert (target / "memory-pdk/scratch4/formal/redproof.trace").is_file()
    before = _snapshot(target)
    assert technology.main([*args, "--check"]) == 0
    assert technology.main(["--out", str(target), "--check"]) == 0
    for kind in ("cells", "memory"):
        with pytest.raises(ValueError, match="proof engine differs"):
            technology.main(["--only", kind, "--out", str(target), "--proof-engine", "yosys-z3"])
    assert _snapshot(target) == before


def _strict_import(monkeypatch):
    original = builtins.__import__

    def forbid(name, *args, **kwargs):
        if name.split(".")[0] in ("pyslang", "z3", "pysat") or name in (
            "rededa.reference_rtl",
            "reference_rtl",
        ):
            pytest.fail("unexpected parser or solver " + name)
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", forbid)


def test_parser_choice_is_bound_even_when_the_bit_equations_match(tmp_path, monkeypatch):
    # The stub supplies an identity table to isolate the dispatch and archive
    # checks from the parser itself. The full parser is tested separately.
    calls = []

    def identity(files, top, **kwargs):
        calls.append([Path(f).name for f in files])
        return {
            "ports": {
                "a": {"direction": "input", "bits": [2]},
                "y": {"direction": "output", "bits": [2]},
            },
            "netnames": {},
            "cells": {},
        }

    stub = types.ModuleType("rededa.reference_rtl_native")
    stub.compile_module = identity
    monkeypatch.setitem(sys.modules, "rededa.reference_rtl_native", stub)
    _strict_import(monkeypatch)
    src = tmp_path / "wire.sv"
    src.write_text("module tap(input a,output y); assign y=a; endmodule\n")
    dst = tmp_path / "proof"
    p = dict(inputs={"a": 1}, outputs={"y": 1}, nodes={1: ["IN", []]})
    proof = formal.prove(src, "tap", p, dst, proof_engine="redproof-native")
    assert proof["status"] == "PROVED", proof
    assert proof["reference_engine"] == gold.SELF_ENGINE
    assert proof["reference"] == gold.SELF_REFERENCE
    recipe = verify._read(dst / "gold.recipe.json")
    assert recipe["reference_engine"] == gold.SELF_ENGINE
    assert calls == [["gold.sv"]]
    assert formal.replay_redproof(dst, p, proof, [dst / "gold.sv"])["status"] == "PROVED"
    for key, value in (
        ("proof_engine", "redproof"),
        ("reference_engine", "slang"),
        ("reference", gold.NATIVE_REFERENCE),
    ):
        with pytest.raises(ValueError):
            formal.replay_redproof(dst, p, {**proof, key: value}, [dst / "gold.sv"])
    recipe.pop("reference_engine")
    recipe["format"] = "minechip/reference-rtl-1"
    (dst / "gold.recipe.json").write_text(json.dumps(recipe))
    proof["reference_recipe_sha256"] = hashlib.sha256(
        (dst / "gold.recipe.json").read_bytes()
    ).hexdigest()
    with pytest.raises(ValueError, match="reference settings"):
        formal.replay_redproof(dst, p, proof, [dst / "gold.sv"])


def test_native_parser_integration_without_slang(tmp_path, monkeypatch):
    _strict_import(monkeypatch)
    src = tmp_path / "tap.sv"
    src.write_text("module tap(input wire a, output wire y); assign y=~a; endmodule\n")
    dst = tmp_path / "proof"
    p = dict(inputs={"a": 1}, outputs={"y": -1}, nodes={1: ["IN", []]})
    proof = formal.prove(src, "tap", p, dst, proof_engine="redproof-native")
    assert proof["status"] == "PROVED", proof
    assert formal.replay_redproof(dst, p, proof, [dst / "gold.sv"])["status"] == "PROVED"
