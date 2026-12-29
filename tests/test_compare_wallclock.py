"""Wall-clock reporting keeps forecast, machine observations and old runs distinct."""

import json

import pytest

from minechip import compare
from rededa.synth import wallclock


def _build(
    folder, period, *, saved=True, published=False, observed=False, model="fixture-1", manual=False
):
    folder.mkdir()

    def write(name, value):
        (folder / name).write_text(json.dumps(value), encoding="utf8")

    top = "a_test"
    report = dict(
        top=top,
        core=dict(mapper="sample"),
        size=[2, 1, 1],
        blocks=2,
        period_gt=80,
        formal=dict(status="PROVED", rtl_sha256="testcase"),
        game=dict(status="PASS" if published else "NOT_RUN"),
    )
    if not manual:
        report["cts"] = dict(source=dict(period_gt=period))
    if saved:
        profile = {k: 10 for k in (*wallclock.BASE, *wallclock.WEIGHTS.values())}
        profile.update(model=model, base_ns_per_gt=500000)
        counts = {k: 1 for k in wallclock.WEIGHTS}
        counts.update(peak_per_gt=3, chunks=1, block_entities=0, neighbor_calls=11)
        report["wallclock"] = wallclock.estimate(counts, period, profile)
    write("report.json", report)
    write("layout.json", dict(top=top, blocks=[[0, 70, 0, "lever"], [1, 70, 0, "redstone_lamp"]]))
    write("closure.json", dict(status="CLOSED" if published else "LAYOUT_PROVED"))
    write("recipe.json", dict(top=top, physical={}))
    write("process.json", {})
    write("vectors.json", [])
    (folder / "input.sv").write_text("module a_test;endmodule")
    if observed:
        (folder / "reloaded_wallclock.csv").write_text(
            "gt,start_ns,tick_ns,mode,segment\n"
            + "".join(f"{i},{i * 2000000},1000000,vectors,0\n" for i in range(25)),
            encoding="utf8",
        )
    return folder


def test_distinct_rates_and_float_deltas(tmp_path, capsys):
    left = _build(tmp_path / "a", 200)
    right = _build(tmp_path / "b", 120, published=True, observed=True)
    data = compare.compare(left, right, matched=True)
    first, second = [data[key]["metrics"] for key in ("before", "after")]
    assert first["nominal_hz"] == 0.1 and first["measured_hz"] is None
    assert second["measured_tps"] == 500
    assert second["measured_hz"] == pytest.approx(500 / 120)
    assert second["estimated_hz"] != second["measured_hz"]
    assert data["delta"]["nominal_hz"] == pytest.approx(20 / 120 - 0.1)
    assert data["delta"]["measured_hz"] is None
    html = tmp_path / "comparison.html"
    assert compare.main([str(left), str(right), "--matched", "--html", str(html)]) == 0
    text = capsys.readouterr().out
    assert all(
        k in text
        for k in ("nominal_hz", "estimated_hz", "relative_cost", "measured_hz", "board_clock")
    )
    source = html.read_text(encoding="utf8")
    assert "墙钟频率" in source and "MineChipPixel" in source and "交换顺序" in source
    assert (
        "__COMPARISON__" not in source and "__FONT__" not in source and "__MC_BRAND__" not in source
    )
    assert compare.main([str(left), str(right), "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == data


def test_legacy_missing_evidence_and_different_models(tmp_path):
    old = _build(tmp_path / "old", 160, saved=False, published=True)
    run = _build(tmp_path / "new", 160, published=True)
    row = compare.compare(old, run)["before"]
    assert row["metrics"]["nominal_hz"] == 0.125
    assert row["metrics"]["measured_hz"] is None
    other = _build(tmp_path / "other", 160, model="unrelated")
    delta = compare.compare(other, run)["delta"]
    assert delta["relative_cost"] is None and delta["estimated_hz"] is None
    sample = _build(tmp_path / "sample", 80, manual=True)
    data = compare.compare(sample, run)
    assert data["before"]["wallclock"]["period_basis"] == "test_interval"
    assert data["before"]["metrics"]["board_period_gt"] is None
    assert data["delta"]["nominal_hz"] is None


def test_no_telemetry_substitution_or_html_injection(tmp_path):
    run = _build(
        tmp_path / "partial", 80, published=False, observed=True, model="</script><img src=x>"
    )
    data = compare.compare(run, run)
    assert data["before"]["metrics"]["measured_hz"] is None
    out = compare.render_html(data, tmp_path / "compare.html")
    page = out.read_text(encoding="utf8")
    assert "</script><img" not in page and r"\u003c/script\u003e" in page
    with pytest.raises(ValueError, match="HTML"):
        compare.render_html(data, run / "layout.json")
