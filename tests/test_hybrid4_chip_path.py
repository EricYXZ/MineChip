"""Small physical timing graphs for the diagnostic tool. No router or JVM."""

from types import SimpleNamespace

import pytest

from tools.hybrid4 import chip_path as paths


def _graph():
    q, a, b, out = (0, 1, 0), (1, 1, 0), (0, 1, 1), (1, 1, 1)
    points = (q, a, b, out)
    rows = {q: (), a: (q,), b: (q,), out: (a, b)}
    roles = {q: "register", a: "x", b: "x", out: "join"}
    return dict(
        e=SimpleNamespace(reg={"held": {"close_rt": 11}}),
        order=points,
        rows=rows,
        start={q: 0},
        states={q: ("source", {})},
        labels={p: (str(i), roles[p]) for i, p in enumerate(points)},
        role=roles,
        kind=dict.fromkeys(points, "repeater"),
        launch=7,
        insertion=6,
        cost=dict(zip(points, (8, 2, 2, 3))),
        ends=[("held", "D", out, 1), ("secondary", "master", a, 2)],
        reads=[("external", "out", out, 0)],
    )


def test_clock_budget_includes_physical_minimum_and_readout():
    assert paths.limits(700, 12) == dict(
        period_gt=700, feedback_rt=338, readout_rt=338, insertion_rt=169
    )
    assert paths.period(338, 169, 169, 12) == 700
    assert paths.period(338, 170, 169, 12) == 704
    assert paths.period(339, 124, 167, 12) == 704
    assert paths.period(320, 100, 170, 12) == 704
    assert paths.period(429, 225, 207, 12) == 888
    assert paths.period(530, 293, 211, 12) == 1084
    assert paths.period(343.5, 0, 169, 12) == 712
    with pytest.raises((ValueError, AssertionError, RuntimeError), match="invalid capture"):
        paths.limits(702, 12)


def test_tied_paths_preserve_unchosen_branches_and_physical_legs():
    ctx = _graph()
    q, a, b, out = ctx["order"]
    sta = paths._sta(ctx, ctx["cost"])
    row = sta["feedback"][0]
    assert row == (14, "held", "D", out, 1)
    assert sta["read"][0][0] == 13 and sta["hold_rt"] == 9
    assert paths._path(sta, row) == [q, b, out]
    ctx["rows"][out] = (b, a)
    assert paths._path(paths._sta(ctx, ctx["cost"]), row) == [q, b, out]
    groups = paths._corridors(ctx, sta, {"feedback": 12, "read": 100})
    assert groups["x"]["over_budget_sites"] == 2
    assert groups["register"]["individually_recoverable_long_links"] == 1
    view = paths._cone(ctx, sta, "feedback", 12)
    assert view["late"] == 1 and view["origins"] == [dict(name="source", paths=1)]
    longest = view["critical"]
    assert sum(g["rt"] for g in longest["groups"]) + longest["capture_rt"] == row[0]
    assert longest["geometry"]["horizontal_turnback_blocks"] == 0
    assert longest["slow_links"] == [dict(at=q, rt=8, kind="repeater", role="register")]


def test_recompute_shortcuts_without_adding_incompatible_savings():
    ctx = _graph()
    target = paths.limits(700, 12)
    baseline = paths._scenario(ctx, "original", target, 12)
    capped = paths._scenario(ctx, "long_cap", target, 12)
    half = paths._scenario(ctx, "long_cap_half_routes", target, 12)
    assert [s["feedback_rt"] for s in (baseline, capped, half)] == [14, 10, 7.5]
    assert [s["readout_rt"] for s in (baseline, capped, half)] == [19, 15, 12.5]
    assert paths._sta(ctx, ctx["cost"])["feedback"][0][0] == 14
    zeroed = paths._sta(ctx, dict.fromkeys(ctx["order"], 0))
    assert zeroed["master_violations"] == 1 and zeroed["hold_violations"] == 1
    with pytest.raises(ValueError, match="unknown delay scenario"):
        paths._scenario(ctx, "fabricated", target, 12)


def test_clock_native_floor_reconstructs_actual_arms_and_rejects_orphans():
    root, a, b, x, y = ((k, 0, 0) for k in range(5))
    e = SimpleNamespace(
        oscillator={"root": list(root)},
        reg={"a": {"gate": x}, "b": {"lock": y}},
        inputs_by_device={a: (root,), b: (root,), x: (a,), y: (b,)},
        delay={a: 4, b: 3, x: 1, y: 2},
        kind=lambda p: "repeater" if p in (a, b) else "other",
    )
    ctx = dict(e=e, w=SimpleNamespace(time={root: 4, a: 8, b: 7, x: 9, y: 9}), insertion=5)
    view = paths._clock(ctx, 2)
    assert view["arms"] == 2 and view["stems_over_target"] == 1
    assert view["distribution"] == [[2, 1], [3, 1]]
    assert view["limiting_arm"]["point"] == y
    e.inputs_by_device[y] = (a,)
    with pytest.raises((ValueError, AssertionError, RuntimeError), match="clock arm"):
        paths._clock(ctx, 2)


def test_downstream_cut_and_backtracking_distances():
    ctx = _graph()
    q, a, b, out = ctx["order"]
    ctx["rows"][q] = (out,)
    sta = paths._sta(ctx, ctx["cost"])
    assert paths._corridors(ctx, sta, {"feedback": 14, "read": 13})["join"] == {"sites": 1}
    assert paths._geometry([q, a, b, out])["horizontal_turnback_blocks"] == 2


def test_exact_route_fraction_rechecks_other_branches():
    ctx = _graph()

    def budget(limit):
        return dict(feedback_rt=limit, readout_rt=100, insertion_rt=6)

    one = paths._route_budget(ctx, budget(7))
    assert one["maximum_fraction"] == [2, 5]
    assert one["minimum_reduction_percent"] == 60
    switch = paths._route_budget(ctx, budget(6))
    assert switch["maximum_fraction"] == [0, 1]
    assert [c["sink"] for c in switch["constraints"]] == ["held", "secondary"]
    impossible = paths._route_budget(ctx, budget(5))
    assert not impossible["feasible"] and impossible["constraints"][-1]["fixed_rt"] == 6
