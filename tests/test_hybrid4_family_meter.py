"""Physical vector and clock boundaries for the standalone family comparison."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from rededa import patterns
from tools.hybrid4 import family_meter as family, family_meter_plan as plan, family_meter_raw as raw


class Oracle:
    drive = patterns.Oracle.drive

    def __init__(self, sequential):
        self.clock = "phi" if sequential else None
        self.c = SimpleNamespace(inputs=["data"])
        self.n = 1
        self.initial = "0" if sequential else ""

    def step(self, d, q):
        if not self.clock:
            return d, ""
        return q, str(int(d) ^ int(q))


@pytest.mark.parametrize(
    ("sequential", "controls", "contract"),
    [
        (False, ["0", "1"], "closed-cycles"),
        (True, ["00", "10", "11", "10", "11", "00"], "closed-cycles"),
        (True, ["00", "10", "11"], "continuous-oracle"),
    ],
)
def test_vector_boundaries_are_real_executions_of_the_same_oracle(sequential, controls, contract):
    hw = Oracle(sequential)
    signed = plan._program(hw, controls)
    startup = ("00" if sequential else "0", "0", hw.initial)
    rows, header = plan.vector_stream(hw, signed, startup, minimum=15, target=256, warmup=64)
    assert header["contract"] == contract and header["scored_passes"] >= 2
    first, stop = header["start"], header["stop"]
    assert header["total_vectors"] == len(rows) == stop + 1 and rows[-1] == rows[-2]
    assert 16 * first >= 64 and 16 * (stop - first) >= 256
    assert rows[: len(signed)] == signed
    assert plan._program(hw, [r[0] for r in rows]) == rows
    assert header["unit"] == ("clock-step" if sequential else "vector")
    if sequential:
        assert header["edges"] > 0 and rows[first - 1][0][-1] == "0"
    if contract == "continuous-oracle":
        n = header["controls_per_pass"]
        assert rows[n - 1][2] != rows[2 * n - 1][2]


def test_vector_prefix_cannot_be_relabelled_and_static_holds_do_not_count():
    hw = Oracle(False)
    with pytest.raises(ValueError, match="signed vector prefix"):
        plan.vector_stream(
            hw, [("0", "1", ""), ("1", "1", "")], ("0", "0", ""), minimum=15, target=256, warmup=64
        )
    with pytest.raises(ValueError, match="drive transitions"):
        plan.vector_stream(hw, [("0", "0", "")], ("0", "0", ""), minimum=15, target=256, warmup=64)
    with pytest.raises(ValueError, match="exposure"):
        plan.budgets(1_000, 32)


def test_schedule_is_fixed_by_fastest_pretest_before_any_live_take(tmp_path):
    boards = {k: tmp_path / k for k in "AB"}
    for key, board in boards.items():
        board.mkdir()
        (board / "closure.json").write_text(json.dumps({"samples_per_load": 2}))
        for role in ("placed", "reloaded"):
            gt = 74 if key == "B" and role == "reloaded" else 94
            (board / (role + "_timing.csv")).write_text(
                f"vector,status,elapsed_gt\n0,PASS,24\n1,PASS,{gt}\n"
            )
    calibration = plan.calibration(boards)
    assert calibration["planned_gt"] == 75
    hw = Oracle(False)
    _, meta = plan.vector_stream(
        hw,
        plan._program(hw, ["0", "1", "0"]),
        ("0", "0", ""),
        minimum=15,
        target=300,
        warmup=60,
        calibration_gt=calibration["planned_gt"],
    )
    assert (meta["warm_passes"], meta["scored_passes"]) == (1, 4)
    (boards["B"] / "placed_timing.csv").write_text("vector,status,elapsed_gt\n")
    with pytest.raises(ValueError, match="predeclared"):
        plan.calibration(boards)


@pytest.mark.parametrize("mode", ["locks", "mixed", "aperture"])
def test_ring_plan_has_independent_prefix_and_unscored_final_rise(mode):
    oracle = Oracle(True)
    old = dict(
        mode=mode,
        period_gt=64,
        inputs="10",
        pauseAfter=2,
        expected=[dict(q=v, out=v) for v in "1010"],
    )
    spec, meta = plan.oscillator_stream(oracle, old, target=256, warmup=128)
    assert old["pauseAfter"] == 2 and len(old["expected"]) == 4
    assert spec["pauseAfter"] == 3 and len(spec["expected"]) == 8
    assert meta["unit"] == "ring-cycle" and meta["units"] == 4
    old["expected"][1]["q"] = "1"
    with pytest.raises(ValueError, match="different signed oscillator"):
        plan.oscillator_stream(oracle, old, target=256, warmup=128)


def test_real_resumed_rises_not_partial_period_or_pause_gt():
    trace = [
        dict(segment="run" if i < 3 else "resume", rise_gt=t)
        for i, t in enumerate((10, 20, 30, 50, 60, 70))
    ]
    wall = [
        dict(
            gt=i,
            segment=1,
            mode="oscillator",
            tick_ns=5,
            start_ns=i * 10,
            neighbor_calls=4,
            changes=2 if i < 70 else 100,
            chunks=8,
        )
        for i in range(50, 71)
    ]
    kwargs = dict(split=3, period=10, units=2, chunks=8)
    measured = raw.resumed(trace, wall, **kwargs)
    assert measured == dict(
        ticks=20,
        warmup_ticks=20,
        elapsed_ns=200,
        changes=40,
        neighbor_calls=80,
        peak=2,
        peak_calls=4,
    )
    with pytest.raises(ValueError, match="resume interval"):
        raw.resumed(trace, wall[:7] + wall[8:], **kwargs)
    with pytest.raises(ValueError, match="root-to-root"):
        raw.resumed(trace, wall[:-1], **kwargs)
    bad = deepcopy(trace)
    bad[-1]["rise_gt"] = 69
    with pytest.raises(ValueError, match="resume boundary"):
        raw.resumed(bad, wall, **kwargs)


def _group(order, slot=0, slower=0):
    origin = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    for i, key in enumerate(order):
        start = origin + timedelta(seconds=(slot * 4 + i + 1) * 3)
        rows.append(
            dict(
                board=key,
                take=f"{slot}_{i}",
                files={"raw.json": sha256(f"inventory/{slot}/{i}".encode()).hexdigest()},
                wallclock_sha256=sha256(f"wallclock/{slot}/{i}".encode()).hexdigest(),
                order=i,
                elapsed_ns=1_000_000 + slower * (key == "B"),
                units=640,
                ticks=65_536,
                neighbor_calls=1000,
                changes=500,
                peak=7,
                peak_calls=19,
                chunks=8,
                clean=True,
                start_utc=start.isoformat(),
                end_utc=(start + timedelta(seconds=1)).isoformat(),
            )
        )
    return rows


def test_group_rejects_contamination_or_more_than_ten_percent_not_a_loss():
    cases = _group("ABBA")
    cases[-1]["elapsed_ns"] = 1_100_000
    assert family.group("ABBA", cases)["valid"]
    cases[-1]["elapsed_ns"] += 1
    assert not family.group("ABBA", cases)["valid"]
    cases = _group("ABBA", slower=50_000)
    measured = family.group("ABBA", cases)
    assert measured["valid"] and all(p["gt_per_s_gain"] < 0 for p in measured["adjacent"])
    cases[1]["clean"] = False
    assert not family.group("ABBA", cases)["valid"]
    cases[1]["take"] = cases[0]["take"]
    with pytest.raises(ValueError, match="duplicate launch"):
        family.group("ABBA", cases)


def _header():
    return dict(
        selected_utc="2026-01-01T00:00:00+00:00",
        closed_utc=dict(A="2025-12-31T10:00:00+00:00", B="2025-12-31T11:00:00+00:00"),
        package={"status": "PASS"},
        workload=dict(unit="vector", vectors=640, units=640, edges=0),
        boards={k: dict(chunks=8, blocks=1000, volume=1280) for k in "AB"},
    )


def test_failed_order_is_kept_and_vector_rate_is_not_clock_frequency():
    header = _header()
    noise = _group("ABBA", 0)
    noise[2]["clean"] = False
    groups = [family.group("ABBA", noise)] + [
        family.group(order, _group(order, i, slower=1)) for i, order in enumerate(family.ORDERS, 1)
    ]
    result = family.aggregate(header, groups)
    assert result["status"] == "REDESIGN" and len(result["groups"]) == 3
    assert len(result["adjacent"]) == 4 and "hz" not in result["metrics"]["A"]
    assert result["metrics"]["A"]["vectors"] == 4 * 640
    with pytest.raises(ValueError, match="incomplete clean"):
        family.aggregate(header, groups[:-1])


@pytest.mark.parametrize("source", [(0, 0), (1, 3), (2, 1)])
@pytest.mark.parametrize("duplicate", ["raw", "wallclock", "both"])
def test_relabeling_a_capture_cannot_credit_it_twice(source, duplicate):
    noise = _group("ABBA", 0)
    noise[1]["clean"] = False
    groups = [family.group("ABBA", noise)] + [
        family.group(order, _group(order, slot)) for slot, order in enumerate(family.ORDERS, 1)
    ]
    # Clean repeated observations can have exactly the same GT and activity
    # counts. Only the independently captured raw records must be distinct.
    assert family.aggregate(_header(), groups)["status"] == "PASS"
    original = groups[source[0]]["runs"][source[1]]
    row = groups[1]["runs"][0]
    assert row["board"] == original["board"] and row["take"] != original["take"]
    if duplicate in ("raw", "both"):
        row["files"]["raw.json"] = original["files"]["raw.json"]
    if duplicate in ("wallclock", "both"):
        row["wallclock_sha256"] = original["wallclock_sha256"]
    with pytest.raises(ValueError, match="reused family raw capture"):
        family.aggregate(_header(), groups)


@pytest.mark.parametrize("change", [{"files": {}}, {"files": None},
                                    {"wallclock_sha256": "invalid"}, {"wallclock_sha256": None}])
def test_family_capture_cannot_omit_the_independent_fingerprint(change):
    groups = [family.group(order, _group(order, i)) for i, order in enumerate(family.ORDERS)]
    groups[1]["runs"][0].update(change)
    with pytest.raises(ValueError, match="capture fingerprint"):
        family.aggregate(_header(), groups)


def test_pair_rejects_a_different_io_order_and_changed_workload():
    base = dict(
        top="same",
        rtl_sha256="same",
        state_bits=1,
        output_bits=1,
        checked_bits=2,
        signoff_sha256="a",
    )
    child = dict(base, signoff_sha256="b")
    a = SimpleNamespace(
        identity=dict(mode="vectors", units=42, inputs=["x", "y"]), settings=dict(probes=4)
    )
    b = deepcopy(a)
    family._pair(base, child, dict(A=a, B=b))
    b.identity["inputs"].reverse()
    with pytest.raises(ValueError, match="controls"):
        family._pair(base, child, dict(A=a, B=b))
    b = deepcopy(a)
    b.settings["probes"] += 1
    with pytest.raises(ValueError, match="probe load"):
        family._pair(base, child, dict(A=a, B=b))
