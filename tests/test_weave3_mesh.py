"""Check physical trees, branch polarity, shared cells and a fresh native search."""

from collections import defaultdict
from copy import deepcopy
from itertools import product
import subprocess

import pytest

from rededa import fabric, lvs
from rededa.pnr import checkpoint, clock_blockages, mesh_detail, mesh_route, negotiated
from rededa.pnr.voxel import Chip
from rededa.synth import refine
from rededa.synth.packing import Span
from rededa.synth.weave import PDK, load_process


def _plan(circuit, rows):
    plan = fabric.Plan(circuit, rows, {}, {}, compact=True)
    plan.folded = plan.folded_routes = True
    plan.folding = {}
    return plan


def _wired(plan, anchors, mesh):
    class Fixed(negotiated.Packed):
        def route(self, iters):
            self.mesh = mesh
            self.mesh_pitch = 1
            self.coord, self.spans = {}, {}
            for key, (x, z) in anchors.items():
                lane, s = (x, z) if key[0] % 2 else (z, x)
                self.coord[key] = lane // 2
                t = s // 2
                self.spans[key] = Span(t, t, t, t)

    return Fixed(plan, 8, 7, padding=0)


def _merge(plane):
    c = fabric.Circuit({"a": 2, "b": 3}, {}, None, gates={4: fabric.Gate((2, 3))},
                       outputs={"result": 4})
    plan = _plan(c, [dict.fromkeys(c.sources), {}, {}, c.gates])
    poses = {(0, 2): (2, 2), (0, 3): (6, 2), (3, 4): (4, 2)}
    paths = {}
    for n in (2, 3):
        x = poses[0, n][0]
        paths[(0, n), (3, 4)] = tuple(
            [(x, h, 2) for h in range(plane + 1)] + [(4, h, 2) for h in range(plane, 6)]
        )
    return _wired(plan, poses, paths)


@pytest.mark.parametrize("plane", [1, 3, 5])
def test_early_negative_merge_is_a_real_and_after_the_common_lift(plane):
    pack = _merge(plane)
    chip = Chip(pack, load_process(PDK))
    extracted = lvs.extract(vars(chip), chip.blocks)
    assert len(chip.cells) == 1 and not chip.cells[0]["bypass"]
    assert len(chip.vias) == 5 + plane
    assert mesh_route.steps(pack) == extracted.stats["materials"]["repeater"] == 2
    assert extracted.stats["delay_rt"] == mesh_route.arc_rt(pack, (0, 2), (3, 4)) == 7
    for a, b in product((0, 1), repeat=2):
        assert extracted.values({"a": a, "b": b})["outputs"]["result"] == (a & b)


@pytest.mark.parametrize("plane", [2, 4])
def test_two_positive_rails_must_not_be_spliced_even_with_legal_lengths(plane):
    with pytest.raises(ValueError, match="positive-phase"):
        _merge(plane)


def _offset():
    c = fabric.Circuit({"a": 2}, {}, None, gates={3: fabric.Gate((2,))}, outputs={"q": 3})
    plan = _plan(c, [{2: None}, {}, c.gates])
    route = ((2, 0, 2), (5, 0, 2), (5, 1, 2), (5, 2, 2), (8, 2, 2), (8, 3, 2))
    return _wired(plan, {(0, 2): (2, 2), (2, 3): (8, 2)}, {((0, 2), (2, 3)): route})


def test_odd_track_escape_accounts_for_both_diodes_and_replays_in_blocks():
    pack = _offset()
    chip = Chip(pack, load_process(PDK))
    extracted = lvs.extract(vars(chip), chip.blocks)
    assert mesh_route.steps(pack) == extracted.stats["materials"]["repeater"] == 4
    assert extracted.stats["delay_rt"] == mesh_route.arc_rt(pack, (0, 2), (2, 3)) == 8
    for x in (3, 4):
        assert chip.blocks[x, chip.base, 2].startswith("repeater[")
        assert lvs.glass(chip.blocks[x, chip.base-1, 2])
    for bit in (0, 1):
        assert extracted.values({"a": bit})["outputs"] == {"q": bit}
    record = checkpoint.encode(pack, "factor", "weave3", 0)
    assert record["mesh"]["format"] == "weave/mesh-2"
    p = negotiated.Packed(pack.plan, *pack.grid, padding=0, checkpoint=record)
    assert p.mesh == pack.mesh and Chip(p, load_process(PDK)).blocks == chip.blocks
    record["mesh"]["paths"][0][-1] = "EUUeU"
    with pytest.raises(ValueError, match="mesh"):
        negotiated.Packed(pack.plan, *pack.grid, padding=0, checkpoint=record)
    damaged = chip.blocks.copy()
    damaged[4, chip.base, 2] = "repeater[facing=east]"
    with pytest.raises(lvs.RuleError):
        lvs.extract(vars(chip), damaged)


