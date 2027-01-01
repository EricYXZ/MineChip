"""Cross-batch rates cannot stand in for the same-host crossover."""

from copy import deepcopy

import pytest

from tools.hybrid4 import generation_table as chart
from tools.hybrid4.published_cpu import REPORT


def _case():
    report = REPORT.read_bytes()
    header, rows = chart._matrix(report)
    a = chart._published(header, rows, 4)
    a.update(hz=2.30011, calls_per_cycle=521769.65833)
    b = dict(chunks=147, blocks=596329, volume=11702952, period_gt=1084,
             calls_per_cycle=531234.0099, hz=1.505981201)
    bare = dict(size=[191, 296, 207], forwarding_fraction=182968/199347)
    measure = dict(section_balance=.8105662, protrusion_ratio=0)
    trials = dict(reference={"metrics": {"A": a, "B": b}}, finished={}, packaging={})
    current = dict(role="full", trials=trials, devices={"bare": bare}, geometry={"bare": measure})
    cells = ["147", "596,329", "191 × 296 × 207", "11,702,952", "1,084", "531,234.01",
             "1.505981", "91.78%", "81.0566%", "0%"]
    for row, value in zip(rows, cells, strict=True):
        row[5] = value
    data = [header, ["---"]*7, *rows]
    return "".join("| " + " | ".join(r) + " |\n" for r in data).encode(), current


def test_historical_and_live_control_rates_remain_distinct():
    source, board = _case()
    table = chart.read(source, board, final=True)
    prior = table["previous"]
    assert [r["blocks"] for r in prior] == [2610171, 1599059, 716419, 545726]
    assert prior[0]["calls_per_cycle"] is None and prior[1]["section_balance"] is None
    assert prior[3]["hz"] == 5.277672 and board["trials"]["reference"]["metrics"]["A"]["hz"] != 5.277672
    assert prior[3]["forwarding_fraction"] == pytest.approx(.9172)
    assert all(0 < r["period_gt"] for r in prior)


@pytest.mark.parametrize("text,replacement", [
    ("1.505981", "1.605981"), ("1.505981", "1.5"), ("531,234.01", "…"),
    ("91.78%", "84.86%"), ("81.0566%", "81.1669%"), ("640 × 155 × 605", "640 × 150 × 605"),
    ("11,702,952", "11,702,951"), ("545,726", "545,727"), ("147", "148")
])
def test_stale_or_mixed_scopes_do_not_pass_final_review(text, replacement):
    source, board = _case()
    assert source.count(text.encode()) == 1
    with pytest.raises(ValueError):
        chart.read(source.replace(text.encode(), replacement.encode()), board, final=True)


def test_three_comparisons_and_actual_signed_baseline_are_required():
    source, board = _case()
    missing = deepcopy(board)
    del missing["trials"]["packaging"]
    with pytest.raises(ValueError):
        chart.read(source, missing)
    board["trials"]["reference"]["metrics"]["A"]["calls_per_cycle"] += 2
    with pytest.raises(ValueError):
        chart.read(source, board)


def _summary():
    """A public summary identifies exact unrounded observations and discarded groups."""
    from tools.hybrid4.published_cpu import FORMAT

    chips = [dict(signoff_sha256=k*64, chunks=99, status="CLOSED") for k in "abc"]
    attempts = [dict(id="ABBA-001", valid=False), dict(id="ABBA-002", valid=True),
                dict(id="BAAB-001", valid=True)]
    trials, comparisons = {}, {}
    for key in ("reference", "packaging", "finished"):
        values = dict(metrics={"B": {"hz": 1.23000403}}, status="REDESIGN", gates={"target": False})
        trials[key] = dict(values, attempts=attempts)
        comparisons[key] = dict(values, attempts=["ABBA-001", "ABBA-002", "BAAB-001"],
                                scored=["ABBA-002", "BAAB-001"])
    row = dict(identifiers=247, repeat=99, trials=deepcopy(trials))
    result = dict(format=FORMAT, base=chart.io.BASE, hash_seeds=[100, 99], blind=[40, 40],
                  clock_edges=240, boards=[k*64 for k in "abc"], loaded=[99]*3,
                  closure=["CLOSED"]*3, identifiers=247, comparisons=comparisons)
    return {"result": result}, row, chips


@pytest.mark.parametrize("fault", ["baseline", "bare", "package", "seed", "hz", "attempt", "verdict", "gate"])
def test_current_batch_requires_all_signatures_and_the_exact_measurement(fault):
    summary, row, chips = _summary()
    assert chart.matches(summary, row, chips)
    if fault in ("baseline", "bare", "package"):
        chips[("baseline", "bare", "package").index(fault)]["signoff_sha256"] = "8"*64
    if fault == "seed":
        row["repeat"] = 100
    if fault == "hz":
        row["trials"]["finished"]["metrics"]["B"]["hz"] += 1e-8
    if fault == "attempt":
        row["trials"]["packaging"]["attempts"].pop(0)
    if fault == "verdict":
        row["trials"]["reference"]["status"] = "PASS"
    if fault == "gate":
        row["trials"]["reference"]["gates"]["target"] = 0
    assert not chart.matches(summary, row, chips)


@pytest.mark.parametrize("field,value", [("blind", [40]), ("clock_edges", 120), ("hash_seeds", [99, 99])])
def test_incomplete_publication_cannot_designate_current_hardware(field, value):
    summary, row, chips = _summary()
    summary["result"][field] = value
    with pytest.raises(ValueError, match="qualification"):
        chart.matches(summary, row, chips)
