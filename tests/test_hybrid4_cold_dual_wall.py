"""Offline controls for independent write-enable and capture wall witnesses."""

import csv

import pytest

from rededa.export import anvil
from tools.hybrid4 import cold, meter, wallclock
from tools.hybrid4.geometry import Tiles
from tools.weave3_micro.model import Fixture


# The pin order deliberately opposes spatial order. Two differently sized
# shafts switch separately, simultaneously, in opposite directions, and hold.
_SHAFTS = ((21, 17, (0, 8, 16)), (-9, 11, (-8, 0)))
_DRIVES = ("00", "00", "00", "01", "10", "00", "00", "11", "00", "01", "01", "00", "00", "00", "00")


def _wave(t, column, active, fault):
    """Generate changes from installed dimensions, independently of WallAudit.paths."""
    x, z, heights = _SHAFTS[column]
    head = max(heights) + 5
    yield 0, t.point(x - 4, z, head - 1), dict(powered=active)
    yield 2, t.point(x - 2, z, head - 1), dict(powered=active)
    yield 2, t.point(x - 1, z, head), dict(powered=active, open=active)
    for h in range(min(heights), head + 1):
        yield 2, t.point(x, z, h), dict(up=active)
    for h in heights:
        observer, bulb, reader = (t.point(x, z - off, h) for off in (1, 2, 3))
        yield 4, observer, dict(powered=True)
        yield 4, bulb, dict(powered=True, lit=active)
        yield 6, observer, dict(powered=False)
        yield 6, bulb, dict(powered=False)
        yield 6 + int(h == heights[0] and fault == "skew"), reader, dict(powered=active)
        if h == heights[0] and fault == "double":
            yield 8, bulb, dict(lit=not active)
            yield 9, bulb, dict(lit=active)


def _replay(path, fault=""):
    tiles = Tiles()
    for i, (x, z, taps) in enumerate(_SHAFTS):
        wallclock.install(tiles, x, z, taps, key=i)
    lamp = tiles.put(32, 2, "redstone_lamp")
    inputs = [tiles.pins[i] for i in (0, 1)]
    vectors = [(d, str(int(4 <= i < 7))) for i, d in enumerate(_DRIVES)]
    if fault == "unused":
        vectors = [(d[0] + "0", lights) for d, lights in vectors]
    elif fault == "unparked":
        vectors[9:] = [(d[0] + "1", lights) for d, lights in vectors[9:]]
    watches = sorted(set(tiles.blocks) - {lamp})
    board = Fixture(
        tiles.blocks, inputs, [lamp], vectors, 64, dict(delay_rt=12), group=3, watches=watches
    )
    indices = {p: j for j, p in enumerate([lamp, *watches])}
    readers = {tiles.point(x, z - 3, h): i for i, (x, z, taps) in enumerate(_SHAFTS) for h in taps}
    probes, locks = cold._pins(board)
    assert set(probes) == readers.keys() and not locks
    chunks = len(cold.chunks(cold.extent(tiles.blocks)))
    states = {p: meter.normal(raw) for p, raw in tiles.blocks.items()}
    frames, timing, samples = [], [], []
    events = [
        (1, -1, "READY", f"{chunks} chunks at BLOCK_TICKING"),
        (1, -1, "WAIT", "RELOAD"),
        (30, -1, "SETTLED", "elapsed=29, quiet=29, writes=0"),
    ]
    previous = ("00", "0")
    for i, (drive, lights) in enumerate(vectors):
        start = 31 + 32 * i
        events.append((start, i, "DRIVE", drive))
        changes = []
        for column in (0, 1):
            if drive[column] != previous[0][column]:
                changes.extend(_wave(tiles, column, drive[column] == "1", fault if i == 3 else ""))
        if i == 5 and fault == "crosstalk":
            # A two-tick WE pulse while only capture falls. Final state stays correct.
            observer = tiles.point(-9, 10, -8)
            changes.extend([(4, observer, dict(powered=True)), (6, observer, dict(powered=False))])
        if previous[1] != lights:
            changes.append((12, lamp, dict(lit=lights == "1")))
        for elapsed, p, updates in sorted(changes, key=lambda row: row[0]):
            kind, attrs = anvil._parse(states[p])
            states[p] = anvil._state(
                kind, {**attrs, **{k: str(v).lower() for k, v in updates.items()}}
            )
            detail = f"{p[0]}, {p[1]}, {p[2]} Block{{minecraft:{kind}}}{states[p][len(kind) :]}"
            events.append((start + elapsed, i, f"W{indices[p]}", detail))
        levels = {p: 15 * int(drive[readers[p]]) for p in probes}
        frames.append((states.copy(), levels))
        samples.append(
            (start + 31, drive, lights, lights, "".join(f"{v:x}" for v in levels.values()), "PASS")
        )
        timing.append(
            dict(
                start_tick=start,
                sample_tick=start + 31,
                elapsed_gt=31,
                quiet_gt=16,
                changes=len(changes),
            )
        )
        events.append((start + 31, i, "SAMPLE", "PASS elapsed=31 quiet=16"))
        previous = drive, lights
    events.append((start + 31, i, "COMPLETE", "all vectors"))
    for name, header, rows in (
        ("events.csv", "tick vector kind detail", events),
        ("samples.csv", "tick inputs expected observed cell_power_hex status", samples),
    ):
        with (path / name).open("w", encoding="ascii", newline="") as fp:
            out = csv.writer(fp)
            out.writerow(header.split())
            out.writerows(rows)
    return meter._events(
        path,
        board,
        timing,
        {"observed": "0"},
        1,
        0,
        len(timing),
        chunks,
        probes,
        None,
        reload=True,
        snapshot=frames.__getitem__,
    )[0]


def test_two_wall_cold_replay_keeps_each_pin_and_every_tap_independent(tmp_path):
    measured = _replay(tmp_path)
    assert measured["all_extra_edge_pairs"] == measured["all_outside_capture_edges"] == 0
    wall = measured["wall"]
    we, capture = wall["columns"]
    assert (we["pin"], capture["pin"]) == (1, 0)
    assert [len(c["taps"]) for c in (we, capture)] == [2, 3]
    assert [e["phase"] for e in we["edges"]] == [3, 4, 7, 8, 9, 11]
    assert [e["phase"] for e in capture["edges"]] == [4, 5, 7, 8]
    for column in (we, capture):
        for e in column["edges"]:
            assert e["high"] == (_DRIVES[e["phase"]][column["pin"]] == "1")
            assert e["posts_gt"] == [2] * len(column["posts"])
            assert e["taps_gt"] == [[4, 6, 4, 6, 4, 6]] * len(column["taps"])
    assert wall["max_tap_skew_gt"] == 0
    assert wall["observer_pulses"] == wall["bulb_toggles"] == 6 * 2 + 4 * 3


@pytest.mark.parametrize(
    "fault,why",
    [
        ("skew", "readback skew"),
        ("double", "lit changed"),
        ("crosstalk", "powered changed"),
        ("unused", "exercised and then parked low"),
        ("unparked", "exercised and then parked low"),
    ],
)
def test_finally_correct_lamps_cannot_hide_we_faults_during_capture(tmp_path, fault, why):
    with pytest.raises(ValueError, match=why):
        _replay(tmp_path, fault)
