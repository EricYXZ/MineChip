"""Only measured totals calibrate activity. Hypothetical masks cannot become evidence."""

from collections import Counter
from pathlib import Path

import pytest

from tools.hybrid4 import mem_activity as activity, memory
from tools.hybrid4.mem_extract import Extracted


@pytest.mark.parametrize("reads,variant", [(1, 4), (2, 7)])
def test_physically_extracted_activity_partition_covers_every_memory_device(reads, variant):
    b = memory.build(16, 8, reads, variant=variant)
    e = Extracted(b)
    names = activity.domains(e)
    assert e.eq.keys() <= names.keys()
    assert names[e.we] == "enable.tree" and names[e.clock] == "clock.tree"
    assert names[e.capture] == "capture.tree"
    for (row, lane), cell in e.cells.items():
        assert names[cell.write] == "cell.write"
        assert {names[q] for q in cell.loop} == {"cell.loop"}
        for port in range(reads):
            assert names[e.probes["read", port, row, lane]] == f"read{port}.mask"
            assert names[e.probes["bus", port, lane]] == f"read{port}.trunk"
            assert names[e.probes["adc", port, lane, 4]] == f"read{port}.adc"
    assert all(names[q] == "capture.register" for q in e.locks)
    assert all(names[q] == "capture.lamp" for q in e.outputs)


def test_model_separates_nonzero_changes_and_uses_observed_sampling_cost():
    counts = {
        (1, 0, "B"): Counter(neighbor_calls=95),
        (1, 1, "B"): Counter(neighbor_calls=17),
        (1, 2, "B"): Counter(neighbor_calls=20),
    }
    sim = {
        (1, 0, "read0.trunk"): Counter(cmp_edge=3, cmp_level=2),
        (1, 0, "write.select"): Counter(torch=1),
        (1, 1, "capture.tree"): Counter(repeater=300),
    }
    timed, modeled = (activity._table(table, {1: 1}) for table in (counts, sim))
    result = activity.attribution(timed, modeled)
    assert result["measured_capture_per_cycle"] == 37
    assert result["estimated_compute_per_cycle"] == 90
    assert result["estimated_per_cycle"] == {"read0.trunk": 48, "write.select": 42}
    assert result["phases"][0]["residual"] == -5
    modeled[0]["cycles"] = 2
    with pytest.raises(ValueError, match="different activity exposure"):
        activity.attribution(timed, modeled)


def test_an_activity_record_with_an_unbound_csv_is_rejected(tmp_path: Path):
    (tmp_path / "events.csv").write_text("changed")
    with pytest.raises(ValueError, match="altered events.csv"):
        activity._sealed_csv(tmp_path, {"hashes": {"events.csv": "0" * 64}}, "events.csv")


def test_relative_prediction_keeps_real_capture_overhead_and_model_residual():
    timing = activity._table(
        {(0, h, "B"): Counter(neighbor_calls=n) for h, n in enumerate((100, 80, 70))}, {0: 1}
    )

    def rows(x, y):
        return activity._table(
            {
                (0, 0, "read0.trunk"): Counter(cmp_edge=x),
                (0, 1, "capture.tree"): Counter(repeater=y),
            },
            {0: 1},
        )

    same = activity._relative(timing, rows(8, 6), rows(8, 6))
    assert same["estimated_calls_per_cycle"] == 250
    smaller = activity._relative(timing, rows(8, 6), rows(7, 4))
    assert smaller["capture_tree_delta"] == -12
    assert smaller["estimated_calls_per_cycle"] == 226
