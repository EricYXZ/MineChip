"""Small two-span captures with observed terminal activity and no Java runtime."""

import csv
from datetime import datetime, timedelta, timezone

import pytest

from tools.hybrid4 import run_budget as budget
from tools.hybrid4.run_budget import chip_lab, digest, io


def _write(path, fields, rows):
    with path.open("w", newline="", encoding="utf8") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        writer.writerows(rows)


def _spec():
    return dict(period_gt=4, half_rt=1, pauseAfter=3, sampleDelay=1, inputs="0",
                expected=[dict(q=str(i % 2), out="1") for i in range(6)])


def _capture(raw, offset=0):
    raw.mkdir(exist_ok=True)
    wall, activity, trace = [], [], []
    for part in range(2):
        start = (part + 1) * 100_000 + offset
        gt = 100 + 100 * part
        for j in range(12):
            # The tail is the biggest active GT. Its duration does not belong in
            # elapsed_ns. GT 1 has no changed blocks but receives seven calls.
            changes = {0: 1, 3: 2, 11: 9}.get(j, 0)
            calls = {0: 3, 1: 7, 3: 12, 11: 999}.get(j, 0)
            wall.append([gt+j, part, "oscillator", start, 12 if j == 11 else 5,
                         7, 2, changes, calls, 0, 0, 0, int(j == 11)])
            start += 10 * (1+j)
        activity.append([part, 11, 12, 0, 10, 0, 2, 0, 0, 0, 1021, 0, 9, 123])
        for j in range(3):
            i, rise = part * 3 + j, gt + 1 + 4*j
            trace.append([i, ("run", "resume")[part], rise, rise+2, 4 if j else "",
                          2, 2 if j else "", rise+1, 1, 0, 1, 0, i % 2, i % 2, 1, 1, "PASS"])
    _write(raw / "wallclock.csv", budget.WALL, wall)
    _write(raw / "activity.csv", budget.ACTIVITY, activity)
    _write(raw / "run-trace.csv", budget.TRACE, trace)
    io.freeze(raw / "osc.json", _spec(), False)
    io.freeze(raw / "status.json", dict(status="PASS", fast=True, errors=0, qualified_edges=6,
                                       chunks=7, min_period_gt=4, max_period_gt=4, paused_hold_gt=4), False)
    stats = dict(ticks=22, changes=24, neighbor_calls=2042, peak=9, segments=2, elapsed_ns=1320,
                 chunks=7, period_gt=4, edges=6, mode="oscillator", measured_tps=22 * 1e9 / 1320,
                 measured_hz=22 * 1e9 / 1320 / 4)
    return stats, wall, activity, trace


def test_distinct_support_of_elapsed_and_activity_keeps_both_tails(tmp_path):
    stats, *_ = _capture(tmp_path)
    result = budget._scan(tmp_path, stats)
    timed, complete = result["timed"], result["complete"]
    assert timed["elapsed_ns"] == 1320 and complete["tick_ns"] == 134
    assert timed["gt"] == 22 and timed["neighbor_calls"] == 44 and timed["peak_changes"] == 2
    assert complete["gt"] == 24 and complete["neighbor_calls"] == 2042 and complete["peak_changes"] == 9
    assert timed["zero_changes"]["elapsed_ns"] == 1220
    assert timed["zero_changes"]["neighbor_calls"] == 14
    assert timed["zero_changes_and_calls"]["elapsed_ns"] == 1180
    assert timed["top_one_percent_by_calls"]["elapsed_ns"] == 40
    assert timed["top_one_percent_by_calls"]["neighbor_calls"] == 12
    assert complete["top_one_percent_by_calls"]["terminal_rows"] == 1
    assert complete["top_one_percent_by_calls"]["neighbor_calls"] == 999
    assert result["block_entity_changes"] == 2
    assert [s["tail"]["gt"] for s in result["segments"]] == [111, 211]
    assert budget._edges(tmp_path, _spec(), result["segments"])


@pytest.mark.parametrize("damage", ["truncate", "swap", "endpoint", "activity", "gap", "peak", "timing"])
def test_segment_endpoints_and_continuity_are_not_optional(tmp_path, damage):
    row, wall, activity, _ = _capture(tmp_path)
    if damage == "truncate":
        del wall[11]
    elif damage == "swap":
        wall[2], wall[4] = wall[4], wall[2]
    elif damage == "endpoint":
        wall[-1][8] -= 1
    elif damage == "activity":
        activity[0][1] = 9
    elif damage == "gap":
        wall[3][0] += 2
    elif damage == "peak":
        row["peak"] = 2
    else:
        row["elapsed_ns"] += 24
    _write(tmp_path / "wallclock.csv", budget.WALL, wall)
    _write(tmp_path / "activity.csv", budget.ACTIVITY, activity)
    with pytest.raises(ValueError):
        budget._scan(tmp_path, row)


@pytest.mark.parametrize("index,column,wrong", [(3, 4, 4), (2, 4, 5), (5, 1, "run"), (3, 13, "0")])
def test_no_period_across_pause_or_changed_state(tmp_path, index, column, wrong):
    row, _, _, trace = _capture(tmp_path)
    spans = budget._scan(tmp_path, row)["segments"]
    trace[index][column] = wrong
    _write(tmp_path / "run-trace.csv", budget.TRACE, trace)
    with pytest.raises(ValueError):
        budget._edges(tmp_path, _spec(), spans)


