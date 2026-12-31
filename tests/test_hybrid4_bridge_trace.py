"""Offline trace controls. Synthetic frames stay inside each temporary test folder."""

import csv
from dataclasses import replace

import pytest

from rededa.export import anvil
from tools.hybrid4 import bridge_trace as bt, cold, lab_io as io, meter
from tools.hybrid4.bridge_trace_gt import _frame, _schedule
from tools.weave3_micro.model import Fixture


def _fixture():
    pins = [(i, 70, 1) for i in range(11)]
    lamps = [(i, 71, 1) for i in range(9)]
    regs = [(40 + i * 4, 64, 0) for i in range(17)]
    sides = [(40 + i * 4, 64, 1) for i in range(17)]
    cmps = [(i, 68, 0) for i in range(5)]
    blocks = {p: "lever" for p in pins}
    blocks.update({p: "redstone_lamp" for p in lamps})
    blocks.update({p: "comparator" for p in cmps})
    blocks.update({p: "repeater[facing=west]" for p in regs})
    blocks.update({p: "repeater[facing=south]" for p in sides})
    blocks.update({(x - 1, y, z): "comparator[facing=west]" for x, y, z in regs[:8]})
    ports = {name: (q,) for name, q in zip(("packed_a", "packed_i", "bus_x", "bus_t"), cmps)}
    spec = bt.Spec(regs[:8], regs[8:], dict(convert=cmps, register=regs + sides), ports)
    vectors = []
    for data, previous, result in (
        ("110000111", "0" * 9, "001100000"),
        ("111001000", "001100000", "111011101"),
    ):
        for i, suffix in enumerate(("00", "10", "00", "01", "00")):
            vectors.append((data + suffix, previous if i < 3 else result))
    b = Fixture(blocks, pins, lamps, vectors, 96, dict(delay_rt=16), group=5)
    return b, spec, regs, sides, cmps


def _image(board, regs, sides, cmps, pins, held, front):
    states = {p: meter.normal(s) for p, s in board.blocks.items()}
    signals = {}
    for points, bits, field in ((board.inputs, pins, "powered"), (board.outputs, held, "lit")):
        for q, value in zip(points, bits, strict=True):
            states[q] = anvil._state(board.blocks[q], {field: str(value == "1").lower()})
    for i, bit in enumerate(front + held):
        closed = pins[-2 if i < 8 else -1] == "0"
        signals[regs[i]] = 15 * int(bit)
        signals[sides[i]] = 15 * int(closed)
        states[regs[i]] = anvil._state(
            "repeater",
            dict(facing="west", powered=str(bit == "1").lower(), locked=str(closed).lower()),
        )
        states[sides[i]] = anvil._state(
            "repeater", dict(facing="south", powered=str(closed).lower())
        )
    a, b = int(pins[3::-1], 2), int(pins[7:3:-1], 2)
    for q, value in zip(cmps, (a, b, a, b if pins[-3] == "1" else a, 7), strict=True):
        signals[q] = value
        states[q] = anvil._state("comparator", dict(powered=str(bool(value)).lower()))
    for (x, y, z), bit in zip(
        regs[:8], pins[:4] + (pins[4:8] if pins[-3] == "1" else pins[:4]), strict=True
    ):
        q = x - 1, y, z
        signals[q] = 15 * int(bit)
        states[q] = anvil._state("comparator", dict(facing="west", powered=str(bit == "1").lower()))
    return states, signals


def _csv(path, header, rows):
    with path.open("w", encoding="ascii", newline="") as fp:
        out = csv.writer(fp)
        out.writerow(header.split())
        out.writerows(rows)


