"""Program-independent physical aperture and evidence controls. No JVM."""

import gzip
import json

import pytest

from tools.hybrid4 import memory, retained_ring as rr, retained_sweep as sweep


@pytest.fixture(scope="module")
def source():
    return memory.build(16, 8, 1, variant=10)


@pytest.fixture(scope="module")
def ring(source):
    return rr.extract(source)


def test_voxels_round_trip_and_true_nonaliased_loop(source, ring):
    picture = json.loads(json.dumps(rr.snapshot(source)))
    replay = rr.extract(rr.restore(picture))
    assert ring.describe() == replay.describe()
    assert ring.delays() == (4, 1)
    assert ring.write_rt > ring.feedback_rt
    assert sum(n for w, f, n in ring.classes) == source.depth * source.lanes
    assert len(set(ring.loop)) == len(ring.loop) and ring.q in ring.loop
    assert ring.write not in ring.loop and ring.feedback in ring.loop
    assert ring.modes["write"][ring.data].kind == "source"
    assert set(ring.address) < set(ring.points)
    picture["blocks"].append(picture["blocks"][0])
    with pytest.raises((AssertionError, ValueError, RuntimeError), match="duplicate"):
        rr.restore(picture)


@pytest.mark.parametrize(("reverse", "priority"), sweep.ORDERS)
def test_true_disable_mismatch_and_wide_write(ring, reverse, priority):
    for mode in ("disabled", "miss", "write", "repeat"):
        row = rr.trial(ring, 14, 3, 16, mode=mode, reverse=reverse, priority=priority)
        expected = {"disabled": 14, "miss": 14, "write": 3, "repeat": 12}[mode]
        assert row["settled"] and row["gate_ok"]
        assert set(row["final"]) == {expected}
        assert not row["pending"] and not row["warnings"]
        if mode in ("disabled", "miss"):
            assert not row["extra_loop_edges"] and row["windows"] == [[], []]
        else:
            assert len(row["windows"][0]) == (4 if mode == "repeat" else 2)
    same = rr.trial(ring, 15, 15, 16, reverse=reverse, priority=priority)
    assert same["settled"] and same["extra_q_edges"] >= 2


def test_delay_retune_only_touches_real_mask_repeaters(ring):
    other = rr.retune(ring, 1, 4)
    assert ring.delays() == (4, 1) and other.delays() == (1, 4)
    assert other.write_rt == ring.write_rt - 3
    assert other.feedback_rt == ring.feedback_rt + 3
    for mode, raw in ring.modes.items():
        assert {p for p, v in raw.items() if other.modes[mode][p] != v} == {ring.wgate, ring.fgate}
    with pytest.raises((AssertionError, ValueError, RuntimeError), match="invalid mask"):
        rr.retune(ring, 0, 2)
    with pytest.raises((AssertionError, ValueError, RuntimeError), match="invalid storage"):
        rr.trial(ring, 16, 0, 4)


def test_data_boundary_is_local_at_actual_write_closure(ring):
    row = rr.trial(ring, 2, 13, 16, hold_gt=6)
    local_close = row["windows"][0][-1][0]
    drives = [(gt, v) for gt, p, v in row["drives"] if ring.points[p] == ring.data]
    assert drives == [(local_close + 6, 2)]
    assert row["settled"] and set(row["final"]) == {13}


def test_small_stream_replay_includes_failures_and_rejects_extra(tmp_path, ring, monkeypatch):
    def tiny(cut, emit):
        return sweep._group(cut, 4, emit, stage="test", pairs=((15, 15), (2, 12), (15, 0)))

    monkeypatch.setattr(sweep, "sweep", tiny)
    path = tmp_path / "trace.jsonl.gz"
    row = sweep._run(ring, path, False)
    assert row["cases"] == 12
    assert row == sweep._run(ring, path, True)
    with gzip.open(path, "rb") as f:
        records = [json.loads(line) for line in f]
    assert len(records) == 12 and all(r["events"] for r in records)
    assert all(r["width_rt"] == 4 for r in records)
    with gzip.open(path, "ab") as f:
        f.write(b"{}\n")
    with pytest.raises((AssertionError, ValueError, RuntimeError), match="trailing"):
        sweep._run(ring, path, True)


def test_aperture_from_voxels_preserves_full_strength_once_per_write():
    from tools.hybrid4 import retained_edge as edge

    cut = edge.extract(rr.restore(json.loads(json.dumps(rr.snapshot(edge.build())))))
    assert cut.write_rt == cut.feedback_rt + 1
    assert cut.write_lead_rt == 2
    for reverse, priority in sweep.ORDERS:
        for old, data in sweep.PROBE:
            row = rr.trial(cut, old, data, 4, reverse=reverse, priority=priority)
            assert row["gate_ok"] and row["settled"]
            assert set(row["final"]) == {data}
            assert not row["extra_q_edges"]
            w, f = row["windows"]
            assert w[0][0] + 2 == f[0][0] and w[1][0] == f[1][0] + 2


def test_aperture_rejects_equal_duration_branches():
    from tools.hybrid4 import retained_edge as edge

    board = edge.build()
    pads = [p for p, state in board.blocks.items() if state.startswith("repeater[delay=3")]
    assert len(pads) == 1
    (p,) = pads
    board.blocks[p] = board.blocks[p].replace("delay=3", "delay=1")
    with pytest.raises((AssertionError, ValueError, RuntimeError), match="pulse no longer"):
        edge.extract(board)
