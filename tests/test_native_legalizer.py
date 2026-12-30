"""Independent integer and voxel checks for the native redstone legalizer."""

from __future__ import annotations

import builtins
import itertools
import json
import random
from copy import deepcopy
from pathlib import Path
from time import monotonic
from zipfile import ZipFile

import pytest

from benchmarks.reference import narrow
from minechip.paths import PROCESS
from rededa import checkpoint, fabric, legalize, lvs, negotiated, sat_route, voxel
from rededa.track_constraints import TrackConstraints


ROOT = Path(__file__).resolve().parents[1]


def _holds(rules, model):
    return all(
        any(max(model[v] for v in a) < min(model[v] for v in b) for a, b in group)
        for group in rules
    )


def test_track_solver_matches_exhaustive_integer_oracle():
    rng = random.Random(12011)
    counts = [0, 0]
    for _ in range(240):
        n = rng.randrange(2, 6)
        f = TrackConstraints(monotonic() + 10)
        for i in range(n):
            low = rng.randrange(2)
            high = low + rng.randrange(0, 4)
            f.var(low, high, rng.randint(low, high))
        rules = []
        for _ in range(rng.randrange(1, 10)):
            choices = []
            for _ in range(rng.randrange(1, 5)):
                terms = rng.sample(range(n), rng.randrange(2, min(n, 4) + 1))
                mid = rng.randrange(1, len(terms))
                choices.append((terms[:mid], terms[mid:]))
            f.disjoin(*choices)
            rules.append(choices)
        expected = any(
            _holds(rules, assignment)
            for assignment in itertools.product(
                *(range(a, b + 1) for a, b in zip(f.low, f.high, strict=True))
            )
        )
        result = f.solve()
        counts[expected] += 1
        assert bool(result) == expected
        if expected:
            assert _holds(rules, result)
    assert all(counts)


def test_impossible_track_coloring_and_incremental_witness():
    f = TrackConstraints(monotonic() + 5)
    a, b, c, d = [(f.var(0, 2, 1),) for _ in range(4)]
    for i, j in itertools.combinations((a, b, c), 2):
        f.disjoin((i, j), (j, i))
    first = f.solve()
    assert sorted(first[:3]) == [0, 1, 2]
    for i in (a, b, c):
        f.disjoin((i, d), (d, i))
    assert f.solve(first) is None
    assert f.solve() is None


class _Seeded(negotiated.Packed):
    """Use a deliberately colliding seed without invoking a native compiler."""

    def route(self, iters):
        self.coord = dict.fromkeys(self.keys, 0)
        self.spans = {k: self.span(k) for k in self.keys}
        self.place_unused()
        self.collisions = len(legalize.conflicts(self))
        self.length = sum(s.hi - s.lo + 1 for s in self.spans.values())


def _pair(nx=3, nz=3, *, inverted=(False, True)):
    c = fabric.Circuit(inputs={"a": 1, "b": 2}, state={}, clock=None)
    c.gates = {3 + i: fabric.Gate((1, 2), inv) for i, inv in enumerate(inverted)}
    c.outputs = {f"y{i}": k for i, k in enumerate(c.gates)}
    return _Seeded(fabric.plan(c), nx, nz, padding=0, diagnose=True)


def _tiny_routes(nx, nz, inverted, radius):
    """Enumerate two complete input buses, two collectors and their exits."""
    for a, b, x, y, s, t in itertools.product(
        range(nz), range(nz), range(nx), range(nx), range(nz), range(nz)
    ):
        # Both gates read both inputs. The two input tracks must be
        # different, as must the two overlapping collector tracks.
        if a == b or x == y or max(a, b, x, y) > radius:
            continue
        if any(
            abs(p - int(inv)) > radius or (inv and min(a, b) <= p <= max(a, b))
            for p, inv in zip((s, t), inverted, strict=True)
        ):
            continue
        yield (a, b, x, y, s, t)