@pytest.mark.parametrize("bad", [(3, -1, 2), (4, 0, 2), (5, 1, 2), (5, 3, 2)])
def test_mesh_rechecks_physical_supports_and_riser_even_after_routing(monkeypatch, bad):
    pack = _offset()
    monkeypatch.setattr(clock_blockages, "clock_blockages", lambda _: {bad})
    with pytest.raises(ValueError, match="mesh"):
        pack.validate()


def test_folded_dependencies_ignore_siblings_and_bind_the_latest_physical_copy():
    c = fabric.Circuit({"d": 2}, {}, None)
    plan = _plan(c, [{2: None}, {}, {2: fabric.Gate((2,))}, {}, {3: fabric.Gate((2,))}])
    assert mesh_route.predecessors(plan)[4, 3] == ((2, 2),)
    plan.rows[4][4] = fabric.Gate((3,))
    with pytest.raises(ValueError, match="missing folded source"):
        mesh_route.predecessors(plan)
    plan.rows[4][4] = fabric.Gate((2, 2))
    with pytest.raises(ValueError, match="duplicate folded port"):
        mesh_route.predecessors(plan)


def _routed_cone():
    c = fabric.Circuit({"a": 2, "b": 3, "c": 4}, {}, None)
    c.gates = {5: fabric.Gate((2, 3), True), 6: fabric.Gate((3, 4)),
               7: fabric.Gate((5, 6)), 8: fabric.Gate((4, 5), True)}
    c.outputs = {"y": 7, "z": 8}
    plan = _plan(c, [dict.fromkeys(c.sources), {}, {5: c.gates[5]}, {6: c.gates[6]}, {},
                     {7: c.gates[7], 8: c.gates[8]}])
    fixed = {(0, 2): (2, 2), (0, 3): (6, 8), (0, 4): (8, 2),
             (5, 7): (2, 8), (5, 8): (8, 8)}

    def pins(p):
        for k, (x, z) in fixed.items():
            p.fixed[k], p.left[k] = (x, z) if k[0] % 2 else (z, x)

    pack = negotiated.Packed(plan, 11, 11, padding=0, pinout=pins, iters=64)
    return pack, fixed


def test_native_mesh_routes_both_axes_and_replays_a_logic_cone():
    pack, fixed = _routed_cone()
    assert not pack.collisions and pack.history[-1]["operation"] == "mesh"
    assert set(pack.mesh) == set(mesh_route.arcs(pack))
    for k, (x, z) in fixed.items():
        assert mesh_route.contact(pack, k) == (2*x, 2*k[0], 2*z)
    chip = Chip(pack, load_process(PDK))
    result = lvs.extract(vars(chip), chip.blocks)
    arrivals = defaultdict(int)
    for a, b in mesh_route.arcs(pack):
        arrivals[b] = max(arrivals[b], arrivals[a] + mesh_route.arc_rt(pack, a, b))
    assert max(arrivals.values()) == result.stats["delay_rt"]
    for a, b, c in product((0, 1), repeat=3):
        x = 1 - (a & b)
        actual = result.values({"a": a, "b": b, "c": c})["outputs"]
        assert actual == {"y": x & b & c, "z": 1 - (c & x)}
    changed = deepcopy(pack)
    changed.mesh.pop(next(iter(changed.mesh)))
    with pytest.raises(ValueError, match="connectivity"):
        changed.validate()


def _solve(data):
    home = refine.ROOT / "build/bin"
    return subprocess.run(refine.build_native(home), cwd=home, input=data,
                          capture_output=True, timeout=30)


