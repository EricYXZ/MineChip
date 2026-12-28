"""Recorded Java 26.4 evidence only. No archive code or game is run."""

from __future__ import annotations

import json
import zipfile

import pytest

from benchmarks.activity import compare as bench
from benchmarks.reference import replay


@pytest.fixture()
def sample():
    if not bench.SNAPSHOT.exists():
        pytest.skip("requires local Java placement/readback capture benchmarks/activity/evidence.zip")
    return bench.load(bench.SNAPSHOT)


def test_published_activity_is_reproducible(sample):
    actual = bench.compare(sample)
    for file, contents in actual.items():
        assert (bench.HERE / file).read_bytes() == contents
    traces = bench.rows(actual["trace.csv"])
    assert len(traces) == 701
    assert sum(len(t["expected"]) for t in traces) == 2941
    assert sum(int(t["return_to_zero"]) for t in traces) == 4
    assert sum(int(t["neighbor_calls_v1"]) for t in traces) == 81832758
    assert sum(int(t["neighbor_calls_v2"]) for t in traces) == 3021012
    assert all(int(t["dust_changes_v2"]) == 0 for t in traces)


def test_changed_source_or_pin_order_is_rejected(sample):
    old = sample["full_adder/v1"]
    source = old["input.sv"]
    old["input.sv"] = source + b"// changed"
    with pytest.raises(ValueError, match="RTL mismatch"):
        bench.compare(sample)
    old["input.sv"] = source
    layout = json.loads(old["layout.json"])
    layout["inputs"] = dict(reversed(layout["inputs"].items()))
    old["layout.json"] = bench.encoded(layout)
    with pytest.raises(ValueError, match="inputs do not match"):
        bench.compare(sample)


@pytest.mark.parametrize(
    ("member", "field", "value", "error"),
    [
        ("reloaded.csv", "observed", "11", "sample differs"),
        ("reloaded_activity.csv", "vector", "5", "activity row"),
        ("reloaded_timing.csv", "pending_ticks", "1", "incomplete stabilization"),
        ("placed_activity.csv", "neighbor_calls", "101", "activity differs"),
    ],
)
def test_unverified_measurements_are_rejected(sample, member, field, value, error):
    new = sample["full_adder/v2"]
    values = bench.rows(new[member])
    values[0][field] = value
    new[member] = bench.csv_bytes(values)
    with pytest.raises(ValueError, match=error):
        bench.compare(sample)


def test_readback_and_placement_are_both_checked(sample):
    old = sample["full_adder/v1"]
    initial = old["readback.txt"]
    old["readback.txt"] = initial.replace(b"minecraft:lever", b"minecraft:glass", 1)
    with pytest.raises(ValueError, match="readback material"):
        bench.compare(sample)
    old["readback.txt"] = initial
    old["place.mcfunction"] = old["place.mcfunction"].replace(
        b"minecraft:lever", b"minecraft:stone", 1
    )
    with pytest.raises(ValueError, match="readback material"):
        bench.compare(sample)


def test_stack20_world_and_public_workload():
    receipt = json.loads((bench.HERE / "stack20.json").read_bytes())
    file = bench.HERE / "stack20.zip"
    if not file.exists():
        pytest.skip("requires the local stack20 Java readback capture")
    assert (
        bench.sha(file.read_bytes())
        == "044aa475c0a62a3e0e132f98dc0af30b18fc4a9e043c67ae616a48a17317d555"
    )
    with zipfile.ZipFile(file) as archive:
        world = zipfile.Path(archive)
        result = replay.verify_game(replay.reference(), world)
        assert result == receipt["game"]
        for run in ("placed", "reloaded"):
            assert result[run]["rising_edges"] == 20 and result[run]["samples"] == 62
            assert result[run]["including_hold_checks"] == 496
