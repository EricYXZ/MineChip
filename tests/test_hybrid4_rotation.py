"""A day boundary inside a single client launch must preserve both log parts."""

import gzip
import json

import pytest

from tools.hybrid4 import lab_io as io


def test_midnight_in_one_jvm_preserves_order_and_rejects_spliced_launches(tmp_path):
    logs, receipt = tmp_path / "game/logs", tmp_path / "raw"
    logs.mkdir(parents=True)
    receipt.mkdir()
    start = "[23:59:12] [main/INFO]: Loading Minecraft 26.4 with Fabric Loader 0.20.1\n"
    end = ("[00:00:01] [Server thread/INFO]: Stopping server\n"
           "[00:00:02] [Server thread/INFO]: Saving chunks for level 'Demo'/minecraft:overworld\n")
    (logs / "2026-12-31-1.log.gz").write_bytes(gzip.compress((start + "private string\n").encode()))
    current = logs / "latest.log"
    current.write_text(end, encoding="utf8")
    hashes = io._collect(logs.parent, receipt)
    assert io.lifecycle(receipt, hashes["latest.log"]) == (start + end).splitlines()
    assert "private string" not in (receipt / "lifecycle.txt").read_text()
    with pytest.raises(ValueError, match="final JVM"):
        io.lifecycle(receipt, "0" * 64)
    segments = io.read(receipt / "rotation.json")
    (receipt / "rotation.json").write_text(json.dumps([segments[0], *segments]), encoding="utf8")
    with pytest.raises(ValueError, match="unordered or repeated"):
        io.lifecycle(receipt, hashes["latest.log"])
    (receipt / "rotation.json").write_text(json.dumps(segments), encoding="utf8")
    (receipt / "lifecycle.txt").write_text(end, encoding="utf8")
    with pytest.raises(ValueError, match="changed rotated"):
        io.lifecycle(receipt, hashes["latest.log"])
