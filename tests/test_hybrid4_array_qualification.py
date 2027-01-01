"""Independent controls for the no-JVM array timing and causal veto."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from rededa.verify.ticks import Device
from tools.hybrid4 import array_qualification_bounds as limits
from tools.hybrid4 import array_qualification_candidate as candidate
from tools.hybrid4 import array_qualification_wave as wave
from tools.hybrid4 import array_qualification_tile as tile
from tools.hybrid4 import byte_lab_vectors as vectors
from tools.hybrid4 import lab_io as io


def _phases():
    rows = vectors.apply([(1, 0, 0, 1), (0, 1, 1, 0)])
    return rows, [[], [(8, 0, 1)], [(6, 0, 0)], []]


def test_activation_bounds_separate_setup_and_real_transaction_start():
    phase, frames = _phases()
    sample = wave.bounds(phase, frames, [0, 100, 200, 300])
    assert sample["worst"]["rise"]["rt"] == 4
    assert sample["worst"]["setup"]["rt"] == 3
    assert sample["worst"]["transaction"]["rt"] == 54
    assert sample["transitions"] == 2
    for changed in (
        ([], [], [], []),
        ([], [(1, 0, 1), (5, 0, 0), (8, 0, 1)], [(6, 0, 0)], []),
        ([], [(-1, 0, 1)], [(6, 0, 0)], []),
    ):
        with pytest.raises(ValueError, match="output event"):
            wave.bounds(phase, changed, [0, 100, 200, 300])


def test_equal_prefix_is_not_reordered_or_inflated_to_a_full_workload():
    rows, frames = _phases()
    initial = vectors.park((0,) * vectors.DEPTH)
    variant = vectors.apply([(1, 0, 0, 1), (2, 1, 1, 0)])
    compared = wave.common(
        [initial, *rows],
        [[], *frames],
        variant,
        [[], [(7, 0, 1)], [(6, 0, 0)], []],
        [0, 100, 200, 300, 400],
    )
    assert compared["operations"] == 1 and compared["different_model_phases"] == 1
    assert compared["first_different_phase"] == 1
    assert "setup" not in compared["worst"]
    assert compared["inputs_sha256"] == io.sha([p.drive for p in rows[:2]])
    with pytest.raises(ValueError, match="shared transaction"):
        wave.common(
            [initial, *rows], [[], *frames], list(reversed(rows)), frames, [0, 100, 200, 300, 400]
        )


def test_shortest_path_charges_actual_delays_not_cyclic_recirculation():
    devices = {
        0: Device("source"),
        1: Device("repeater", (0,), delay_rt=4),
        2: Device("wire", (1, 3)),
        3: Device("compare", (2,)),
        4: Device("subtract", (2,), (5,)),
        5: Device("torch", (6,)),
        6: Device("source"),
    }
    fan = limits._graph(devices)
    dt, parent = limits._shortest(fan, 0)
    assert dt[4] == 5 and dt[3] == 5
    assert limits._path(parent, 0, 4) == [0, 1, 2, 4]
    assert limits._terminals(devices, 5) == {6}
    assert limits._terminals(devices, 4) == {0, 6}
    assert 4 not in limits._shortest(fan, 0, {2})[0]
    with pytest.raises(ValueError, match="unmodeled receiver"):
        limits._graph(dict(devices, bad=Device("lamp", (2,))))


def test_only_proven_impossibility_is_a_hard_veto():
    upper = dict(setup_upper_rt=97, rise_upper_rt=92)
    partial = dict(inputs_sha256="same", operations=8, worst=dict(setup=dict(rt=95)))
    baseline = dict(partial, worst=dict(setup=dict(rt=80)))
    for delay in (91, 92):
        later = limits.ruling(upper, dict(rise_lower_rt=delay), baseline, partial, 1610)
        assert later["status"] == "DEFER" and later["allow_later_qualification"]
    fail = limits.ruling(upper, dict(rise_lower_rt=93), baseline, partial, 1610)
    assert fail["status"] == "REDESIGN" and not fail["allow_later_qualification"]
    assert limits.ruling(upper, dict(rise_lower_rt=1), baseline, partial, 8)["electrical_veto"]
    with pytest.raises(ValueError, match="incomparable"):
        limits.ruling(
            upper, dict(rise_lower_rt=93), baseline, dict(partial, inputs_sha256="other"), 1610
        )
    with pytest.raises(ValueError, match="contradicts"):
        limits.ruling(
            upper,
            dict(rise_lower_rt=1),
            dict(baseline, worst=dict(setup=dict(rt=98))),
            partial,
            1610,
        )


def test_binary_bound_charges_whole_lock_window():
    view = SimpleNamespace(
        timing=SimpleNamespace(skew=[], critical=97),
        q=[1, 2],
        master=SimpleNamespace(write_width_rt=4),
        e=SimpleNamespace(locks={1: 3, 2: 4}, delay={1: 1, 2: 1}),
        phy=SimpleNamespace(stats=dict(cts=dict(insertion_rt=71))),
    )
    record = dict(candidate=dict(limits=dict(address_read_rt=97, write_rt=71, read_rt=17)))
    assert limits.binary(view, record)["rise_upper_rt"] == 92
    view.timing.skew.append((1, 2, 3))
    with pytest.raises(ValueError):
        limits.binary(view, record)


def test_unselected_rows_are_a_real_cut_not_assumed_data_constants(monkeypatch):
    # Native clock → write flight → addressed gate → outlet, with a second
    # read port contributor whose active-high side is tied only to /RA.
    cells = {p: Device("source") for p in range(8)}
    cells.update(
        {
            8: Device("torch", (5,)),
            9: Device("repeater", (7,), delay_rt=4),
            10: Device("subtract", (9,), (5,)),
            11: Device("subtract", (7,), (8,)),
            12: Device("repeater", (10, 11), delay_rt=1),
        }
    )
    monkeypatch.setattr(limits.interface, "_source", lambda b: cells)
    board = SimpleNamespace(
        side="B",
        depth=2,
        width=4,
        inputs=list(range(8)),
        drivers=[12],
        electrodes={(0, "read", 0): 10, (0, "read", 1): 11},
        values=lambda phase: {5: 0, 8: 15},
    )
    stages = [
        SimpleNamespace(rising=False, drive="00000000", lamps="0000"),
        SimpleNamespace(
            rising=True,
            drive="00000001",
            lamps="1000",
            enabled=lambda r, j: r == j == 0,
            wa=0,
            ra=0,
        ),
    ]
    result = limits.voltage(board, "byte", stages)
    assert result["rise_lower_rt"] == 6
    assert [p for p, _, _ in result["path"]] == [9, 10, 12]
    cells[12] = Device("repeater", (7, 10, 11))
    with pytest.raises(ValueError, match="bypasses"):
        limits.voltage(board, "byte", stages)
    cells[12] = Device("repeater", (10, 11))
    cells[8] = Device("torch", (4,))
    with pytest.raises(ValueError, match="isolation"):
        limits.voltage(board, "byte", stages)
    cells[8] = Device("torch", (5,))
    board.values = lambda phase: {5: 0, 8: 14}
    with pytest.raises(ValueError, match="another physical"):
        limits.voltage(board, "byte", stages)


def test_central_collector_still_has_the_full_unregistered_port():
    from tools.hybrid4 import byte_lab_arm, byte_lab_board, cold

    board = tile.Board()
    assert len(board.inputs) == 43 and len(board.outputs) == 32
    assert len(board.q) == 64 and len(board.probes) == 256
    assert len(board.electrodes) == 784
    assert len(board.references) == 88 and len(board.fixture.late) == 152
    assert len({(e.open_rt, e.inhibit_rt, e.close_rt) for e in board.channels}) == 1
    assert all(len(set(e.readout_rt)) == 1 for e in board.channels)
    rows = [
        vectors.park((0,) * 8),
        *vectors.apply(
            [
                (0xFEDCBA98, 0, 0, 15),
                (0x12345678, 7, 0, 15),
                (0xFFEEDDCC, 7, 7, 5),
                (0, 0, 7, 0),
            ]
        ),
    ]
    assert byte_lab_board.verify_images(board, rows) == len(rows)
    base, _, air = cold._stage(board.unarmed, [p.pins for p in rows])
    current, script, protocol = byte_lab_arm.arm(board, base, air)
    assert current.late == board.fixture.late and protocol["second_batch"] == 152
    assert "test " not in script and script.count("observe ") == len(rows)


def test_faster_write_alone_does_not_override_a_slower_async_read():
    def case(reverse, setup, rise):
        return dict(
            reverse=reverse,
            phases=3221,
            span_gt=350,
            transitions=55,
            worst=dict(setup=dict(gt=setup), rise=dict(gt=rise), transaction=dict(gt=350 + rise)),
        )

    baseline = [case(side, 194, 178) for side in (False, True)]
    faster = [case(side, 188, 172) for side in (False, True)]
    assert all(all(g.values()) for g in candidate.compare(baseline, faster))
    bad = [case(side, 196, 172) for side in (False, True)]
    assert all(not g["setup_no_slower"] for g in candidate.compare(baseline, bad))
    with pytest.raises(ValueError):
        candidate.compare(baseline, faster[::-1])
    with pytest.raises(ValueError):
        candidate.compare(baseline, [dict(faster[0], span_gt=370), faster[1]])
