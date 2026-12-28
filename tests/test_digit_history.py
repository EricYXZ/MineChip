"""Pure model, real fixture correspondence, and a mutation of a held read."""

import json
from pathlib import Path
import shutil
import pytest

from examples.macros import digit_check as digit

RELEASE = Path(__file__).resolve().parents[1] / "build" / "v2" / "digit_history"


def test_waveform_taps_and_before_write():
    assert [digit.encode(i) for i in range(10)] == [
        0x3F,
        0x06,
        0x5B,
        0x4F,
        0x66,
        0x6D,
        0x7D,
        0x07,
        0x7F,
        0x6F,
    ]
    for mode, depth in [(0, 0), (1, 3), (2, 8), (3, None)]:
        m = digit.Meter()
        words = [digit.encode(i % 10, (i // 10) % 2) for i in range(44)]
        for i in range(len(words)):
            q = m.snapshot
            m.advance(0, 1, mode)
            assert q == m.snapshot
            observed = m.advance(0, 0, mode)
            expected = 0 if depth is None or i < depth else words[i - depth]
            assert observed == expected
        prev = m.words[:]
        assert m.advance(1, 1, mode) == 0
        assert m.words == prev and m.snapshot.endswith("0" * 16)


def test_minechip_physical_masks():
    lib = RELEASE.parents[1] / "memory-pdk"
    rows = (lib / "rom_digit_segments/image.hex").read_text().splitlines()
    assert [int(v, 16) for v in rows] == [digit.encode(i) for i in range(10)]


@pytest.mark.skipif(
    not (RELEASE / "closure.json").is_file(), reason="requires the signed world kit"
)
def test_full_world_and_cold_flip(tmp_path):
    result = digit.audit(RELEASE)
    assert result["placed"] == result["reloaded"] and result["placed"]["samples"] == 194
    assert result["cold"] == {"samples": 34, "ones": 43}
    assert result["automatic"]["hex"][15] == "ED"
    key = json.loads((RELEASE / "report.json").read_bytes())["game"]["lab"]
    for file in (
        "layout.json",
        "closure.json",
        "library.json",
        "report.json",
        "placed.csv",
        "reloaded.csv",
        "placed_states.csv",
        "reloaded_states.csv",
        "run-trace.csv",
        f"cold/{key}/retained.csv",
        f"cold/{key}/retained_states.csv",
    ):
        out = tmp_path / file
        out.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(RELEASE / file, out)
    state = tmp_path / f"cold/{key}/retained_states.csv"
    text = state.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    cells = lines[1].split(",")
    k = lines[0].split(",").index("observed_q")
    cells[k] = str(1 - int(cells[k][0])) + cells[k][1:]
    lines[1] = ",".join(cells)
    state.write_text("\n".join(lines) + "\n", encoding="utf8")
    with pytest.raises(ValueError, match="state mismatch"):
        digit.audit(tmp_path)