def test_mesh_rewire_moves_only_the_free_contact_and_rechecks_prior_claims():
    pack, fixed = _routed_cone()
    before = mesh_route.encode(pack, 64)
    first = _solve(before)
    assert not first.returncode
    proposal = b"REWIRE\n" + first.stdout.partition(b"\n")[2]
    sites = mesh_detail.Sites(pack)
    k = 2, 5
    for pin in fixed:
        assert not sites.move(pin, avoid={sites.out[pin]})
    old = sites.out[k]
    assert sites.move(k, avoid={old}) and sites.out[k] != old
    candidate = mesh_route.encode(pack, 64)
    assert candidate != before
    answer = _solve(candidate + proposal)
    assert not answer.returncode
    mesh_route.decode(pack, answer.stdout)
    assert not pack.collisions
    pack.validate()
    chip = Chip(pack, load_process(PDK))
    result = lvs.extract(vars(chip), chip.blocks)
    assert result.values({"a": 1, "b": 0, "c": 1})["outputs"] == {"y": 0, "z": 0}
    for pin, (x, z) in fixed.items():
        assert mesh_route.contact(pack, pin) == (2*x, 2*pin[0], 2*z)


def test_native_mesh_rejects_malformed_shelf_and_continuation_records():
    pack = _offset()
    data = mesh_route.encode(pack, 4)
    bad = data.partition(b"SHELVES")[0] + b"SHELVES 0 2 0 0\n"
    result = _solve(bad)
    assert result.returncode and b"shelf height" in result.stderr
    for proposal in (b"0 1\n", b"-1 17\n", b"2 4 2\n", b""):
        result = _solve(data + b"REWIRE\n" + proposal)
        assert result.returncode and b"continuation" in result.stderr


def test_native_rechecks_a_glass_support_when_reusing_an_incumbent(monkeypatch):
    pack = _offset()
    shape = next(iter(pack.mesh.values()))
    nx, nz, _ = mesh_route._volume(pack)
    row = " ".join(str((h*nz + z)*nx + x) for x, h, z in shape)
    monkeypatch.setattr(clock_blockages, "clock_blockages", lambda _: {(3, -1, 2)})
    data = mesh_route.encode(pack, 32)
    response = _solve(data + b"REWIRE\n" + row.encode() + b"\n")
    assert not response.returncode
    pack.history = []
    mesh_route.decode(pack, response.stdout)
    assert not pack.collisions and shape != next(iter(pack.mesh.values()))
    pack.validate()
    assert _solve(data + b"MOBILE 1 0\n").returncode


def test_mobile_positions_require_the_two_correct_faces_and_polarity():
    pack, _ = _routed_cone()
    gate = 2, 5
    entering = pack.sources[gate][0], gate
    original = pack.mesh[entering]
    x, h, z = original[-1]
    pack.mesh[entering] = (*original[:-1], (x + 1, h, z))
    with pytest.raises(ValueError, match="orientation"):
        mesh_route._read_sites(pack)
    x, h, z = mesh_route.contact(pack, gate)
    pack.mesh[entering] = (*original[:-1], (x, h-1, z))
    with pytest.raises(ValueError, match="polarity"):
        mesh_route._read_sites(pack)


def test_a_source_may_branch_before_a_different_sinks_early_negative_merge():
    base = _merge(1)
    plan = base.plan
    plan.c.gates[5] = plan.rows[3][5] = fabric.Gate((2,))
    plan.c.outputs["copy"] = 5
    poses = {(0, 2): (2, 2), (0, 3): (6, 2), (3, 4): (4, 2), (3, 5): (2, 6)}
    paths = dict(base.mesh)
    paths[(0, 2), (3, 5)] = ((2, 0, 2), (2, 0, 4), *((2, h, 6) for h in range(6)))
    pack = _wired(plan, poses, paths)
    assert mesh_route._merges(pack)[(0, 2), (3, 4)] == 1
    chip = Chip(pack, load_process(PDK))
    result = lvs.extract(vars(chip), chip.blocks)
    for a, b in product((0, 1), repeat=2):
        assert result.values({"a": a, "b": b})["outputs"] == {"copy": a, "result": a & b}