def _replay(folder, fault=""):
    b, spec, regs, sides, cmps = _fixture()
    if fault == "park_high":
        for phase, suffix in enumerate(("00", "10", "00", "01", "00")):
            b.vectors.append(("1" * 9 + suffix, "111011101" if phase < 3 else "1" * 9))
        b.vectors.extend([("0" * 11, "1" * 9)] * 10)
    order, locks = cold._pins(b)
    points = order + locks
    if fault == "binary_with_strength":
        spec = replace(spec, buses={})
    cfg = {"levelTrace": spec.settings(b, order, locks, "observe")}
    front = "0" * 8
    initial = _image(b, regs, sides, cmps, "0" * 11, "0" * 9, front)

    def code(frame, j):
        q = points[j]
        status, lvl = frame
        return lvl[q] | (16 if anvil._parse(status[q])[1].get("locked") == "true" else 0)

    rows = [(30, -1, " ".join(f"{j}={code(initial, j):x}" for j in range(len(points))), "0 0 0")]

    def arrival(p):
        if fault == "distance" and p in order:
            if p in cmps[:2]:
                return 1
            if p in cmps[2:4]:
                return 3
            return 5
        return 6

    clock = []
    frames = []
    old = initial
    for i, (d, h) in enumerate(b.vectors):
        if i == 1:
            front = "11000011"
        if i == 6:
            front = "11101110"
        if i == 11:
            front = "1" * 8
        new = _image(b, regs, sides, cmps, d, h, front)
        start = 31 + 12 * i
        frames.append((start, old, new))
        for dt in range(12):
            delta = ""
            if dt == 6 or fault == "distance":
                delta = " ".join(
                    f"{j}={code(new, j):x}"
                    for j in range(len(points))
                    if arrival(points[j]) == dt and code(old, j) != code(new, j)
                )
            if i == 5 and dt == 3 and fault == "amplitude":
                delta = "0=5"
            if i == 5 and dt in (3, 4) and fault == "internal":
                delta = "4=5" if dt == 3 else "4=7"
            if i == 2 and dt == 1 and fault == "wrong_phase":
                delta = "0=6"
            if i == 3 and dt == 1 and fault == "missing_watch":
                delta = "0=0"
            if i == 6 and dt == 6 and fault == "lost_level":
                delta = " ".join(
                    x for x in delta.split() if int(x.split("=")[0]) != points.index(regs[2])
                )
            if i == 1 and dt == 3 and fault == "omitted_frame":
                continue
            calls = "0 2 1" if i == 1 and dt == 4 and fault == "calls" else "0 1 1"
            rows.append((start + dt, i, delta, calls))
            clock.append((start + dt, i, 2))
        old = new
    if fault == "extra_frame":
        rows.append(rows[-1])
    _csv(folder / "levels.csv", "gt vector delta calls", rows)
    _csv(folder / "wallclock.csv", "gt segment neighbor_calls", clock)
    watch = bt.Tracker(folder, b, spec, points, cfg)
    watch.start(initial[0], 30, None)
    for i, (start, old, new) in enumerate(frames):
        for p in b.blocks:
            if old[0][p] != new[0][p]:
                watch.note(p, start + arrival(p), old[0][p], new[0][p])
        if i == 2 and fault == "same_gt":
            p = regs[1]
            stable = new[0][p]
            changed = stable.replace("powered=true", "powered=false")
            watch.note(p, start + 7, stable, changed)
            watch.note(p, start + 7, changed, stable)
        watch.sample(i, dict(start_tick=start, sample_tick=start + 11), *b.vectors[i], *new)
    return watch.result(len(clock) * 2)


def test_directional_bus_lock_and_per_gt_call_witness(tmp_path):
    summary = _replay(tmp_path)
    assert summary["transfers"] == 2 and summary["traced_gt"] == 120
    assert summary["measured_neighbor_calls"] == 240
    assert summary["active_neighbor_calls"] == 240 and summary["parking_neighbor_calls"] == 0
    assert summary["pair_selector_coverage"] == [2] and not summary["all_combinations"]
    assert summary["boundary_levels"]["packed_a"] == [[3, 7]]
    assert summary["boundary_edges"] == dict(packed_a=2, packed_i=2, bus_t=2, bus_x=2)
    assert summary["sections"]["convert"]["calls_per_transfer"] == 60
    assert summary["delay"]["packed_a"]["max_rt"] == 3
    assert len(summary["adc_outputs"]) == 8
    assert summary["delay"]["setup_to_adc_t"]["max_rt"] == 3
    assert summary["register_edges"]["sample"] > 0 and summary["register_edges"]["commit"] > 0
    assert summary["extra_register_edges"] == summary["extra_analog_edges"] == 0