@pytest.mark.parametrize("nx,nz", [(2, 2), (3, 2), (2, 3), (3, 4)])
@pytest.mark.parametrize("inverted", list(itertools.product((False, True), repeat=2)))
@pytest.mark.parametrize("radius", [0, 1, 2])
def test_grid_with_torch_exits_vs_exhaustive_routes(nx, nz, inverted, radius):
    p = _pair(nx, nz, inverted=inverted)
    routes = set(_tiny_routes(nx, nz, inverted, radius))
    if not routes:
        before = (p.coord.copy(), p.spans.copy(), p.turn.copy(), p.length, p.collisions)
        with pytest.raises(negotiated.Congested):
            sat_route.legalize(p, radius)
        assert before == (p.coord, p.spans, p.turn, p.length, p.collisions)
        return
    assert sat_route.legalize(p, radius) is p
    p.validate()
    actual = (*p.coord.values(), p.spans[1, 3].launch, p.spans[1, 4].launch)
    assert actual in routes
    assert p.collisions == 0
    assert p.length == sum(s.hi - s.lo + 1 for s in p.spans.values())


@pytest.mark.parametrize("solver", ["minisat22", "glucose42"])
def test_removed_solver_names_are_rejected(solver):
    with pytest.raises(ValueError, match="unsupported"):
        sat_route.legalize(_pair(), 2, solver=solver)


def test_native_repair_without_pysat_replays_and_extracts(monkeypatch):
    original = builtins.__import__

    def guard(name, *args, **kwargs):
        if name.split(".")[0] == "pysat":
            pytest.fail("solver attempted to import PySAT")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guard)
    p = _pair()
    sat_route.legalize(p, 2, solver="native")
    assert p.sat_stats["solver"] == "native-interval"
    assert p.sat_stats["cuts"] > 0
    raw = checkpoint.encode(p, "factor", "early", 0)
    restored = negotiated.Packed(p.plan, *raw["grid"], checkpoint=raw)
    assert (restored.coord, restored.spans) == (p.coord, p.spans)
    chip = voxel.Chip(restored, json.loads(PROCESS.read_bytes()))
    phy = lvs.extract(vars(chip), chip.blocks)
    for a, b in itertools.product((0, 1), repeat=2):
        result = phy.values({"a": a, "b": b})["outputs"]
        assert result == {"y0": a & b, "y1": 1 - (a & b)}


def test_local_window_freezes_remote_geometry_and_preserves_fixed_taps():
    p = _pair(inverted=(False,))
    p.fixed[0, 1] = 0
    old = deepcopy(p)
    details = narrow.repair(p, radius=1, reach=0, depth=0)
    assert details["center"] == [0, 0, 0]
    assert p.coord[0, 1] == 0 and p.coord[0, 2] == 1
    assert p.coord[1, 3] == old.coord[1, 3]
    assert p.spans[1, 3].launch == old.spans[1, 3].launch
    assert p.sat_stats["frozen_shapes"] >= 1
    p.validate()


def test_every_fixed_conflict_and_timeout_leave_input_untouched():
    p = _pair(inverted=(False,))
    p.fixed = p.coord.copy()
    before = (p.coord.copy(), p.spans.copy(), p.turn.copy())
    with pytest.raises(negotiated.Congested, match="unmovable"):
        sat_route.legalize(p, 2)
    with pytest.raises(TimeoutError):
        sat_route.legalize(p, 2, budget_s=0)
    with pytest.raises(ValueError, match="finite"):
        sat_route.legalize(p, 2, budget_s=float("nan"))
    with pytest.raises(ValueError, match="unsupported"):
        sat_route.legalize(p, solver="external")
    assert before == (p.coord, p.spans, p.turn)


@pytest.mark.parametrize(
    "fault", ["off-grid", "fraction", "bool", "missing", "frozen", "collision"]
)
def test_invalid_solver_result_never_reaches_the_placement(monkeypatch, fault):
    p = _pair(inverted=(False,))
    p.fixed[0, 1] = 0
    before = p.coord.copy(), p.spans.copy(), p.turn.copy(), p.length, p.collisions

    def corrupt(self, preferred=None):
        model = self.pref.copy()
        if fault == "missing":
            return model[:-1]
        if fault == "off-grid":
            model[1] = 10**6
        elif fault == "fraction":
            model[1] = 0.5
        elif fault == "bool":
            model[1] = True
        elif fault == "frozen":
            model[0] = 1
        # For "collision" return the old placement even after a cut was added.
        return model

    monkeypatch.setattr(TrackConstraints, "solve", corrupt)
    with pytest.raises(ValueError, match="track solver"):
        sat_route.legalize(p, 2)
    assert before == (p.coord, p.spans, p.turn, p.length, p.collisions)


