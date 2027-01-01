"""Bounded routing, physical equivalence, negative controls and portable replay."""

from __future__ import annotations

from copy import deepcopy
from itertools import product
from types import SimpleNamespace

import pytest

from rededa.pnr import io_package, io_package_shelf
from rededa.pnr.io_package_route import GLASS, METAL, Routing, _diode
from rededa.verify import hybrid_package, lvs
from tools.hybrid4 import lab_io as io, pad_alternatives as alt
from tools.hybrid4 import rim_escape as study, rim_escape_paths as paths, rim_escape_plan as plan
from tools.hybrid4.pad_alternatives_fixture import board as fixture
from tools.weave3_micro.meter import digest


EAST, SOUTH, NORTH = (1, 0, 0), (0, 0, 1), (0, 0, -1)


def _routing(*extra, edge=10, protected=()):
    pin = dict(
        kind="output",
        name="q",
        contact=[4, 70, 2],
        socket=[4, 70, 3],
        facing="north",
        source="logic",
    )
    cells = [
        [4, 70, 3, METAL],
        [4, 70, 2, _diode(NORTH)],
        [4, 69, 2, GLASS],
        [0, 68, 0, GLASS],
        [edge, 71, 10, GLASS],
        *extra,
    ]
    return Routing(
        dict(low=[0, 68, 0], high=[edge, 71, 10], distributed_io=True, blocks=cells, pads=[pin]),
        set(protected),
    )


def _choice(at, amount, original):
    p = (at, 70, 1)
    bid = alt.Offer(
        dict(points=[p], mode="route"),
        dict(facing="north"),
        {},
        set(),
        [],
        {},
        (amount, amount, 0, 3 * amount),
        frozenset((p,)),
        frozenset((p,)),
    )
    return paths.Choice(bid, "original" if original else "direct")


def test_exchange_requires_two_simultaneous_changes():
    # Each improving candidate claims the other old leg. Replacing either
    # individually is illegal, while the pair occupies two isolated sites.
    groups = [
        [_choice(2, 4, True), _choice(10, 2, False)],
        [_choice(10, 6, True), _choice(2, 4, False)],
    ]
    result, stats = plan._assign(groups, budget=64)
    assert all(not c.original for c in result)
    assert stats["selected"][:3] == (6, 0, 18)
    limited, report = plan._assign(groups, budget=1)
    assert report["limited"] and all(c.original for c in limited)
    groups[1] = [_choice(10, 6, True)]
    result, _ = plan._assign(groups, budget=64)
    assert all(c.original for c in result)


def test_both_pitch_orders_and_exact_per_port_ceiling():
    board = _routing()
    prior = SimpleNamespace(bid=SimpleNamespace(cost=(3, 3, 0, 8)))
    stats = {}
    routes = list(
        paths._paths(board, board.pads[0], EAST, prior, budget=100, variants=5, stats=stats)
    )
    assert {tuple(n for _, n in steps) for steps in routes} == {(2, 3), (3, 2)}
    prior.bid.cost = (2, 3, 0, 8)
    assert not list(
        paths._paths(board, board.pads[0], EAST, prior, budget=100, variants=5, stats=stats)
    )
    assert stats["status"] == "DISTANCE_BOUND"
    assert (4, 70, 2) in board.b and not board.removed


def test_idle_glass_reuse_preserves_core_and_claim():
    bed = (5, 69, 3)
    board = _routing([*bed, GLASS], edge=9)
    before = dict(board.b)
    prior = _choice(20, 3, True)
    original = deepcopy(board.pads)
    options = paths.offers(board, board.pads[0], prior, [], budget=80, variants=4)
    east = [c for c in options if not c.original and c.bid.pad["facing"] == "east"]
    assert east and east[0].beds == (bed,)
    assert bed in east[0].bid.claims and bed not in east[0].bid.additions
    assert east[0].bid.cost == (2, 2, 0, 5)
    assert before == board.b and board.pads == original
    plan._install(board, board.pads[0], east[0])
    assert board.b[bed] == GLASS and bed not in board.changed and bed not in board.removed


@pytest.mark.parametrize("state", ["protected", "observed", "wall", "reserved", "occupied"])
def test_non_idle_bed_never_borrowed(state):
    p = (5, 69, 3)
    cells = [[*p, METAL if state == "occupied" else GLASS]]
    if state == "observed":
        cells.append([5, 68, 3, "observer[facing=up]"])
    if state == "wall":
        cells.append([5, 69, 4, lvs.WALL])
    board = _routing(*cells, protected=(p,) if state == "protected" else ())
    assert not paths._price(board, (5, 70, 3), {p} if state == "reserved" else set())


def test_side_exit_never_deletes_the_inverting_source():
    torch = (5, 70, 3)
    raw = "redstone_wall_torch[facing=east]"
    board = _routing([*torch, raw], edge=9)
    paths._render(board, board.pads[0], EAST, ((SOUTH, 2), (EAST, 2), (EAST, 2)), set(), set())
    assert board.b[torch] == raw and torch not in board.changed
    assert board.routes[0]["delta_rt"] == 3 and tuple(board.routes[0]["contact"]) == (9, 70, 5)


def test_fresh_overlay_cannot_push_the_rim_across_a_chunk():
    r = _routing(edge=15)
    r.layout["core"] = dict(low=[0, 68, 0], high=[15, 71, 10])
    with pytest.raises(ValueError, match="another chunk"), paths.rim(r, EAST):
        pytest.fail("bad extension")
    assert r.high == (15, 71, 10)