def test_pooled_heaviest_one_percent_is_exact_at_ties():
    d = budget._Distribution(201)
    for i in range(201):
        d.add(i+1, 0, 12 if i == 200 else 7)
    high = d.finish("elapsed_ns")["top_one_percent_by_calls"]
    assert high["gt"] == 3 and high["neighbor_calls"] == 26 and high["elapsed_ns"] == 204
    # The largest feasible ring period is an integer multiple of four.
    assert budget._target(5250, 10**9, 700)["max_ring_period_gt"] == 700
    lower = budget._target(5250, 10**9 + 1, 700)
    assert lower["required_gt_per_s"] == 5250 and lower["max_period_gt"] == 699
    assert lower["max_ring_period_gt"] == 696


def _time(i):
    return (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=i)).isoformat()


def _attempt(path, k, n, order, head, *, clean):
    path.mkdir()
    row, *_ = _capture(path / "raw", n)
    stamp = {name: digest(path / "raw" / name) for name in budget.DATA}
    io.freeze(path / "raw.json", dict(files=stamp, source_sha256=stamp), False)
    launch = dict(take=f"take{n}", board=k, source_sha256=head["world_sha256"][k])
    host = dict(take=launch["take"], valid=clean, preflight=[0, 0, 4096], samples=[[0, 0, 4096, {}]],
                interval_s=3, start_utc=_time(n*8+1), end_utc=_time(n*8+5))
    io.freeze(path / "host.json", host, False)
    io.freeze(path / "launch.json", launch, False)
    return dict(**launch, **row, clean=clean, order=order, start_utc=host["start_utc"],
                end_utc=host["end_utc"], sha256=stamp["wallclock.csv"],
                activity_sha256=stamp["activity.csv"], files=io.hashes(path))


def _trial(root, pair, index, *, invalid=False):
    root.mkdir()
    boards = {}
    for k, role in zip("AB", pair, strict=True):
        (root / k).mkdir()
        boards[k] = dict(chunks=7, period_gt=4, skew_gt=0, blocks=40, volume=800,
                         closure_sha256=io.sha(["closure", role]), archive_sha256=io.sha(["image", role]))
        io.freeze(root / f"run-{k}.json", _spec(), False)
    packaging = index == 1
    head = dict(format=chip_lab.CROSSOVER, game="Java 26.4", base=io.BASE,
                mode="packaging" if packaging else "baseline", boards=boards,
                max_attempts=3, max_jitter="1/10", orders=["ABBA", "BAAB"], edges=6, split=3,
                package={"status": "PASS"} if packaging else None, selected_utc=_time(index*800),
                denominator_calls=None if packaging else 2042,
                world_sha256={k: io.sha(["world", v]) for k, v in zip("AB", pair, strict=True)},
                files_sha256={k: io.sha(["files", v]) for k, v in zip("AB", pair, strict=True)},
                plans_sha256={k: digest(root / f"run-{k}.json") for k in "AB"})
    io.freeze(root / "header.json", head, False)
    groups = []
    names = ["ABBA-001"] + (["ABBA-002"] if invalid else []) + ["BAAB-001"]
    for j, name in enumerate(names):
        folder, order = root / name, name[:4]
        folder.mkdir()
        rows = [_attempt(folder / f"{i}{k}", k, index*100 + j*4 + i, i, head,
                         clean=not (invalid and j == i == 0)) for i, k in enumerate(order)]
        group = dict(id=name, **chip_lab.group(order, rows))
        io.freeze(folder / "result.json", group, False)
        groups.append(group)
    result = dict(**chip_lab.aggregate(head, groups), header_sha256=digest(root / "header.json"))
    io.freeze(root / "result.json", result, False)
    return root


def test_three_real_receipt_formats_preserve_contaminated_groups_and_decisions(tmp_path):
    paths = [_trial(tmp_path / str(i), pair, i, invalid=i == 0)
             for i, pair in enumerate(("ab", "bc", "ac"))]
    result = budget.run(*paths)
    assert not result["scored"] and result["scored_jvms"] == 24 and result["invalid_jvms"] == 4
    ref = result["comparisons"]["reference"]
    assert [g["valid"] for g in ref["groups"]] == [False, True, True]
    assert ref["classification"] == "REDESIGN"
    side = ref["sides"]["A"]
    assert side["terminal_rows"] == 8 and side["terminal_neighbor_calls"] == 8 * 999
    assert side["device_changes"]["repeater_changes"] == 80
    assert side["timed"]["gt"] == 88 and side["complete"]["gt"] == 96
    assert "take0" not in side["takes"] and "take3" not in side["takes"]
    assert ref["groups"][0]["runs"][0]["clean"] is False
    assert io.freeze(tmp_path / "readout.json", result, False) == result
    # An unscored launch has the same integrity requirements as every other one.
    dirty = paths[0] / "ABBA-001" / "0A" / "raw" / "activity.csv"
    dirty.write_bytes(dirty.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="raw telemetry"):
        budget.run(*paths)
