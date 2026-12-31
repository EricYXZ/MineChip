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


def test_cli_exit_retains_immutable_failure_step(tmp_path, monkeypatch):
    args, _ = _setup(tmp_path, monkeypatch)

    def stop(*args):
        raise SystemExit(7)

    monkeypatch.setattr(whole, "_hash", stop)
    with pytest.raises(SystemExit):
        whole.run(*args, stop="hash")
    row = io.read(args[1] / "steps/hash-failed.json")
    assert row["kind"] == "SystemExit" and row["reason"] == "7"
    assert not (args[1] / "steps/hash-complete.json").exists()


def test_blind_interruption_between_boards_replays_only_the_existing_one(tmp_path, monkeypatch):
    boards = {key: tmp_path / key for key in ("bare", "packaged")}
    for key, source in boards.items():
        source.mkdir()
        io.freeze(source / "signoff.json", {"kind": key}, False)
    done = tmp_path / "blind-bare"
    done.mkdir()
    io.freeze(done / "result.json", {"status": "PASS"}, False)
    launches = []

    def run(path, **kwargs):
        key = path.name.removeprefix("blind-")
        launches.append((key, kwargs.get("replay", False)))
        if key == "bare":
            assert kwargs == {"replay": True}
        else:
            assert kwargs["project"] == boards[key]
        return dict(status="PASS", edges=40, selected="attempt-01",
                    input_sha256=whole.digest(whole.ROOT / whole.FIRMWARE),
                    signoff_sha256=whole.digest(boards[key] / "signoff.json"))

    monkeypatch.setattr(whole.chip_blind, "run", run)
    whole._blind(tmp_path, boards)
    assert launches == [("bare", True), ("packaged", False)]
    io.freeze(done / "failed.json", {"status": "FAILED"}, False)
    with pytest.raises(ValueError, match="unfinished blind"):
        whole._blind(tmp_path, boards)
