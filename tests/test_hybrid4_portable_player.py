"""Only issued evidence data may be unpacked or executed by the offline player."""

import json
from zipfile import ZipFile

import pytest

from tools.hybrid4 import evidence_kit as kit, portable_bootstrap as player, portable_player as package


@pytest.mark.parametrize("name", ["../a", "p//q", "/bad", "COM4.py", "n.", "A:/a", "dir/../q", "NUL"])
def test_reject_invalid_paths_before_unpacking(name):
    with pytest.raises(ValueError):
        player._member(name)


def test_player_binds_pinned_inventory_and_rejects_modified_inputs(tmp_path, monkeypatch):
    source = tmp_path / "source.py"
    source.write_text("pass\n", encoding="utf8")
    trial = tmp_path / "trial"
    trial.mkdir()
    (trial / "failed.json").write_text(json.dumps(dict(status="FAILED")), encoding="utf8")
    selected = kit.Selection(tmp_path)
    selected.include("first", "failed", "trial", "FAILED")
    monkeypatch.setattr(kit, "_git", lambda *args: kit.io.BASE)
    monkeypatch.setattr(kit, "_sources", lambda: [("source.py", source)])
    evidence = tmp_path / "observations.zip"
    signed = kit.pack(evidence, selected, draft=True)
    with pytest.raises(ValueError, match="draft"):
        package.catalogue([("lab", evidence)])
    catalog = package.catalogue([("lab", evidence)], allow_drafts=True)
    row = catalog["archives"]["lab"]
    assert row["sha256"] == signed["sha256"] and row["cases"] == ["first"]
    home = tmp_path / "player"
    home.mkdir()
    assert player._source(home, evidence.name) == evidence
    assert player.unpack(evidence, row, home) == signed["members"]
    assert (home / "source.py").read_bytes() == source.read_bytes()
    assert b"--integrity-only" in package.command(inspect=True)
    assert b"--integrity-only" not in package.command()
    assert row["sha256"] in package.guide(catalog).decode("utf-8-sig")
    with pytest.raises(ValueError, match="manifest"):
        player.unpack(evidence, {**row, "manifest_sha256": "0" * 64})
    with ZipFile(evidence, "a") as archive:
        archive.writestr("extra.txt", "unregistered")
    with pytest.raises(ValueError, match="SHA-256"):
        player.unpack(evidence, row)
