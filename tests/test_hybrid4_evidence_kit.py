"""Offline kits must bind their source and observations, including negative receipts."""

from __future__ import annotations

import json
from zipfile import ZipFile

import pytest

from tools.hybrid4 import evidence_kit as kit


@pytest.mark.parametrize("path", ["", "/a", "C:/file", "a/../b", "a//b", "b\\c", "x:stream",
                                  "foo./s", "src/CON.py", "src/COM1", "NUL"])
def test_reject_nonportable_member(path):
    with pytest.raises(ValueError):
        kit._safe(path)


def test_kit_integrity_and_complete_extraction(tmp_path, monkeypatch):
    source = tmp_path / "source.py"
    source.write_text("print(123)\n", encoding="utf8")
    root = tmp_path / "campaign"
    failed = root / "trial"
    failed.mkdir(parents=True)
    (failed / "inputs.txt").write_bytes(b"failed original\n")
    data = dict(status="FAILED", kind="ValueError", reason="failed automatically", files={})
    (failed / "failed.json").write_text(json.dumps(data), encoding="utf8")
    selected = kit.Selection(root)
    selected.include("first", "failed", "trial", "FAILED")
    monkeypatch.setattr(kit, "_git", lambda *args: kit.io.BASE)
    monkeypatch.setattr(kit, "_sources", lambda: [("source.py", source)])
    out = tmp_path / "kit.zip"
    sealed = kit.pack(out, selected, draft=True)
    with ZipFile(out) as z:
        assert z.read("source.py") == source.read_bytes()
        assert z.read("evidence/trial/inputs.txt") == b"failed original\n"
        assert json.loads(z.read("trials.json"))["trials"]["first"]["status"] == "FAILED"
    dest = tmp_path / "replay"
    assert kit.verify(out, sealed["sha256"], destination=dest)["members"] == sealed["members"]
    assert (dest / "evidence/trial/failed.json").read_bytes() == (failed / "failed.json").read_bytes()
    with pytest.raises(ValueError, match="corrupted"):
        kit.verify(out, "0" * 64)
    with ZipFile(out, "a") as z:
        z.writestr("unlisted.txt", "untrusted")
    with pytest.raises(ValueError):
        kit.verify(out, kit._sha(out))


def test_selecting_observation_does_not_allow_a_world_or_binary(tmp_path):
    selected = kit.Selection(tmp_path)
    p = tmp_path / "world.zip"
    p.write_bytes(b"private")
    with pytest.raises(ValueError, match="world"):
        selected.add(p)
