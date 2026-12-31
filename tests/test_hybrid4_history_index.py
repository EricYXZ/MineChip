"""Diagnostic records preserve attempted failures without publishing host inventories."""

from pathlib import Path

import pytest

from tools.hybrid4 import history_index as history
from tools.weave3_micro.meter import digest


def test_raw_logs_unchanged_and_sanitized_copy_is_bound(tmp_path):
    log = tmp_path / "logs"
    log.mkdir()
    source = log / "M1-screen.txt"
    source.write_text("REJECT D:\\Project\\MineChip\\a\nC:\\Users\\person\\Temp\\probe\n", encoding="utf8")
    internal = log / "M1-external-local-01.txt"
    internal.write_bytes(b"local load information")
    (log / "S3-deferred.txt").write_text("DEFER", encoding="utf8")
    original = digest(source)
    out = tmp_path / "frozen"
    result = history.collect(tmp_path, out, prefixes=["M1-"])
    assert result["status"] == "HISTORY" and len(result["transcripts"]) == 2
    assert result["transcripts"][source.name]["original_sha256"] == digest(source) == original
    assert result["transcripts"][internal.name]["original_sha256"] == digest(internal)
    assert not (out / "transcripts" / internal.name).exists()
    public = out / "transcripts" / source.name
    assert public.read_text(encoding="utf8") == "REJECT <workspace>\\a\n<profile>\\Temp\\probe\n"
    public.write_bytes(b"PASS")
    with pytest.raises(ValueError, match="changed transcript"):
        history.check(out)


def test_append_only_history_does_not_overwrite(tmp_path: Path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "M2-old.txt").write_text("旧试验", encoding="utf16")
    out = tmp_path / "copy"
    history.collect(tmp_path, out, prefixes=["M2-"])
    assert (out / "transcripts/M2-old.txt").read_text(encoding="utf8") == "旧试验"
    with pytest.raises(FileExistsError):
        history.collect(tmp_path, out, prefixes=["M2-"])