@pytest.mark.parametrize("window", [(-1, 0), (1, -1), (0, True), "*", (1, 2, 3)])
def test_invalid_conflict_windows_never_expand_the_search(window):
    with pytest.raises(ValueError, match="window"):
        sat_route.legalize(_pair(), 2, window=window)


def test_validation_exceeding_deadline_does_not_publish(monkeypatch):
    p = _pair()
    before = p.coord.copy(), p.spans.copy(), p.turn.copy(), p.length, p.collisions
    validate = _Seeded.validate
    expired = False

    def late_validate(self):
        nonlocal expired
        validate(self)
        expired = True

    def check_time(self):
        if expired:
            raise TimeoutError("deadline at publication")

    monkeypatch.setattr(_Seeded, "validate", late_validate)
    monkeypatch.setattr(TrackConstraints, "check_time", check_time)
    with pytest.raises(TimeoutError, match="publication"):
        sat_route.legalize(p, 2)
    assert before == (p.coord, p.spans, p.turn, p.length, p.collisions)


def test_exhaustion_after_deadline_cannot_claim_infeasibility(monkeypatch):
    p = _pair()
    expired = False

    def after_budget(self, preferred):
        nonlocal expired
        expired = True
        return None

    def check_time(self):
        if expired:
            raise TimeoutError("expired before proving infeasibility")

    monkeypatch.setattr(TrackConstraints, "solve", after_budget)
    monkeypatch.setattr(TrackConstraints, "check_time", check_time)
    with pytest.raises(TimeoutError, match="infeasibility"):
        sat_route.legalize(p, 2)


def test_unused_input_still_has_a_landing_site():
    c = fabric.Circuit(inputs={"a": 1, "b": 2, "nc": 3}, state={}, clock=None)
    c.gates[4] = fabric.Gate((1, 2))
    c.outputs["y"] = 4
    p = _Seeded(fabric.plan(c), 3, 3, padding=0, diagnose=True)
    sat_route.legalize(p, 1)
    nc = p.spans[0, 3]
    assert 0 <= nc.lo == nc.hi == nc.launch < 3
    p.validate()


def test_serv_counter_perturbed_route_closes_in_place():
    """Optional 5,947-track scale case. Checkpoints are local lab evidence."""
    path = ROOT / "benchmarks/compaction/data/serv-adaptive.zip"
    if not path.is_file():
        pytest.skip("requires the local SERV adaptive experiment archive")
    from rededa import rtl, selection

    with ZipFile(path) as archive:
        raw = json.loads(archive.read("route.json"))
        recipe = json.loads(archive.read("recipe.json"))
    files = [
        ROOT / "examples" / ("serv/rtl" if name.endswith(".v") else "board") / name
        for name in recipe["files"]
    ]
    g = rtl.read_design(files, recipe["top"], adder="auto", frontend=recipe.get("frontend", "slang"))
    plan = fabric.plan(selection.cover(g, raw["mapper"]), late=raw["schedule"])
    p = negotiated.Packed(plan, *raw["grid"], padding=raw["padding"], checkpoint=raw)
    rng = random.Random(2604)
    movable = [k for k in p.keys if k not in p.fixed and 1 < p.coord[k] < 58]
    rng.shuffle(movable)
    for k in movable[:25]:
        p.coord[k] += rng.choice((-1, 1))
    assert legalize.conflicts(p)
    prior = p.coord.copy()
    sat_route.legalize(p, 2, budget_s=5, window=(5, 1))
    assert not legalize.conflicts(p)
    assert all(p.coord[k] == x for k, x in p.fixed.items())
    assert max(abs(x - prior[k]) for k, x in p.coord.items()) <= 2
    assert p.sat_stats["frozen_shapes"] > 0
    checkpoint.encode(p, raw["mapper"], raw["schedule"], raw["padding"])
