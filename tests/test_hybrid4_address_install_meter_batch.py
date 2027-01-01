"""Offline crossover binding, real update ordering and retained rejection cases."""

from copy import deepcopy
from pathlib import Path

import pytest

from rededa.verify import ticks
from tools.hybrid4 import address_install_meter_batch as batch
from tools.hybrid4.bank_guard_study import _file, _json


def _engine(reverse):
    points = [(i, -9, 17) for i in range(5)]
    devices = {
        points[0]: ticks.Device("source"),
        points[1]: ticks.Device("repeater", (points[0],)),
        points[2]: ticks.Device("repeater", (points[0],)),
        points[3]: ticks.Device("repeater", (points[0],), (points[1],)),
        points[4]: ticks.Device("torch", (points[1],), initial=15),
    }
    if reverse:
        devices = dict(reversed(tuple(devices.items())))
    return ticks.Network(devices)


def test_fanout_witness_reads_real_side_and_rear_arcs_in_each_order():
    first, second = (_engine(v) for v in (False, True))
    a, b = batch._capture_order(first, False), batch._capture_order(second, True)
    assert a["arcs"] == 5 and a["branching_sources"] == 2 and a["largest_fanout"] == 3
    assert a["actual_sha256"] == b["reversed_sha256"]
    assert a["reversed_sha256"] == b["actual_sha256"]
    assert all(first.fanout[q] == second.fanout[q][::-1] for q in first.fanout)
    with pytest.raises(ValueError, match="real update order"):
        batch._capture_order(first, True)


def _source():
    return dict(
        installed_sha256="f" * 64, launch_sha256="e" * 64,
        states=4, edges=3, period_gt=120, controlled_bits=2,
        trace_sha256=batch._digest([["0001", "1"], ["1011", "0"], ["0100", "0"]]),
    )


def _record(case):
    binding = _source()
    n = binding["edges"]
    counts = dict(q=8, sense=6, suppress=8, address=4, output=6)
    excess = dict.fromkeys(counts, 0)
    if case.variant == "base":
        excess["suppress"] = 4
        counts["suppress"] += 4
    return dict(
        format="minechip/address-install-meter-1", status="SCREENED", variant=case.variant,
        launch_sha256=binding["launch_sha256"], installed_sha256=binding["installed_sha256"],
        measurement=dict(
            scope=batch.SCOPE, states=binding["states"], edges=n, reverse=case.reverse,
            trace_sha256=binding["trace_sha256"], changes=counts, extra_edges=excess,
            period_gt=binding["period_gt"], root_gt=6,
            openings=12, closings=12, write_data_edges=24,
            control_edges=2*n*binding["controlled_bits"] if case.variant == "guarded" else 0,
            measured=dict(
                profile_gt=(n+1)*binding["period_gt"], cycles=n, clock_edges=n,
                input_changes=2.0, state_changes=32, peak_per_gt=11,
                neighbor_calls={"base": 270, "returns": 257, "guarded": 261}[case.variant],
            ),
        ),
    )


def _group():
    records = {c.key: _record(c) for c in batch.CASES}
    orders = {c.key: batch._capture_order(_engine(c.reverse), c.reverse) for c in batch.CASES}
    return records, orders


def test_negative_cost_on_one_order_cannot_be_hidden_by_a_mean():
    data, order = _group()
    result = batch._summary(_source(), data, order)
    assert result["status"] == "SCREENED" and result["verdict"] == "DEFER"
    assert [d["returns_minus_base"] for d in result["differences"]] == [-13, -13]
    assert [d["guarded_minus_returns"] for d in result["differences"]] == [4, 4]
    data["guarded-reverse"]["measurement"]["measured"]["neighbor_calls"] = 271
    rejected = batch._summary(_source(), data, order)
    assert rejected["status"] == "REJECT"
    data["guarded-reverse"]["measurement"]["measured"]["neighbor_calls"] = 261
    data["guarded-forward"]["measurement"]["extra_edges"]["output"] = 2
    data["guarded-forward"]["measurement"]["changes"]["output"] += 2
    data["guarded-forward"]["status"] = "REJECT"
    assert batch._summary(_source(), data, order)["status"] == "REJECT"


@pytest.mark.parametrize("fault", [
    "missing", "wrong_order", "short", "status", "unanchored", "counts", "phase",
    "inconsistent_write", "trace", "missing_mask", "duplicate_order", "omitted_clock",
])
def test_incomplete_or_forged_projection_is_not_a_full_step_crossover(fault):
    rows, order = _group()
    sample = rows["guarded-reverse"]
    m = sample["measurement"]
    if fault == "missing":
        del rows["base-forward"]
    elif fault == "wrong_order":
        m["reverse"] = False
    elif fault == "short":
        for row in rows.values():
            row["measurement"].update(edges=2)
            row["measurement"]["measured"].update(cycles=2, clock_edges=2, profile_gt=360)
    elif fault == "status":
        sample["status"] = "REJECT"
    elif fault == "unanchored":
        sample["installed_sha256"] = "0" * 64
    elif fault == "counts":
        m["extra_edges"]["output"] = 3
    elif fault == "phase":
        m["control_edges"] -= 2
    elif fault == "inconsistent_write":
        m["openings"] = m["closings"] = 10
    elif fault == "trace":
        for row in rows.values():
            row["measurement"]["trace_sha256"] = "a" * 64
    elif fault == "missing_mask":
        del m["extra_edges"]["suppress"]
    elif fault == "duplicate_order":
        order["base-reverse"] = deepcopy(order["base-forward"])
    elif fault == "omitted_clock":
        m["measured"]["clock_edges"] -= 1
    with pytest.raises(ValueError):
        batch._summary(_source(), rows, order)