def test_double_inverter_pickup_is_priced_when_direct_exit_is_blocked():
    torch = (5, 70, 3)
    raw = "redstone_wall_torch[facing=east]"
    board = _routing([*torch, raw], edge=13)
    prior = _choice(30, 7, True)
    options = paths.offers(board, board.pads[0], prior, [], budget=90, variants=5, extended=True)
    choice = next(c for c in options if c.method == "restored")
    # The first inverter stays in the die. Its delay is charged, but it
    # does not count as a material newly installed by the package.
    assert choice.bid.cost[:3] == (5, 4, 0)
    assert choice.bid.route["delay_rt"] == 6
    assert torch not in choice.bid.removals and torch not in choice.bid.additions


def test_only_transverse_aligned_tracks_may_share_a_side():
    a = _choice(2, 3, True)
    b = _choice(10, 3, True)
    proposed = _choice(3, 1, False)
    a.bid.additions[(2, 70, 1)] = (_diode(NORTH), "package_route")
    for raw, eligible in [
        (_diode(NORTH), True),
        (METAL, True),
        (_diode(EAST), False),
        ("redstone_wall_torch[facing=north]", False),
    ]:
        proposed.bid.additions[(3, 70, 1)] = (raw, "package_route")
        selected, _ = plan._assign([[a], [b, proposed]], budget=20, parallel=True)
        assert (selected[1] is proposed) == eligible
        guarded, _ = plan._assign([[a], [b, proposed]], budget=20, parallel=False)
        assert guarded[1] is b


def test_complete_output_bank_and_same_default_devices():
    bare = fixture()
    original = deepcopy(bare)
    source = io_package.package(bare)
    previous = io_package_shelf.route
    result, events = plan.package(bare)
    assert previous is io_package_shelf.route
    assert io_package.restore(result) == bare == original
    a, b = study._measure(bare, source), study._measure(bare, result)
    report = study.compare(a, b, events)
    assert report["status"] == "STATIC_REDUCTION"
    assert report["delta"]["active"] < 0 and report["earlier"]
    assert a["controls"] == b["controls"]
    assert all(max(p["delta"].values()) <= 0 for p in report["ports"])
    left, right = lvs.extract(bare), lvs.extract(result)
    for bits in product((0, 1), repeat=len(bare["inputs"])):
        drive = dict(zip(bare["inputs"], bits, strict=True))
        assert left.values(drive) == right.values(drive)
    broken = deepcopy(result)
    next(p for p in broken["io_package"]["routes"] if p["kind"] == "output")["delta_rt"] += 1
    with pytest.raises(ValueError):
        hybrid_package.audit(bare, broken)
    false_claim = deepcopy(events)
    false_claim["ports"][0]["selected"]["cost"] = (-1, -1, -1, -1)
    with pytest.raises(ValueError, match="physical chain"):
        study.compare(a, b, false_claim)


def test_released_perpendicular_suffix_is_the_actual_bound():
    # Keep the stock order after a bank turns, even when that order differs
    # from sorting old sockets. Never reconstruct an artificial straight base.
    bare = fixture()
    routing = Routing(bare, set())
    routing.run(turn=(2, EAST))
    source = io_package._finish(bare, routing, set(), False)
    rows = source["io_package"]["routes"]
    with plan.policy(rows) as events:
        result = io_package.package(bare)
    original = study._measure(bare, source)
    assert original["output_faces"] == {"north": 2, "east": 2}
    assert (
        study.compare(original, study._measure(bare, result), events)["status"]
        == "STATIC_REDUCTION"
    )


def test_name_agnostic_and_no_fallback_on_wrong_baseline():
    bare = fixture()
    newer = deepcopy(bare)
    names = {r["name"]: str(10 * len(bare["pads"]) - i) for i, r in enumerate(newer["pads"])}
    for p in newer["pads"]:
        p["name"] = names[p["name"]]
    newer["pads"].reverse()
    for k in ("inputs", "outputs"):
        newer[k] = {names[n]: v for n, v in reversed(newer[k].items())}
    assert plan.package(newer)[0]["blocks"] == plan.package(bare)[0]["blocks"]
    old = io_package_shelf.route
    with pytest.raises(RuntimeError, match="stock writer"), plan.policy([]):
        io_package.package(bare)
    assert io_package_shelf.route is old


def test_portable_fixture_rebuild_and_tampered_edit(tmp_path, monkeypatch):
    # Only the source-project admission step is stubbed in this tiny fixture.
    # Both package writers, the independent checker and replay run unmodified.
    src, archive = tmp_path / "fixture", tmp_path / "pack"
    src.mkdir()
    io.save(src / "layout.json", fixture())
    io.save(
        src / "signoff.json",
        dict(
            formal={"status": "PROVED"},
            physical_graph_sha256="fixture",
            bindings={"layout.json": digest(src / "layout.json")},
        ),
    )
    io.save(
        src / "closure.json",
        dict(
            status="LAYOUT_PROVED",
            physical_graph_sha256="fixture",
            signoff_sha256=digest(src / "signoff.json"),
        ),
    )
    monkeypatch.setattr(study.package_flow, "_parent", lambda source: None)
    first = study.run(archive, source=src)
    assert first["status"] == "STATIC_REDUCTION" and not first["scored"]
    src.rename(tmp_path / "detached")
    assert study.run(archive, replay=True) == first
    path = archive / "candidate-edits.json"
    edits = io.read(path)
    edits["appended"][0][3] = "air"
    io.save(path, edits)
    with pytest.raises(ValueError):
        study.run(archive, replay=True)
