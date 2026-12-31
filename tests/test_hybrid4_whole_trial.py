"""A resumed CPU attempt reopens the same cold project and every prior receipt."""

from pathlib import Path

import pytest

from tools.hybrid4 import lab_io as io, whole_trial as whole


def _setup(tmp_path, monkeypatch):
    reference = tmp_path / "reference"
    reference.mkdir()
    io.freeze(reference / "closure.json", {"status": "test"}, False)
    source = ["example.sv"]
    monkeypatch.setattr(whole, "cases", lambda: [(whole.ROLE, source)])
    monkeypatch.setattr(whole.chip_cold, "describe", lambda n: dict(index=n, entry=source))
    seen = []

    def compile_case(path, index, **kwargs):
        path.mkdir()
        image = path / "die"
        image.mkdir()
        (image / "packaged").mkdir()
        for p in (image, image / "packaged"):
            io.freeze(p / "signoff.json", dict(role=p.name), False)
        io.freeze(path / "compile.json", dict(accepted="die"), False)
        seen.append("compile")

    def trial(home, image, tag):
        folder = home / (tag + "-01")
        folder.mkdir()
        data = dict(seed=9503 if tag == "rename" else None, hash_seed=87211,
                    mapping_size=247 if tag == "rename" else 0, status="PASS", differences=[],
                    original_signoff=whole.digest(image / "signoff.json"),
                    packaged=dict(original=whole.digest(image / "packaged/signoff.json")),
                    geometric=dict(blocks=12), candidate=dict(blocks=12))
        io.freeze(folder / "identity.json", data, False)
        seen.append(tag)

    monkeypatch.setattr(whole.chip_cold, "compile_case", compile_case)
    monkeypatch.setattr(whole, "_compiled", lambda home: home / "compile/die")
    monkeypatch.setattr(whole.family_campaign, "rename",
                        lambda home, img, entries, **kwargs: trial(home, img, "rename"))
    monkeypatch.setattr(whole, "_hash", lambda img, entries, home: trial(home, img, "hash"))
    return (tmp_path, tmp_path / "campaign", reference), seen


def test_resume_preserves_terminal_receipts_and_does_not_retry(tmp_path, monkeypatch):
    args, seen = _setup(tmp_path, monkeypatch)
    root = args[1]
    whole.run(*args, stop="compile")
    whole.run(*args, start="rename", stop="rename")
    whole.run(*args, start="hash", stop="hash")
    assert seen == ["compile", "rename", "hash"]
    assert {p.name for p in root.glob("rename-*")} == {"rename-01"}
    with pytest.raises(ValueError, match="already attempted"):
        whole.run(*args, start="hash", stop="hash")
    (root / "compile/compile.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="changed compile-complete"):
        whole.run(*args, start="release", stop="release")
    assert not (root / "java").exists()


def test_failed_second_seed_is_immutable_and_cannot_be_omitted(tmp_path, monkeypatch):
    args, seen = _setup(tmp_path, monkeypatch)
    root = args[1]

    def failed(*args, **kwargs):
        raise ValueError("layout moved")

    monkeypatch.setattr(whole, "_hash", failed)
    with pytest.raises(ValueError, match="layout moved"):
        whole.run(*args, stop="hash")
    record = root / "steps/hash-failed.json"
    first = record.read_bytes()
    with pytest.raises(ValueError, match="already attempted"):
        whole.run(*args, start="hash", stop="hash")
    with pytest.raises(ValueError, match="missing identity"):
        whole.run(*args, start="release", stop="release")
    assert record.read_bytes() == first and seen == ["compile", "rename"]
    assert not (root / "java").exists()


def test_benchmark_program_is_the_reference_firmware():
    assert (whole.ROOT / whole.FIRMWARE).samefile(whole.ENTRY.with_name("ram.S"))
    assert not Path(whole.FIRMWARE).is_absolute()
