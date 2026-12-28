"""Require exact proof bytes even after editor newline conversion."""

from __future__ import annotations

import hashlib
import json

import pytest

from examples.source_binding import signed_example


def seal(d, data, editor=True):
    name = "source.sv" if editor else "counter.sv"
    if editor:
        (d / name).write_bytes(data)
    (d / "recipe.json").write_text(json.dumps({"files": [name]}))
    (d / "input.sv").write_bytes(data)
    gold = d / "formal/rtl/gold.sv"
    gold.parent.mkdir(parents=True, exist_ok=True)
    gold.write_bytes(data)
    manifest = {
        "roots": ["gold.sv"],
        "units": [
            {
                "id": "gold.sv",
                "name": name,
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
            }
        ],
    }
    (gold.parent / "manifest.json").write_text(json.dumps(manifest))


def test_allows_only_consistent_studio_line_breaks(tmp_path):
    original = tmp_path / "counter.sv"
    raw = b"module counter;\r\n// sim\nendmodule\r\n"
    original.write_bytes(raw)
    converted = raw.replace(b"\r\n", b"\n")
    seal(tmp_path, raw)
    assert signed_example(tmp_path, original, "mismatch") == raw
    seal(tmp_path, converted)
    assert signed_example(tmp_path, original, "mismatch") == converted
    for variant in (
        converted + b"\n",
        raw.replace(b"\r\n", b"\n", 1),
        converted.replace(b"sim", b"gen"),
    ):
        seal(tmp_path, variant)
        with pytest.raises(ValueError, match="mismatch"):
            signed_example(tmp_path, original, "mismatch")
    (tmp_path / "source.sv").unlink()
    seal(tmp_path, converted, editor=False)
    with pytest.raises(ValueError, match="mismatch"):
        signed_example(tmp_path, original, "mismatch")
    seal(tmp_path, raw, editor=False)
    assert signed_example(tmp_path, original, "mismatch") == raw
    (tmp_path / "recipe.json").unlink()
    assert signed_example(tmp_path, original, "mismatch") == raw
    (tmp_path / "formal/rtl/gold.sv").write_bytes(converted)
    (tmp_path / "input.sv").write_bytes(converted)
    with pytest.raises(ValueError, match="mismatch"):
        signed_example(tmp_path, original, "mismatch")


@pytest.mark.parametrize(
    "file", ("input.sv", "source.sv", "formal/rtl/gold.sv", "formal/rtl/manifest.json")
)
def test_rejects_independent_edits_to_every_bound_unit(tmp_path, file):
    original = tmp_path / "counter.sv"
    raw = b"module counter; endmodule\r\n"
    original.write_bytes(raw)
    seal(tmp_path, raw.replace(b"\r\n", b"\n"))
    target = tmp_path / file
    if file.endswith(".json"):
        data = json.loads(target.read_bytes())
        data["units"][0]["sha256"] = hashlib.sha256(raw).hexdigest()
        target.write_text(json.dumps(data))
    else:
        target.write_bytes(raw)
    with pytest.raises(ValueError, match="mismatch"):
        signed_example(tmp_path, original, "mismatch")
