"""A measured comparison must not import game activity into an offline build."""

import csv
import json
from pathlib import Path

import pytest

from tools import verify_improvements as suite


def baseline():
    with suite.BASELINE.open(encoding="utf8", newline="") as stream:
        return list(csv.DictReader(stream))


def test_committed_experiments_are_complete_and_matched(tmp_path):
    rows = baseline()
    assert [r["case"] for r in rows] == list(suite.recipes(tmp_path))
    assert len(rows) == 20
    assert sum(int(r["sample_count"]) * int(r["reloads"]) for r in rows) == 7700
    data = {r["case"]: r for r in rows}
    for r in rows:
        assert r["status"] == "CLOSED" and r["reloads"] == "2"
        assert int(r["volume"]) == int(r["width"]) * int(r["height"]) * int(r["depth"])
        assert int(r["peak_per_gt"]) <= int(r["java_changes"])
        for key in ("rtl_sha256", "placement_sha256", "test_plan_sha256", "physical_graph_sha256"):
            assert len(bytes.fromhex(r[key])) == 32
    for left, right in suite.PAIRS:
        a, b = data[left], data[right]
        assert a["rtl_sha256"] == b["rtl_sha256"]
        assert a["sample_count"] == b["sample_count"]
        assert a["placement_sha256"] != b["placement_sha256"]
        assert a["manual_wait_gt"] != b["manual_wait_gt"]


def test_compare_requires_entire_plan_but_allows_offline_readback():
    rows = baseline()
    for r in rows:
        r.update(
            status="LAYOUT_PROVED",
            reloads=0,
            java_changes=None,
            neighbor_calls=None,
            peak_per_gt=None,
        )
    suite.check_baseline(rows)
    for key in ("placement_sha256", "test_plan_sha256", "blocks", "delay_rt"):
        before = rows[0][key]
        rows[0][key] = "changed"
        with pytest.raises(ValueError, match=key):
            suite.check_baseline(rows)
        rows[0][key] = before


def test_verification_never_launches_game_and_rejects_existing_data(tmp_path, monkeypatch):
    monkeypatch.setattr(suite, "call", lambda args: pytest.fail(f"unexpected command {args}"))
    with pytest.raises(SystemExit):
        suite.main([str(tmp_path), "--verify", "--lab"])
    (tmp_path / "notes.txt").write_text("keep")
    with pytest.raises(ValueError, match="empty"):
        suite.build(tmp_path, False)
    assert (tmp_path / "notes.txt").read_text() == "keep"


def test_comparison_is_offline_and_escapes_module_names(tmp_path):
    rows = baseline()
    rows[0]["top"] = "</script><script>bad()</script>"
    suite.render(tmp_path, rows)
    doc = (tmp_path / "index.html").read_text(encoding="utf8")
    assert rows[0]["top"] not in doc and "data:font/woff2;base64," in doc
    assert "default-src 'none'" in doc and "__COMPARISON__" not in doc
    model = doc.split('id="data">', 1)[1].split("</script>", 1)[0]
    assert json.loads(model)["rows"][0]["top"] == rows[0]["top"]
    with pytest.raises(ValueError, match="another index"):
        suite.render(tmp_path, baseline())
    with pytest.raises(ValueError, match="order"):
        suite.render(Path(tmp_path), rows[::-1])
