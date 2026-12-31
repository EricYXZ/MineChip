"""Negative controls for the mixed-signal acquisition path. No JVM is launched."""

from copy import deepcopy
import csv
from datetime import datetime, timedelta, timezone
import json

import pytest

from rededa.export import anvil
from tools.hybrid4 import lab, lab_io as io, meter
from tools.weave3_micro.model import Fixture


def _fixture():
    data, gate, lamp, probe = (0, 64, 0), (1, 64, 0), (2, 64, 0), (3, 64, 0)
    blocks = dict(
        zip((data, gate, lamp, probe), ("lever", "lever", "redstone_lamp", "repeater"), strict=True)
    )
    held, vectors = "0", []
    for value in "1010":
        vectors.extend([(value + "0", held), (value + "1", value), (value + "0", value)])
        held = value
    return Fixture(blocks, [data, gate], [lamp], vectors, 96, {"delay_rt": 4}, group=3), probe


def _csv(folder, name, columns, rows):
    with (folder / (name + ".csv")).open("w", newline="", encoding="ascii") as f:
        out = csv.writer(f)
        out.writerow(columns.split())
        out.writerows(rows)


def _block(p, label):
    return (
        ", ".join(map(str, p))
        + " Block{minecraft:"
        + label.partition("[")[0]
        + "}"
        + label[len(label.partition("[")[0]) :]
    )


def _trace(folder):
    board, probe = _fixture()
    path = folder / "readback.txt"
    path.write_text(
        "\n".join(_block(p, anvil._state(b, {})) for p, b in board.blocks.items()), encoding="ascii"
    )
    _csv(
        folder,
        "initial",
        "tick inputs observed settled_gt quiet_gt pending_ticks status",
        [(16, "00", 0, 16, 16, 0, "PASS")],
    )
    timing, samples, activity, wall, states = [], [], [], [], []
    events = [
        (1, -1, "READY", "1 chunks at BLOCK_TICKING"),
        (1, -1, "INSTALL", "from 0 to 4"),
        (1, -1, "WAIT", "BEFORE_SETTLE"),
        (16, -1, "SETTLED", "elapsed=16, quiet=16, writes=4"),
    ]
    previous, start, ns = "0", 17, 1
    for i, (drive, value) in enumerate(board.vectors):
        change = previous != value
        previous = value
        when = start + (2 if value == "1" else 6)
        last = start + 22
        events.append((start, i, "DRIVE", drive))
        if change:
            detail = _block(
                board.outputs[0], "redstone_lamp[lit=" + str(value == "1").lower() + "]"
            )
            events.append((when, i, "W0", detail))
        events.append((last, i, "SAMPLE", "PASS elapsed=22 quiet=16"))
        timing.append((i, start, last, 22, 16, 0, int(change), "PASS"))
        samples.append((last, drive, value, value, "f" if value == "1" else "0", "PASS"))
        states.append((i, last, drive, "PASS"))
        calls = 1 if 3 <= i < 9 else 999
        activity.append((i, int(change), 23 * calls, int(change)))
        for tick in range(start, last + 1):
            wall.append((tick, i, "vectors", ns, 1, 1, int(change and tick == when), calls))
            ns += 10 if 3 <= i < 9 else 500
        start = last + 1
    events.append((last, i, "COMPLETE", "all vectors"))
    _csv(
        folder,
        "timing",
        "vector start_tick sample_tick elapsed_gt quiet_gt pending_ticks changes status",
        timing,
    )
    _csv(folder, "samples", "tick inputs expected observed cell_power_hex status", samples)
    _csv(folder, "states", "vector tick inputs status", states)
    _csv(folder, "activity", "vector changes neighbor_calls max_changes_per_gt", activity)
    _csv(
        folder, "wallclock", "gt segment mode start_ns tick_ns chunks changes neighbor_calls", wall
    )
    _csv(folder, "events", "tick vector kind detail", events)
    (folder / "status.json").write_text(json.dumps({"tick": last}))
    expected = [v.replace("1", "f") for _, v in board.vectors]
    return board, io.settings(board, False, io.DEFAULT_LIMIT), 1, 1, 1, [probe], expected


def test_meter_uses_full_drive_windows_with_a_real_last_sentinel(tmp_path):
    args = _trace(tmp_path)
    result = meter.audit(tmp_path, *args)
    assert result["cycles"] == 2 and result["ticks"] == 138
    assert result["elapsed_ns"] == 1380 and result["calls_per_cycle"] == 69
    assert result["phase_ticks"] == result["phase_calls"] == [46, 46, 46]
    assert result["capture_delay_rt"] == 1 and result["end_to_end_delay_rt"] == 12.5
    assert result["output_edges"] == 2 and not result["all_extra_edge_pairs"]
    assert result["probe_levels"] == [2] and not result["outside_capture_edges"]


