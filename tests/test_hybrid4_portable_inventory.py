"""The top-level handoff can be checked using only its isolated runtime."""

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tools.hybrid4 import delivery_set, portable_inventory as verify


def _sample(root):
    root.mkdir()
    files = {}
    for name in (
        "index.html", "acceptance.json", "acceptance.csv", "replay/catalog.json",
        "replay/Replay.cmd", "replay/Check.cmd", "products/两版实物.zip",
        "source/docs/weave4-picorv32-comparison.md", "source/nested/data.bin",
        "verify-delivery.py", "CheckAll.cmd",
    ):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name == "verify-delivery.py":
            shutil.copyfile(verify.__file__, path)
        elif name == "CheckAll.cmd":
            path.write_bytes(delivery_set.CHECK)
        else:
            path.write_bytes(name.encode("utf8"))
        files[name.casefold()] = dict(name=name, bytes=path.stat().st_size,
                                     sha256=sha256(path.read_bytes()).hexdigest())
    meta = dict(format=delivery_set.FORMAT, gates=dict(commit="f"*40), files=files,
                products=[dict(name="两版实物.zip", sha256=files["products/两版实物.zip"]["sha256"])])
    return _write(root, meta), meta


def _write(root, meta):
    payload = json.dumps(meta, ensure_ascii=False).encode()
    (root / "inventory.json").write_bytes(payload)
    return sha256(payload).hexdigest()


def test_reader_works_after_relocation_and_in_an_isolated_interpreter(tmp_path):
    root = tmp_path / "离线 recheck"
    stamp, sample = _sample(root)
    # Empty scratch folders and the user's own notes are outside the receipt.
    (root / "笔记.txt").write_text("unchanged", encoding="utf8")
    result = verify.check(root, expected=stamp)
    assert result["files"] == len(sample["files"])
    assert result["bytes"] == sum(x["bytes"] for x in sample["files"].values())
    args = [sys.executable, "-I", "-B", "-X", "utf8", str(root / "verify-delivery.py"),
            "--inventory-sha256", stamp]
    done = subprocess.run(args, cwd=tmp_path, capture_output=True)
    assert done.returncode == 0 and stamp.encode() in done.stdout
    original = (root / "products/两版实物.zip").read_bytes()
    (root / "products/两版实物.zip").write_bytes(b"?" * len(original))
    bad = subprocess.run(args, cwd=tmp_path, capture_output=True)
    assert bad.returncode == 1 and b"changed file" in bad.stderr
    assert (root / "笔记.txt").read_text(encoding="utf8") == "unchanged"


@pytest.mark.parametrize("fault", ("hash", "drop", "product", "length", "case", "double"))
def test_forged_substitution_or_incomplete_copy_is_refused(tmp_path, fault):
    root = tmp_path / "unpacked"
    stamp, meta = _sample(root)
    if fault == "hash":
        with pytest.raises(ValueError, match="different inventory"):
            verify.check(root, expected="0"*64)
        return
    if fault == "drop":
        del meta["files"]["index.html"]
    if fault == "product":
        meta["products"][0]["sha256"] = "a"*64
    if fault == "length":
        (root / "replay/Replay.cmd").write_bytes(b"")
    if fault == "case":
        meta["files"]["INDEX.HTML"] = meta["files"]["index.html"]
    _write(root, meta)
    if fault == "double":
        path = root / "inventory.json"
        path.write_bytes(b'{"format":"invalid",' + path.read_bytes()[1:])
    with pytest.raises(ValueError):
        verify.check(root)


@pytest.mark.parametrize("name", ("../log", "C:/a", "//domain/share", "src\\rom", "data:alt",
                                  "AUX.json", "nested/COM8.bin", "doc./name", "file/./note"))
def test_verifier_cannot_open_unrelated_files(tmp_path, name):
    with pytest.raises(ValueError, match="invalid inventory path"):
        verify._plain(tmp_path, name)


def test_directory_redirect_is_refused_even_if_its_bytes_match(tmp_path):
    root = tmp_path / "kit"
    stamp, _ = _sample(root)
    original = root / "source/nested"
    moved = tmp_path / "moved"
    original.rename(moved)
    try:
        original.symlink_to(moved, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlink creation not available")
    with pytest.raises(ValueError, match="redirected"):
        verify.check(root, expected=stamp)


def test_formal_handoff_requires_all_designs_before_loading_runtime(tmp_path, monkeypatch):
    home = tmp_path / "runtime"
    home.mkdir()
    (home / "catalog.json").write_text("{}", encoding="utf8")
    missing = {"acceptance": {"complete_evidence": False, "disposition": "REDESIGN"}}
    monkeypatch.setattr(delivery_set.review_book, "books", lambda *a, **kw: missing)
    target = tmp_path / "release.zip"
    with pytest.raises(ValueError, match="incomplete evidence"):
        delivery_set.issue(home, Path(tmp_path) / "products", target)
    assert not target.exists()
