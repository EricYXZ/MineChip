"""Only issued evidence data may be unpacked or executed by the offline player."""

import json
import os
from pathlib import Path
from zipfile import ZipFile

import pytest

from tools.hybrid4 import evidence_kit as kit, portable_bootstrap as player, portable_player as package


@pytest.mark.parametrize("name", ["../a", "p//q", "/bad", "COM4.py", "n.", "A:/a", "dir/../q", "NUL"])
def test_reject_invalid_paths_before_unpacking(name):
    with pytest.raises(ValueError):
        player._member(name)


def test_check_long_components_and_unicode_without_replacing_any_file(tmp_path):
    names = ["ordinary", "a/b/c/d/script.py", "资料/🧪.txt", "some/path/" + "x"*60]
    assert player._units("🧪") == 2
    player._preflight(tmp_path, names)
    assert not list(tmp_path.iterdir())
    stale = tmp_path / "ordinary"
    stale.write_text("keep", encoding="utf8")
    with pytest.raises(ValueError, match="empty"):
        player._preflight(tmp_path, names)
    assert stale.read_text(encoding="utf8") == "keep"
    with pytest.raises(ValueError, match="invalid evidence"):
        player._preflight(tmp_path, ["../elsewhere"])


def test_incompatible_path_is_rejected_before_writing_the_archive(tmp_path, monkeypatch):
    def fake(self, *args, **kwargs):
        raise OSError("long path unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fake)
        with pytest.raises(ValueError, match="--work-dir"):
            player._preflight(tmp_path, ["evidence.json"])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("success", [False, True])
def test_user_selected_scratch_applies_to_child_and_is_reclaimed(tmp_path, monkeypatch, success):
    store = tmp_path / "含 空格"
    store.mkdir()
    parent = store.resolve()
    mark = store / "keep.txt"
    mark.write_text("prior", encoding="utf8")
    (tmp_path / "test.zip").touch()
    entered = []
    old = os.environ.get("TEMP")

    def pretend_unpack(path, spec, run):
        assert run.parent == parent and run != parent and not list(run.iterdir())
        (run / "replay.py").touch()
        return 1

    def pretend_run(argv, *, cwd, env, check):
        other = Path(env["TEMP"])
        assert check and cwd.parent == parent == other.parent and cwd != other
        assert other.is_dir() and env["TEMP"] == env["TMPDIR"] == env["TMP"]
        assert argv[-2:] == ["--case", "unmodified"]
        (other / "proof").touch()
        entered.append(True)
        if not success:
            raise RuntimeError("controlled replay failure")

    monkeypatch.setattr(player, "unpack", pretend_unpack)
    monkeypatch.setattr(player.subprocess, "run", pretend_run)
    config = dict(file="test.zip", expanded=1, commit="abc")
    if success:
        player.execute(tmp_path, config, work_dir=store, cases=["unmodified"])
    else:
        with pytest.raises(RuntimeError, match="controlled"):
            player.execute(tmp_path, config, work_dir=store, cases=["unmodified"])
    assert entered == [True] and list(store.iterdir()) == [mark]
    assert os.environ.get("TEMP") == old
    assert mark.read_text(encoding="utf8") == "prior"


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
