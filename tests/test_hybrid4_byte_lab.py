"""Independent small electrical exposure. Does not start Minecraft or need build/."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

import pytest

from rededa.verify import ticks
from tools.hybrid4 import banked_voltage_gt as wave
from tools.hybrid4 import byte_lab, byte_lab_board as boards
from tools.hybrid4 import byte_lab_interfaces as modes, byte_lab_receiver as receiver
from tools.hybrid4 import byte_lab_trace as trace, byte_lab_vectors as v
from tools.hybrid4 import cold, lab


@pytest.fixture(scope="module")
def pair():
    return tuple(boards.Board(side) for side in "AB")


def test_public_workload_is_exact_and_equal(pair):
    stages, rows = v.cold(), v.timed()
    coverage = v.inventory(stages, rows)
    assert coverage["operations"] == 1610
    assert coverage["scored_phases"] == 3220
    assert rows[v.PREFIX - 1].words == (0,) * 8 and rows[-1].drive == "0" * 43
    assert [len(s) for s in stages] == [871, 873, 871, 873]
    assert len(pair[0].inputs) == len(pair[1].inputs) == 43
    a, b = pair
    assert len(a.probes) == len(b.probes) == 256
    assert len(a.q) == 256 and len(b.q) == 64
    assert len(b.electrodes) == len(set(b.electrodes.values())) == 784
    fixtures = [replace(x.fixture, vectors=[r.pins for r in rows]) for x in pair]
    header, _ = lab._prepare(
        fixtures,
        v.PREFIX,
        0,
        [x.probes for x in pair],
        [x.timed_probes(rows) for x in pair],
        3_000_000,
    )
    assert header["cycles"] == 3220
    for board in pair:
        parks = cold._check_stages(board.fixture, [[p.pins for p in s] for s in stages], 0)
        assert len(set(parks)) == 4
        assert (len(rows) * (1 + 2 * board.fixture.period_gt)) < 3_000_000
        assert all(len(s) * (1 + 2 * board.fixture.period_gt) < 1_000_000 for s in stages)
        assert "levelTrace" not in header["boards"][board.side]["config"]
        assert trace.settings(board)["levelTrace"]["mode"] == "cold"
        physical = [p for s in stages for p in (s[0], s[11], s[-1])]
        assert boards.verify_images(board, physical) == len(physical)


def test_all_masks_preserve_unselected_rows_and_bytes():
    words = tuple(0x10203040 + i for i in range(8))
    for mask in range(16):
        for row in range(8):
            new = v.update(words, 0x89ABCDEF, row, mask)
            for r, (before, after) in enumerate(zip(words, new, strict=True)):
                for j in range(4):
                    expected = 0x89ABCDEF if r == row and mask >> j & 1 else before
                    assert after >> (8 * j) & 255 == expected >> (8 * j) & 255
    for value in (-1, 16, True):
        with pytest.raises(ValueError):
            v.update(words, 0, 0, value)


def test_no_promotion_or_replacement_of_failed_direct_control():
    assert byte_lab.verdict({"A": [{"status": "REJECT"}], "B": [{"status": "CLOSED"}]}) == "REJECT"
    assert byte_lab.verdict({"A": [], "B": [{"status": "CLOSED"}]}) == "DEFER"
    assert byte_lab.verdict({"A": [{"status": "CLOSED"}], "B": [{"status": "CLOSED"}]}) == "READY"
    with pytest.raises(ValueError):
        byte_lab.verdict({"B": [{"status": "CLOSED"}]})


def test_independent_binary_q_miter_and_feedback_controls(pair, tmp_path):
    a, b = pair
    result = boards.prove_binary(a, tmp_path / "binary", replay=False)
    assert result["status"] == "PROVED" and result["checked_bits"] == 544
    assert boards.prove_binary(a, tmp_path / "binary", replay=True) == result
    assert trace.window("feedback", True, 10, 10, 10, 10) == [0, 10]
    assert trace.window("feedback", False, 10, 10, 10, 10) == []
    assert trace.window("write", True, 8, 10, 0, 0) == [10, 0]
    assert trace.window("write_gate", True, 8, 10, 15, 15) == [0, 15]
    assert trace.window("din", True, 8, 10, 2, 4) == [4]
    assert all(b.union[p][0] == "compare" for p in b.q.values())


def test_independent_receiver_does_not_replace_direct_masters(pair, tmp_path):
    for board in pair:
        before = board.blocks.copy()
        root = tmp_path / board.side
        result = receiver.certify(board, root, replay=False)
        assert result == receiver.certify(board, root, replay=True)
        assert result["increment_over_direct"] > 0 and result["added_input_bits"] == 1
        assert result["added_state_bits"] == 32 and result["settled_endpoint_bits"] == 128
        assert result["admission"] == "DEFER" and result["scored"] is False
        assert board.blocks == before
        changed = receiver.Receiver(board)
        changed.blocks[changed.late[0]] = "glass"
        with pytest.raises(ValueError):
            receiver.extract(changed)


def _waveforms(board, ops):
    """Build short synthetic delta fixtures from the native discrete-event engine."""
    devices = modes._source(board)
    edges = defaultdict(list)
    stamps, _ = wave._plan(board, ops, v.HALF_GT, full_clock=True)
    phases = [v.park((0,) * v.DEPTH), *v.apply(ops)]
    # The archived waveform drops CLK but retains RA. The actual observer
    # separately returns every lever to zero and checks a full quiet hold.
    release = 1 + 2 * len(ops) * v.HALF_GT
    stamps.extend(
        (release, p, 0)
        for p, pin in zip(board.inputs[:-1], phases[-1].drive[:-1], strict=True)
        if pin == "1"
    )
    phases.extend([v.park(phases[-1].words)] * 2)

    class Watch:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            edges[net.now].append((p, value))

    outcome = ticks.Network(devices, monitor=Watch(), trace_limit=2).run(
        [(gt + v.HALF_GT + 1, p, x) for gt, p, x in stamps], 1 + len(phases) * v.HALF_GT
    )
    assert not outcome["pending"]
    return phases, edges, devices


def _delta_fixture(folder, board, ops):
    phases, edges, devices = _waveforms(board, ops)
    states, expected = board.image(phases[0])
    probes = board.comparators + board.locks
    ids = {p: i for i, p in enumerate(probes)}
    table = dict(board.devices)
    flags = {p: trace._flags(states[p]) for p in probes}
    analog = set(board.comparators)
    live = {p: d.initial for p, d in devices.items()}
    locked_by = {driver: p for p, driver in board.lock_drivers.items()}
    notes = defaultdict(list)

    def full(p):
        return live[p] if p in analog else flags[p]

    with (
        (folder / "levels.csv").open("w", encoding="ascii", newline="\n") as out,
        (folder / "wallclock.csv").open("w", encoding="ascii", newline="\n") as clock,
    ):
        out.write("gt,vector,delta,calls\n")
        initial = " ".join(f"{j}={full(p):x}" for p, j in ids.items())
        out.write(f"1,-1,{initial},0 0\n")
        clock.write("gt,segment,neighbor_calls\n")
        for tick in range(2, len(phases) * v.HALF_GT + 2):
            i = (tick - 2) // v.HALF_GT
            prior = {}
            for pos, level in edges.get(tick, ()):
                impacted = [pos]
                if pos in locked_by:
                    impacted.append(locked_by[pos])
                for p in impacted:
                    if p in ids:
                        prior.setdefault(p, full(p))
                    if p not in table:
                        continue
                    bit = int(bool(level if p == pos else live[p]))
                    if p in board.lock_drivers:
                        lock = board.lock_drivers[p]
                        bit += 2 * int(bool(level if lock == pos else live[lock]))
                    after = table[p][bit]
                    if after != states[p]:
                        notes[i].append((p, tick, states[p], after))
                        states[p] = after
                    if p in ids:
                        flags[p] = trace._flags(after)
                live[pos] = level
            delta = " ".join(
                f"{ids[p]}={full(p):x}" for p in sorted(prior, key=ids.get) if prior[p] != full(p)
            )
            out.write(f"{tick},{i},{delta},0 0\n")
            clock.write(f"{tick},{i},0\n")
    return phases, notes, expected


def _exercise(folder, board, phases, notes, expected):
    reader = trace.Tracker(folder, board, phases)
    initial = board.image(phases[0])[0]
    for p in board.locks:
        expected[p] = trace._flags(initial[p]) & 15
    reader.start(initial, 1, expected)
    for i, phase in enumerate(phases):
        for p, tick, before, after in notes[i]:
            reader.note(p, tick, before, after)
        image, levels = board.image(phase)
        for p in board.locks:
            levels[p] = trace._flags(image[p]) & 15
        reader.sample(
            i,
            dict(start_tick=2 + i * v.HALF_GT, sample_tick=1 + (i + 1) * v.HALF_GT),
            *phase.pins,
            image,
            levels,
        )
    return reader.result(0)


@pytest.mark.parametrize("side", ["A", "B"])
def test_short_watched_physical_exposure(pair, tmp_path, side):
    board = pair["AB".index(side)]
    ops = [*v.operations()[:8], (0xFFF00001, 7, 7, 3), (0xFFF0F123, 7, 7, 8), (0, 0, 0, 0)]
    phases, notes, expected = _delta_fixture(tmp_path, board, ops)
    result = _exercise(tmp_path, board, phases, notes, expected)
    assert result["frames"] == 1 + len(phases) * v.HALF_GT
    if side == "B":
        assert result["status"] == "OBSERVED", result["first"]
        assert result["voltage_endpoints"] == 784 and result["nonzero_amplitude_edits"] > 0
    else:
        assert result["status"] == "REJECT" and result["extra"].get("output", 0) > 0
    path = tmp_path / "levels.csv"
    data = path.read_text(encoding="ascii")
    path.write_text(data.replace("2,0,", "1,0,", 1), encoding="ascii")
    with pytest.raises(ValueError, match="reordered"):
        _exercise(tmp_path, board, phases, notes, expected)


def test_single_observation_is_blind_and_contains_the_original_rejection(pair, tmp_path):
    import shutil
    from tools.hybrid4 import byte_lab_observe as one, lab_io as io
    from tools.weave3_micro.meter import digest

    root = tmp_path / "source"
    root.mkdir()
    coverage = one.workload()
    assert [r.pins for r in coverage[1:17]] == [p.pins for p in v.apply(v.operations()[:8])]
    assert len(coverage) == 99 and all(not p.rising for p in coverage[-2:])
    for board in pair:
        side = board.side
        f = root / f"board-{side}.json"
        io.freeze(f, byte_lab._path_identity(board), False)
    selection = dict(
        base=io.BASE,
        game="Java 26.4",
        protocol="asynchronous_direct",
        boards={k: digest(root / f"board-{k}.json") for k in "AB"},
        roles={"operations_sha256": io.sha(v.operations())},
        screen={
            k: {"receipt": {"status": status}}
            for k, status in (("aligned", "DEFER"), ("rejected", "REJECT"))
        },
    )
    io.freeze(root / "selection.json", selection, False)
    probe = tmp_path / "observe"
    probe.mkdir()
    board, phases, current, bounds, air, configuration, script = one._setup(probe, "B", root, False)
    assert configuration["levelTrace"]["probeCount"] == 1296
    assert len({p.lamps for p in phases}) > 16
    assert len(board.blocks) == len(current.blocks)
    assert all(
        len(line.split()) == 2 for line in script.splitlines() if line.startswith("observe ")
    )
    assert not any(line.startswith(("test ", "program ")) for line in script.splitlines())
    shutil.copyfile(root / "board-A.json", probe / "board-B.json")
    with pytest.raises(ValueError, match="signed pair"):
        one._setup(probe, None, None, True)


def test_unauthorized_timing_without_two_closed_sides(tmp_path):
    from tools.hybrid4 import lab_io as io

    root = tmp_path / "cold-A-001"
    root.mkdir()
    io.freeze(root / "failed.json", dict(stage=0, captured={}, completed=[]), False)
    assert byte_lab._receipt(root, verify_failed=True)["status"] == "FAILED"
    (root / "stage0").mkdir()
    (root / "stage0/bogus.csv").write_text("new", encoding="ascii")
    with pytest.raises(ValueError, match="altered failed"):
        byte_lab._receipt(root, verify_failed=True)
    (tmp_path / "cold-A-003").mkdir()
    with pytest.raises(ValueError, match="renumbered"):
        byte_lab._attempts(tmp_path, "A")


def test_two_aperture_meter_charges_whole_transaction(tmp_path):
    from tools.hybrid4.byte_lab_meter import transaction

    empty = v.park((0,) * 8)
    opening = v.Phase(0, 0, 1, 0, False, (0, 1, 0, 0, 0, 0, 0, 0))
    closing = replace(opening, words=(0,) * 8, rising=True)
    phases = [empty] * v.PREFIX + [opening, closing, empty]
    n = v.PREFIX
    with (
        (tmp_path / "timing.csv").open("w", encoding="ascii") as timing,
        (tmp_path / "activity.csv").open("w", encoding="ascii") as activity,
    ):
        timing.write("vector,start_tick,sample_tick\n")
        activity.write("vector,neighbor_calls\n")
        for i in range(len(phases)):
            timing.write(f"{i},{20 * i},{20 * i + 19}\n")
            activity.write(f"{i},15\n")
    (tmp_path / "events.csv").write_text(
        "tick,vector,kind,detail\n"
        f'{20 * n + 6},{n},W0,"0, 0, 0 Block{{minecraft:redstone_lamp}}[lit=true]"\n'
        f'{20 * n + 30},{n + 1},W0,"0, 0, 0 Block{{minecraft:redstone_lamp}}[lit=false]"\n',
        encoding="ascii",
    )
    run = dict(
        cycles=2,
        warmup=n,
        neighbor_calls=30,
        ticks=40,
        output_edges=2,
        extra_edge_pairs=0,
        capture_delay_rt=3,
        take="synthetic",
        board="A",
        peak_per_gt=12,
        gt_per_s=400,
        elapsed_ns=10**8,
    )
    report = transaction(tmp_path, run, phases)
    assert report["transactions"] == 1 and report["hz"] == 10
    assert report["first_drive_to_lamp_rt"] == 13 and report["phase_calls"] == [15, 15]
    assert report["rise_to_lamp_rt"] == report["setup_to_lamp_rt"] == 3
    with pytest.raises(ValueError, match="whole operations"):
        transaction(tmp_path, dict(run, ticks=39), phases)