def test_zeroing_all_analog_ports_during_parking_keeps_both_banks_locked(tmp_path):
    row = _replay(tmp_path, "park_high")
    assert row["transfers"] == 3 and row["traced_gt"] == 25 * 12
    assert row["delay"]["sample_close"]["events"] == 3 * 8
    assert row["delay"]["commit_close"]["events"] == 3 * 9
    assert row["sections"]["convert"]["calls_per_transfer"] == 60
    assert row["measured_neighbor_calls"] == 25 * 12 * 2
    assert (
        row["active_neighbor_calls"] == 15 * 12 * 2 and row["parking_neighbor_calls"] == 10 * 12 * 2
    )
    assert row["calls_per_transfer"] == 120
    assert row["extra_analog_edges"] == row["extra_register_edges"] == 0


def test_same_lane_encoder_link_and_decoder_delays_are_measured_separately(tmp_path):
    delay = _replay(tmp_path, "distance")["delay"]
    assert delay["packed_i"]["max_gt"] == 1
    assert delay["packed_i_to_bus_t"]["max_gt"] == 2
    assert delay["packed_a_to_bus_x"]["max_gt"] == 2
    assert delay["bus_x_to_adc_x"]["max_gt"] == 2
    assert delay["setup_to_adc_t"]["max_gt"] == 5


def test_unregistered_strength_cannot_be_disguised_as_a_binary_reference(tmp_path):
    with pytest.raises(ValueError, match="unregistered analog signal"):
        _replay(tmp_path, "binary_with_strength")


def test_internal_nonzero_transients_are_counted_without_changing_the_port_contract(tmp_path):
    plain = _replay(tmp_path)
    transient = _replay(tmp_path, "internal")
    assert transient["nonzero_strength_changes"] == plain["nonzero_strength_changes"] + 2
    assert (
        transient["sections"]["convert"]["probe_edits"][0]
        == plain["sections"]["convert"]["probe_edits"][0] + 2
    )


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("same_gt", "sub-GT glitch"),
        ("omitted_frame", "reordered GT"),
        ("extra_frame", "partial trace"),
        ("amplitude", "wrong level"),
        ("wrong_phase", "wrong level"),
        ("calls", "misattributed neighbor"),
        ("missing_watch", "unwitnessed powered"),
        ("lost_level", "disagrees with block watch"),
    ],
)
def test_bad_transitions_and_partial_evidence_cannot_be_hidden_by_a_correct_final_sample(
    tmp_path, fault, reason
):
    with pytest.raises(ValueError, match=reason):
        _replay(tmp_path, fault)


def test_lock_selection_and_observation_scripts_are_closed_over_real_contacts():
    board, spec, regs, sides, cmps = _fixture()
    probes, locks = cold._pins(board)
    assert spec.settings(board, probes, locks, "cold")["probeCount"] == len(probes) + len(locks)
    for bad in (
        replace(spec, sample=[sides[0], *regs[1:8]]),
        replace(spec, sections={"a": cmps, "b": [cmps[0]]}),
        replace(spec, buses={**spec.buses, "packed_a": [cmps[1]]}),
    ):
        with pytest.raises(ValueError):
            bad.settings(board, probes, locks, "cold")
    regular = io.source(board, probes + locks)[1]
    blind = io.source(board, probes + locks, observe=True)[1]
    assert "observe " not in regular and "test " in regular
    assert "test " not in blind and "observe " in blind
    assert [row for row in blind.splitlines() if row.startswith("observe ")] == [
        "observe " + d for d, _ in board.vectors
    ]
    assert _schedule(board) == {0, 1}
    changed = replace(board, vectors=[*board.vectors])
    changed.vectors[2] = changed.vectors[1]
    with pytest.raises(ValueError, match="waveform"):
        _schedule(changed)


@pytest.mark.parametrize("delta", ["0=2 0=3", "0=10", "0=2 1=1", "1=f 0=1", "0=0", "2=0", "0=02"])
def test_malformed_redundant_and_unordered_changes_fail(delta):
    row = dict(gt="1", vector="0", delta=delta, calls="0 0")
    with pytest.raises(ValueError):
        _frame(iter([row]), 1, 0, [0, 0], 2, 1)