def test_snapshot_has_one_full_workload_and_never_edits_old_receipts(monkeypatch, tmp_path):
    project, fast, installed = (tmp_path / name for name in ("project", "fast", "installed"))
    folder = tmp_path / "trial"
    old = {}
    calls = []
    for c in batch.CASES:
        if c.key in batch.REUSED:
            p = tmp_path / (c.key + ".json")
            _file(p, _record(c), False)
            old[c.variant] = p
    originals = {k: p.read_bytes() for k, p in old.items()}

    def exercise(project, fast, installed, path, case, *, replay):
        calls.append((case.key, replay))
        row = _record(case)
        _file(Path(path), row, replay)
        return row, batch._capture_order(_engine(case.reverse), case.reverse)

    monkeypatch.setattr(batch, "_binding", lambda *args: _source())
    monkeypatch.setattr(batch, "_measure", exercise)
    inputs = dict(base_forward=old["base"], guarded_forward=old["guarded"])
    recorded = batch.run(project, fast, installed, folder, **inputs)
    assert recorded["status"] == "RECORDED" and recorded["files"] == 14
    assert [key for key, read in calls if read] == list(batch.REUSED)
    assert originals == {k: p.read_bytes() for k, p in old.items()}
    with pytest.raises(FileExistsError):
        batch.run(project, fast, installed, folder, **inputs)
    calls.clear()
    for p in old.values():
        p.unlink()
    result = batch.replay(project, fast, installed, folder, expected_sha256=recorded["evidence_sha256"])
    assert result["status"] == "REPLAYED" and len(calls) == 6 and all(read for _, read in calls)
    marker = folder / "returns-reverse-fanout.json"
    marker.write_bytes(_json({}))
    with pytest.raises(ValueError, match="changed STEP"):
        batch.replay(project, fast, installed, folder, expected_sha256=recorded["evidence_sha256"])


def test_prior_smoke_trial_is_retained_as_a_rejection(monkeypatch, tmp_path):
    old = tmp_path / "smoke.json"
    row = _record(batch.CASES[0])
    row["measurement"]["edges"] = 2
    original = _file(old, row, False)
    monkeypatch.setattr(batch, "_binding", lambda *args: _source())
    with pytest.raises(ValueError, match="incomplete STEP"):
        batch.run(tmp_path / "p", tmp_path / "f", tmp_path / "i", tmp_path / "trial",
                  base_forward=old, guarded_forward=old)
    assert batch._hash(old) == original
    failure = batch._read(tmp_path / "trial/failed.json")
    assert failure["stage"] == "base-forward" and failure["status"] == "FAILED"


@pytest.mark.parametrize("fault", ["clean", "ordinal", "bit", "alias", "source"])
def test_true_sources_are_bound_to_the_serialized_q_trace_even_after_rehashing(tmp_path, fault):
    project, fast, installed = (tmp_path / name for name in ("project", "fast", "installed"))
    for folder in (project, fast, installed):
        folder.mkdir()
    layout_hash = _file(project / "layout.json", {"blocks": []}, False)
    plan = [dict(q=bits, out=bits[-1]) for bits in ("100", "001", "010", "011")]
    clock = dict(registers=[dict(name=k) for k in ("x", "y", "z")], period_gt=40, expected=plan)
    osc_hash = _file(project / "osc.json", clock, False)
    common = dict(
        osc_sha256=osc_hash, pins=[[0, 0, 1]], period_gt=40,
        selected_indices=[2, 0], observations=["01", "10", "00", "10"],
        sources=[[[1, 0, 4], "z", 1, 0, 0], [[1, 0, 5], "x", 1, 0, 0]],
    )
    if fault == "ordinal":
        common["selected_indices"] = [0, 2]
    elif fault == "bit":
        common["observations"][1] = "00"
    elif fault == "alias":
        common["sources"][1][1] = "z"
        common.update(selected_indices=[2, 2], observations=["00", "11", "00", "11"])
    elif fault == "source":
        common["sources"][1][1] = "missing"
    _file(fast / "original.json", dict(common, layout_sha256=layout_hash), False)
    _file(fast / "projection.json", dict(
        common, source_layout_sha256=layout_hash, layout_sha256="a" * 64,
    ), False)
    overlay = _file(installed / "plan.json", {"overlay": []}, False)
    _file(installed / "summary.json", dict(
        stage="qualification", status="SCREENED", plan_sha256=overlay,
        frozen_sha256=batch._digest(batch._inventory(fast)),
        signature=dict(projected_sha256="a" * 64),
        audit=dict(state_bits=3, activation=dict(address_locks=[[2, 5, 6]])),
    ), False)
    if fault != "clean":
        with pytest.raises(ValueError, match="selected real register trace"):
            batch._binding(project, fast, installed)
    else:
        receipt = batch._binding(project, fast, installed)
        assert receipt["edges"] == 4 and receipt["controlled_bits"] == 1
        assert receipt["trace_sha256"] == batch._digest([[row["q"], row["out"]] for row in plan])
