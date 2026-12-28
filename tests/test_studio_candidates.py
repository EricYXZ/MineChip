"""Comparison is read-only exploration. Never present another layout as signed."""

from copy import deepcopy
import json
from rededa import studio
import pytest


def project():
    w = dict(selected=True, mapper="refine-2", topology="grid", size=[12,10,20],
             area=240, volume=2400, delay_rt=64, active=105, blocks=141,
             score=92.75, pareto=True, return_path="mixed")
    r = {k: w[k] for k in ("area", "volume", "size", "blocks", "delay_rt")}
    r.update(core=deepcopy(w), objective="compact")
    return r, [dict(rejected="private compiler message /unsafe/"),
               dict(w, delay_rt=80, score=104.5, selected=False, notes="/unsafe/"),
               w]


def read(tmp_path, report, rows):
    (tmp_path / "candidates.json").write_text(json.dumps(rows))
    return studio.search_summary(tmp_path, report)


def test_bounded_comparison_and_no_diagnostics(tmp_path):
    report, rows = project()
    got = read(tmp_path, report, rows)
    assert got["attempted"] == 3 and got["rejected"] == 1
    assert [r["id"] for r in got["rows"]] == [2, 3]
    assert [r["selected"] for r in got["rows"]] == [False, True]
    assert got["rows"][1]["return_path"] == "mixed"
    assert "unsafe" not in json.dumps(got)
    assert read(tmp_path, report, rows[2:]) is None
    assert read(tmp_path, report, rows * 900) is None


@pytest.mark.parametrize("bad", [
    dict(score=float("nan")), dict(selected=True), dict(area=242), dict(size=[1,1,True]),
    dict(volume=3), dict(mapper="../../base"), dict(delay_rt=-1), dict(active=2**53),
    dict(return_path="<script>"), dict(blocks=False), dict(channels=[]),
])
def test_invalid_candidate_suppresses_widget(tmp_path, bad):
    report, rows = project()
    rows[1].update(bad)
    assert read(tmp_path, report, rows) is None


def test_only_actual_winner_can_be_used(tmp_path):
    report, rows = project()
    assert read(tmp_path, dict(report, blocks=500), rows) is None
    assert read(tmp_path, dict(report, core=rows[1]), rows) is None
    rows[2]["selected"] = False
    assert read(tmp_path, report, rows) is None