@pytest.mark.parametrize(
    "part", ["probe", "watch", "truncated", "counters", "pending", "input", "limit"]
)
def test_observation_mutations_never_survive_replay(tmp_path, part):
    args = _trace(tmp_path)
    if part == "probe":
        args[-1][4] = "f"
    elif part == "limit":
        args[1]["vectorSprintLimit"] = 1
    else:
        file = {
            "watch": "events",
            "truncated": "wallclock",
            "counters": "wallclock",
            "pending": "timing",
            "input": "samples",
        }[part]
        path = tmp_path / (file + ".csv")
        with path.open(newline="") as f:
            rows = list(csv.reader(f))
        if part == "truncated":
            rows.pop()
        elif part == "watch":
            next(row for row in rows if row[2] == "W0")[3] = (
                "1, 1, 1 Block{minecraft:redstone_lamp}[lit=true]"
            )
        elif part == "counters":
            rows[78][-1] = "99"
        elif part == "pending":
            rows[2][5] = "1"
        else:
            rows[-1][1] = "11"
        with path.open("w", newline="") as f:
            csv.writer(f).writerows(rows)
    with pytest.raises(ValueError):
        meter.audit(tmp_path, *args)


def _rows(order, index=0):
    def stamp(i):
        return (
            datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=10 * index + i)
        ).isoformat()

    return [
        dict(
            board=key,
            take=f"{index}-{i}",
            start_utc=stamp(i),
            end_utc=stamp(i + 0.5),
            elapsed_ns=200 if key == "A" else 100,
            cycles=2,
            warmup=1,
            probes=1,
            ticks=50,
            neighbor_calls=20 if key == "A" else 10,
            output_edges=3,
            extra_edge_pairs=0,
            peak_per_gt=2,
            peak_neighbors_per_gt=5,
            outside_capture_edges=0,
            capture_delay_rt=2,
            end_to_end_delay_rt=20 if key == "A" else 15,
            all_extra_edge_pairs=0,
            all_outside_capture_edges=0,
            phase_ticks=[20, 20, 10],
            phase_calls=[2, 4, 4],
            clean=True,
        )
        for i, key in enumerate(order)
    ]


def test_exact_jitter_threshold_is_inclusive_and_bad_takes_invalidate_the_whole_group():
    cases = _rows("ABBA")
    cases[1]["elapsed_ns"] = 110
    assert lab.group("ABBA", cases)["valid"]
    cases[1]["elapsed_ns"] = 111
    assert not lab.group("ABBA", cases)["valid"]
    cases = _rows("BAAB")
    cases[3]["clean"] = False
    assert not lab.group("BAAB", cases)["valid"]


def test_a_clean_loss_is_scored_and_cannot_be_retried():
    col = _rows("ABBA")
    col[2]["all_extra_edge_pairs"] = 1
    row = lab.group("ABBA", col)
    assert row["valid"] and not row["passed"] and not row["gates"]["no_extra_edges"]
    col = _rows("BAAB")
    col[1]["capture_delay_rt"] = 1
    row = lab.group("BAAB", col)
    assert row["valid"] and not row["passed"] and not row["gates"]["capture_no_slower"]


def test_aggregate_keeps_exclusions_and_requires_unique_nonoverlapping_launches():
    bad = _rows("ABBA")
    bad[0]["clean"] = False
    groups = [
        lab.group("ABBA", bad),
        lab.group("ABBA", _rows("ABBA", 1)),
        lab.group("BAAB", _rows("BAAB", 2)),
    ]
    header = {
        "boards": {k: dict(blocks=b, chunks=1, group=3) for k, b in zip("AB", [25, 15])},
        "warmup": 1,
        "cycles": 2,
    }
    report = lab.aggregate(header, groups)
    assert report["micro_pass"] and report["hz_gain"] == 1 and len(report["groups"]) == 3
    assert report["metrics"]["A"]["elapsed_ns"] == 800
    for field in ("start_utc", "take"):
        broken = deepcopy(groups)
        broken[-1]["runs"][0][field] = groups[0]["runs"][0][field]
        with pytest.raises(ValueError):
            lab.aggregate(header, broken)
    with pytest.raises(ValueError):
        lab.aggregate(header, groups[:2])


def test_asymmetric_observation_and_changed_stimuli_are_rejected_before_launch(tmp_path):
    side, pin = _fixture()
    other = deepcopy(side)
    words = ["0"] * len(side.vectors)
    with pytest.raises(ValueError):
        lab.run(
            tmp_path / "probe",
            (side, other),
            1,
            probes=([pin], [pin, other.inputs[0]]),
            expected=(words, ["00"] * len(words)),
        )
    other.vectors[-1] = ("01", "0")
    with pytest.raises(ValueError):
        lab.run(tmp_path / "pins", (side, other), 1, probes=([pin], [pin]), expected=(words, words))
    assert not list(tmp_path.iterdir())


def test_vector_budget_is_an_explicit_sidecar_limit():
    board, _ = _fixture()
    a, b = (io.settings(board, False, n) for n in (250000, 10000000))
    assert (
        a.pop("vectorSprintLimit") == 250000 and b.pop("vectorSprintLimit") == 10000000 and a == b
    )
    for n in (True, 249999, 10000001, 1.5):
        with pytest.raises(ValueError):
            io.settings(board, False, n)
