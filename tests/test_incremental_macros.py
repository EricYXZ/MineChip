"""Reuse frozen memory views while deriving a fresh peripheral layout and proof."""

import json
from pathlib import Path

import pytest

from rededa import closure, formal, macrogen, weave

LOOKUP = Path(__file__).resolve().parents[1] / "examples/macros/rtl/inline_lookup.sv"


def read(path):
    return json.loads(path.read_bytes())


def compile_lookup(path, output, **kw):
    return weave.build(
        path,
        top="inline_lookup",
        out=output,
        display=False,
        physical={"effort": "fast"},
        macro="chip",
        **kw,
    )


def test_peripheral_edit_keeps_core_fixed_and_replays_master_without_a_new_solve(
    tmp_path, monkeypatch
):
    before, after = tmp_path / "before", tmp_path / "after"
    original = compile_lookup(LOOKUP, before)
    assert original["closure"]["status"] == "LAYOUT_PROVED"
    source = tmp_path / "changed.sv"
    source.write_text(LOOKUP.read_text().replace("data ^ {4{invert}}", "data & {4{invert}}"))
    real_prove = formal.prove
    solves = []

    def prove(files, top, *args, **kw):
        solves.append(top)
        return real_prove(files, top, *args, **kw)

    monkeypatch.setattr(formal, "prove", prove)
    monkeypatch.setattr(macrogen, "generate", lambda *_a, **_kw: pytest.fail("master regenerated"))
    data = compile_lookup(source, after, reuse_macros=before)
    assert solves == ["inline_lookup"]
    assert data["closure"]["status"] == "LAYOUT_PROVED"
    assert read(before / "vectors.json") != read(after / "vectors.json")
    assert read(before / "layout.json")["instances"] == read(after / "layout.json")["instances"]
    assert data["report"]["blocks"] != original["report"]["blocks"]
    frozen = read(before / "library.json")["masters"][0]
    reused = read(after / "library.json")["masters"][0]
    assert reused["source"] == "imported" and frozen["manifest_sha256"] == reused["manifest_sha256"]
    for file in (before / frozen["path"]).rglob("*"):
        if file.is_file():
            assert file.read_bytes() == (after / file.relative_to(before)).read_bytes()
    check = read(after / "incremental.json")
    assert check["reused_instances"] == 1 and check["reused_blocks"] > 0
    assert check["instances"][0]["timing"]["read_rt"] > 0
    assert "incremental.json" in read(after / "signoff.json")["bindings"]
    assert str(tmp_path) not in json.dumps(check)
    assert data["closure"]["incremental"]["reused_blocks"] == check["reused_blocks"]
    before.rename(tmp_path / "moved")
    assert closure.preflight(after)["incremental"]["reused_instances"] == 1
    check["instances"][0]["timing"]["read_rt"] -= 1
    (after / "incremental.json").write_text(json.dumps(check))
    with pytest.raises(ValueError, match="incremental"):
        closure.preflight(after)


def test_library_import_and_incremental_invalidation(tmp_path, monkeypatch):
    before = tmp_path / "before"
    compile_lookup(LOOKUP, before)
    newer = tmp_path / "new.sv"
    newer.write_text(LOOKUP.read_text().replace("c3941", "c3942"))
    with pytest.raises(ValueError, match="no matching"):
        compile_lookup(newer, tmp_path / "changed", reuse_macros=before)
    monkeypatch.setattr(macrogen, "generate", lambda *_a, **_kw: pytest.fail("master regenerated"))
    compile_lookup(LOOKUP, tmp_path / "imported", libraries=[before / "library.json"])
    master = read(before / "library.json")["masters"][0]
    path = before / master["path"] / "formal/redproof.trace"
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed|digest|proof"):
        compile_lookup(LOOKUP, tmp_path / "corrupt", reuse_macros=before)


def test_corrupt_parent_index_is_rejected_before_placement(tmp_path):
    before = tmp_path / "before"
    compile_lookup(LOOKUP, before)
    plan = read(before / "floorplan.json")
    plan["instances"][0]["low"][1] += 4
    (before / "floorplan.json").write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="floorplan"):
        compile_lookup(LOOKUP, tmp_path / "after", reuse_macros=before)