def test_elevated_state_uses_only_its_own_launch_and_cannot_drive_an_earlier_gate():
    c = fabric.Circuit({"d": 2}, {"saved": 3}, "clk", gates={4: fabric.Gate((2, 3))})
    plan = _plan(c, [{2: None}, {}, {3: None}, c.gates.copy()])
    plan.state_layers = {3: 2}
    deps = mesh_route.predecessors(plan)
    assert deps[2, 3] == () and deps[3, 4] == ((0, 2), (2, 3))
    plan.rows[1][5] = fabric.Gate((3,))
    with pytest.raises(ValueError, match="missing folded source"):
        mesh_route.predecessors(plan)
    plan.rows[1].clear()
    plan.rows[0][3] = None
    with pytest.raises(ValueError, match="source rank"):
        mesh_route.predecessors(plan)


@pytest.mark.parametrize("bad", [{3: 1}, {3: 0}, {3: True}, {3: 4}, {2: 2}, {4: 2}])
def test_elevated_state_must_be_a_real_q_on_an_even_physical_rank(bad):
    c = fabric.Circuit({"a": 2}, {"r": 3}, "clk")
    plan = _plan(c, [{2: None}, {}, {3: None}, {4: fabric.Gate((3,))}])
    plan.state_layers = bad
    with pytest.raises(ValueError, match="elevated"):
        mesh_route.predecessors(plan)


def test_a_failed_detailed_approach_reopens_its_free_end_and_retries(monkeypatch):
    pack, fixed = _routed_cone()
    pack.history = []
    real_run = subprocess.run
    requests = []

    def run(command, **kwargs):
        requests.append(kwargs["input"])
        if len(requests) == 1:
            return subprocess.CompletedProcess(command, 1, b"", b"isolated mesh branch 0\n")
        return real_run(command, **kwargs)

    def move_one(sites):
        key = 2, 5
        return sites.move(key, radius=3, avoid={sites.out[key]})

    home = refine.ROOT / "build/bin"
    command = refine.build_native(home)
    monkeypatch.setattr(mesh_detail.Sites, "tighten", move_one)
    monkeypatch.setattr(mesh_route.subprocess, "run", run)
    assert mesh_route._detail(pack, 200, command, home)
    assert len(requests) == 2 and requests[0] != requests[1]
    assert [q["moved"] for q in pack.history if q["operation"] == "mesh_escape"] == [1]
    assert pack.collisions == 0
    for k, (x, z) in fixed.items():
        assert mesh_route.contact(pack, k) == (2*x, 2*k[0], 2*z)
    pack.validate()


@pytest.mark.parametrize("record", [
    b"SWITCHING 1 5\n",
    b"SWITCHING 2 0 -1\n",
    b"SWITCHING 2 65 0\n",
    b"SWITCHING 2 0\n",
])
def test_native_rejects_invalid_or_incomplete_switching_prices(record):
    response = _solve(mesh_route.encode(_offset(), 4) + record)
    assert response.returncode and b"mesh switching" in response.stderr


def test_switch_prices_are_optional_and_are_not_required_for_replay(monkeypatch):
    pack, _ = _routed_cone()
    assert len(pack.switching_prices) == len(pack.keys)
    priced = mesh_route.encode(pack, 64)
    assert b"\nSWITCHING " in priced
    measured = _solve(priced)
    assert not measured.returncode and b"switching blocks=" in measured.stderr
    replay = checkpoint.encode(pack, "factor", "weave3", 0)
    assert "switching_prices" not in replay and "switching_prices" not in replay["mesh"]

    # An existing helper may know how to route this mesh but predate
    # the optional objective. Retry only its specific protocol error.
    home = refine.ROOT / "build/bin"
    command = refine.build_native(home)
    requests = []
    real_run = subprocess.run

    def legacy(command, **kwargs):
        requests.append(kwargs["input"])
        if b"\nSWITCHING " in kwargs["input"]:
            return subprocess.CompletedProcess(command, 1, b"", b"unknown mesh continuation\n")
        return real_run(command, **kwargs)

    monkeypatch.setattr(mesh_route.subprocess, "run", legacy)
    response = mesh_route._search(pack, 64, command, home)
    assert not response.returncode
    assert requests == [priced, priced.partition(b"SWITCHING ")[0]]
    assert not pack.switching_prices and pack.history[-1]["operation"] == "mesh_legacy_prices"
    mesh_route.decode(pack, response.stdout)
    pack.validate()


