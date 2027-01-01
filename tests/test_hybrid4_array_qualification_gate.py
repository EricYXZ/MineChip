"""No game installation or build directory is needed for the release protocol controls."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from tools.hybrid4 import array_qualification_cold as cold, array_qualification_file as native
from tools.hybrid4 import array_qualification_gate as gate, array_qualification_meter as meter
from tools.hybrid4 import byte_rf_gt as sources, byte_rf_observe_board as observer
from tools.hybrid4.byte_rf_ports import Specification


def spec():
    rows = tuple(range(1, 32))
    return Specification(32, 5, rows, (5,), (rows,))


def test_slices_preserve_the_exact_signed_body_and_distinct_native_parks():
    s = spec()
    stages, timed = native.programs(s)
    assert [len(x) for x in stages] == [313, 315, 315, 315]
    assert len(timed) == 320 and native.WARMUP == 65
    expected = observer.workload(s, sources.operations(s))[1:-2]
    assert tuple(timed[65:-1]) == expected
    assert sum(len(stage) - 3 - 8 * s.depth for stage in stages) == 2 * 127
    assert all(not p.we and not any(p.words) for p in timed[:65])
    assert sorted({p.read_code for p in timed[:65]}) == list(range(32))
    assert len({s[-1].words for s in stages}) == 4
    for i, rows in enumerate(stages):
        prior = stages[i - 1][-1].words if i else (0,) * s.depth
        assert rows[0].words == prior
        assert rows[0].lamps == rows[-1].lamps == "0" * 32
        assert len(set(rows[-1].words)) == s.depth
        for r in range(s.depth):
            p = rows[1 + 2 * r]
            assert not p.we and p.read_slot == r and p.words == prior
            assert int(p.lamps[::-1], 2) == prior[r]
    with pytest.raises(ValueError):
        native.apply(s, [(1, 0, 0, 2)], stages[0][-1].words)


def test_unassigned_zero_does_not_open_a_word_or_reveal_a_hidden_slot():
    s = spec()
    start = tuple(range(1, 32))
    phases = native.apply(s, [(0xFFFFFFFF, 0, 0, 1), (7, 17, 4, 1)], start)
    assert phases[1].words == start and not phases[1].mask and phases[1].lamps == "0" * 32
    assert phases[3].words[16] == 7 and phases[3].words[15] == 16
    assert int(phases[3].lamps[::-1], 2) == 4
    with pytest.raises(ValueError):
        native.programs(replace(s, groups=2))


def test_native_magnitudes_are_four_direct_comparator_samples_per_ring():
    s = spec()
    ring = {}
    equations = {}
    q = {}
    for r in range(s.depth):
        for j in range(s.lanes):
            nodes = tuple((r, j, k) for k in range(4))
            ring[r, j] = SimpleNamespace(loop=nodes, feedback=nodes[0])
            q[r, j] = nodes[-1]
            for p in nodes:
                equations[p] = ("compare",)
    fake = SimpleNamespace(
        spec=s,
        inputs=range(44),
        side="B",
        fixture=SimpleNamespace(watches=[]),
        probes=list(equations),
        q=q,
        bank=SimpleNamespace(cells=ring, eq=equations),
    )
    images = native.targets(fake, [native.park((0xABCDE123,) * s.depth)])
    assert images == ["333322221111eeeeddddccccbbbbaaaa" * s.depth]
    fake.probes[1] = fake.probes[0]
    with pytest.raises(ValueError, match="unequal native"):
        native.targets(fake, [native.park((0,) * 31)])


def _rows(order, slower=False):
    items = []
    for side in order:
        b = side == "B"
        duration = 100 if not b else 90
        items.append(
            dict(
                board=side,
                elapsed_ns=duration,
                hz=1 / duration,
                transactions=127,
                calls=100 if not b else 80,
                max_transaction_gt=1024,
                first_drive_to_lamp_rt=420 if b else 437,
                setup_to_lamp_rt=160 if slower and b else 130,
                rise_to_lamp_rt=160,
            )
        )
    return dict(
        valid=True,
        order=order,
        jitter={"A": 0.02, "B": 0.01},
        runs=items,
        pairs=meter._pairs(items),
    )


def test_measured_gates_keep_both_orders_jitter_and_separate_apertures():
    record = dict(
        gates=dict(no_extra_edges=True),
        metrics={k: dict(peak_neighbors_per_gt=20, gt_per_s=1500) for k in "AB"},
        first_utc="t0",
        last_utc="t1",
    )
    ok = [_rows("ABBA"), _rows("BAAB")]
    assert meter.summarize(record, ok, 127)["status"] == "PASS"
    assert meter.summarize(record, [ok[0], _rows("BAAB", True)], 127)["status"] == "REDESIGN"
    with pytest.raises(ValueError):
        meter.summarize(record, ok[:1], 127)
    with pytest.raises(ValueError):
        meter.summarize(record, ok[::-1], 127)
    ok[-1]["jitter"]["A"] = 0.1001
    with pytest.raises(ValueError):
        meter.summarize(record, ok, 127)


def test_double_closure_and_cold_inventory_fail_closed():
    assert gate.verdict({"A": [{"status": "CLOSED"}], "B": [{"status": "CLOSED"}]}) == "READY"
    for status in ("REJECT", "FAILED", "INVALID"):
        outcome = gate.verdict({"A": [{"status": status}], "B": []})
        assert outcome == ("DEFER" if status == "INVALID" else status)
    broken = SimpleNamespace(
        depth=31, fixture=SimpleNamespace(period_gt=512), comparators=[], locks=[], q={}
    )
    stages, _ = native.programs(spec())
    stages[2][0] = native.park((0,) * 31)
    with pytest.raises(ValueError, match="invalid save sequence"):
        cold.header(broken, stages, "prior")
