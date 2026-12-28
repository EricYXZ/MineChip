"""Sampling and publication rules for the real Java framebuffer decks."""

import json
from pathlib import Path
import shutil

import pytest

from benchmarks.studio import photograph
from rededa import studio


def test_choice_uses_low_clock_and_full_lamp_word():
    samples = [["00", "0000"], ["10", "1010"], ["00", "0101"], ["01", "1111"]]
    assert photograph.choose(samples, 0) == 3
    assert photograph.choose(samples, 0, 15) == 4
    assert photograph.choose(samples, 0, 10) == 3
    assert photograph.choose(samples, None) == 2
    with pytest.raises(ValueError):
        photograph.choose(samples[:2], 0)


def test_frame_reads_certified_vector_and_rejects_changed_source(tmp_path):
    frame = dict(sample=2, observed="101", observed_q="01", inputs="10")
    manifest = dict(status={"status": "PASS"}, archive_sha256="a" * 64, replay=frame)
    text = "in 0 0 0\ntest 00 000 00\ntest 10 101 01\n"
    (tmp_path / "test.txt").write_text(text, encoding="utf8")

    def check(sha="a" * 64):
        (tmp_path / "photo-capture.json").write_text(json.dumps(manifest))
        return studio.photo_frame(tmp_path, sha)

    assert check() == {"sample": 2, "bits": "101", "inputs": "10"}
    assert check("b" * 64) is None
    for k, v in (
        ("sample", True),
        ("sample", 0),
        ("sample", 1),
        ("sample", 3),
        ("inputs", "11"),
        ("observed", "100"),
        ("observed_q", "10"),
    ):
        manifest["replay"] = {**frame, k: v}
        assert check() is None
    manifest["replay"] = frame
    manifest["status"]["status"] = "FAILED"
    assert check() is None
    manifest["status"]["status"] = "PASS"
    (tmp_path / "test.txt").write_text(text.replace("101 01", "101"), encoding="utf8")
    assert check() is None
    manifest["replay"] = {**frame, "observed_q": ""}
    assert check()["bits"] == "101"


def fixture_deck(directory):
    directory.mkdir()
    for name in ("overview.png", "iso.png", "photo-views.json", "photo-capture.json"):
        (directory / name).write_bytes(name.encode())
    return {"views": [{"name": "overview"}, {"name": "iso"}]}


def test_publication_is_resumable_without_replacing_existing_photos(tmp_path):
    dest, source = tmp_path / "dest", tmp_path / "source"
    views = fixture_deck(source)
    dest.mkdir()
    unrelated = dest / "notes.txt"
    unrelated.write_bytes(b"already here")
    photo = dest / "iso.png"
    photo.write_bytes(b"earlier session")
    with pytest.raises(ValueError, match="already exists"):
        photograph.publish(source, dest, views)
    assert photo.read_bytes() == b"earlier session"
    assert not (dest / "overview.png").exists()
    assert not (dest / "photo-capture.json").exists()
    photo.unlink()
    photograph.publish(source, dest, views)
    photograph.publish(source, dest, views)
    assert all((dest / n.name).read_bytes() == n.read_bytes() for n in source.iterdir())
    assert unrelated.read_bytes() == b"already here"


def test_partial_write_is_rolled_back_without_touching_preexisting_files(
    tmp_path, monkeypatch
):
    dest, source = tmp_path / "dest", tmp_path / "source"
    views = fixture_deck(source)
    dest.mkdir()
    shutil.copyfile(source / "overview.png", dest / "overview.png")
    real = shutil.copyfileobj

    def interrupted(incoming, output):
        if Path(output.name).name == "photo-capture.json":
            output.write(b"partial")
            raise OSError("no space")
        real(incoming, output)

    monkeypatch.setattr(shutil, "copyfileobj", interrupted)
    with pytest.raises(OSError, match="no space"):
        photograph.publish(source, dest, views)
    assert [n.name for n in dest.iterdir()] == ["overview.png"]
    assert (dest / "overview.png").read_bytes() == (
        source / "overview.png"
    ).read_bytes()