def _oriented_gate(direction, rank):
    """One actual NAND between independent lever inputs and an output lift."""
    dx, _, dz = lvs.SIDE[direction]
    x, z = 6, 6
    a, b = x-2*dx, z-2*dz
    c = fabric.Circuit({"u": 2, "v": 3}, {}, None,
                       gates={4: fabric.Gate((2, 3), True), 5: fabric.Gate((4,))},
                       outputs={"q": 5})
    plan = _plan(c, [{2: None, 3: None}, *({} for _ in range(rank-1)),
                     {4: c.gates[4]}, {5: c.gates[5]}])

    class Physical(negotiated.Packed):
        def route(self, iters):
            self.mesh_pitch = 1
            self.mesh = {}
            self.coord, self.spans = {}, {}
            for n, sign in ((2, 1), (3, -1)):
                i, j = a+2*sign*dz, b+2*sign*dx
                self.coord[0, n] = j//2
                self.spans[0, n] = Span(i//2, i//2, i//2, i//2)
                self.mesh[(0, n), (rank, 4)] = (
                    *((i, h, j) for h in range(2*rank)), (a, 2*rank-1, b),
                )
            self.turn[rank, 4] = step = dx+dz
            self.coord[rank, 4] = self.coord[rank+1, 5] = 3
            self.spans[rank, 4] = Span(min(3, 3-step), max(3, 3-step), 3-step, 3)
            self.spans[rank+1, 5] = Span(3, 3, 3, 3)
            self.mesh[(rank, 4), (rank+1, 5)] = ((x, 2*rank, z), (x, 2*rank+1, z))

    return Physical(plan, 8, 7, padding=0)


@pytest.mark.parametrize(("direction", "rank"), [
    ("north", 1), ("south", 1), ("west", 2), ("east", 2),
])
def test_folded_inverter_leads_match_the_physical_gate_and_checkpoint(direction, rank):
    pack = _oriented_gate(direction, rank)
    dx, _, dz = lvs.SIDE[direction]
    assert mesh_route.contact(pack, (rank, 4), receive=True) == (6-2*dx, 2*rank-1, 6-2*dz)
    chip = Chip(pack, load_process(PDK))
    y = chip.stages[rank]["y"]
    wall = f"redstone_wall_torch[facing={direction}]"
    assert chip.blocks[6-dx, y-2, 6-dz] == chip.blocks[6, y-1, 6] == wall
    result = lvs.extract(vars(chip), chip.blocks)
    assert result.stats["materials"]["redstone_wall_torch"] == 2
    for u, v in product((0, 1), repeat=2):
        assert result.values({"u": u, "v": v})["outputs"] == {"q": 1-(u & v)}
    record = checkpoint.encode(pack, "factor", "weave3", 0)
    restored = negotiated.Packed(pack.plan, *pack.grid, padding=0, checkpoint=record)
    assert Chip(restored, load_process(PDK)).blocks == chip.blocks
    bad = chip.blocks.copy()
    del bad[6-dx, y-1, 6-dz]
    with pytest.raises(lvs.RuleError):
        lvs.extract(vars(chip), bad)
    bad = chip.blocks.copy()
    opposite = next(name for name, vec in lvs.SIDE.items() if vec == (-dx, 0, -dz))
    bad[6, y-1, 6] = f"redstone_wall_torch[facing={opposite}]"
    with pytest.raises(lvs.RuleError):
        lvs.extract(vars(chip), bad)


def test_folded_gate_rejects_a_blocked_cap_and_a_different_incoming_axis(monkeypatch):
    pack = _oriented_gate("south", 1)
    with monkeypatch.context() as scoped:
        scoped.setattr(clock_blockages, "clock_blockages", lambda _: {(6, 3, 5)})
        with pytest.raises(ValueError, match="clock distribution"):
            pack.validate()
    path = pack.mesh[(0, 3), (1, 4)]
    pack.mesh[(0, 3), (1, 4)] = (*path[:-1], (4, 1, 6))
    with pytest.raises(ValueError, match="endpoints"):
        pack.validate()
    pack.mesh[(0, 2), (1, 4)] = pack.mesh[(0, 3), (1, 4)]
    with pytest.raises(ValueError, match="orientation"):
        mesh_route._read_sites(pack)
