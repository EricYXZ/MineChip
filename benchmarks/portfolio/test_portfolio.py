"""Subgroup attribution and physical winner checks. No placement search."""

from __future__ import annotations

import copy

import pytest

from benchmarks.portfolio import audit, run
from rededa import fabric, optimize


def _fixture():
    c = fabric.Circuit(
        {"a": 2}, {}, None, gates={3: fabric.Gate((2,), True)}, outputs={"y": 3}
    )
    opt = optimize.Options(mapper="portfolio")
    rows = []
    for topology, grid in audit._sites(fabric.plan(c, True), opt):
        rows.append(
            {
                "mapper": "select-guard",
                "schedule": "late",
                "topology": topology,
                "grid": grid,
                "gates": 1,
                "seed": 17,
                "score": 10 + len(rows),
                "size": [2, 1, 2],
                "volume": 4,
                "area": 4,
                "active": 2,
                "delay_rt": 2,
                "blocks": 3,
                "stages": 1,
            }
        )
    return c, opt, rows


def test_dedup_does_not_hide_an_abc_candidate():
    c, opt, rows = _fixture()
    circuits = {"select-guard": c, "abc-simple-factor": copy.deepcopy(c)}
    plans = audit.plan_table(circuits, rows, opt)
    # All four schedules have the same sites. All recorded physical rows
    # belong to the native first visitor of that schedule.
    assert len(plans) == 4 and all(p["owner_plan"] == 0 for p in plans)
    for name in audit.GROUPS:
        group = audit.group_stats(name, plans, rows, [100] * len(rows))
        assert group["unique"] == len(rows)
        assert group["winner"]["point"] == 0
        assert group["eligible_ns"] == 100 * len(rows)
        assert group["winner"]["producer"] == "select-guard"
        if name == "standard-abc":
            assert group["winner"]["recipe"] == "abc-simple-factor"
            assert group["from_other_groups"] == len(rows)
        if name == "portfolio":
            assert group["nominal"] == 4 * len(rows)


def test_overlapping_plan_with_a_different_driver_is_rejected():
    c, opt, rows = _fixture()
    alias = copy.deepcopy(c)
    alias.outputs["y"] = 2
    # Same scheduled rows can expose a different output in a two-terminal design.
    c.outputs["pass"] = 2
    alias.outputs["pass"] = 3
    with pytest.raises(ValueError, match="physical boundary"):
        audit.plan_table({"select-guard": c, "abc-simple-factor": alias}, rows, opt)


def test_rejected_physical_points_cannot_win():
    c, opt, rows = _fixture()
    plans = audit.plan_table({"select-guard": c}, rows, opt)
    rows[0].pop("score")
    rows[0]["rejected"] = "synthetic conflict"
    stat = audit.group_stats("native", plans, rows, [1] * len(rows))
    assert stat["winner"]["point"] == 1 and stat["rejected"] == 1


def test_production_archive_proofs_and_family_coverage():
    result = run.verify()
    assert result["distinct_winners"] >= 9
    groups = result["groups"]
    assert groups["standard-abc"]["recipes"] == 7 * 9
    assert groups["portfolio"]["recipes"] == groups["native"]["recipes"] + 9 * 9
    assert all(
        g["legal"] + g["rejected"] == g["unique"] <= g["nominal"]
        for g in groups.values()
    )
    for comparison in result["comparisons"].values():
        assert comparison["losses"] == 0
        assert comparison["wins"] + comparison["ties"] == 9
