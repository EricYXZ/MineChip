"""Small anonymous slot, phase, timing, ownership and mutation checks."""

from dataclasses import replace
from hashlib import sha256
import json

import pytest

from tools.hybrid4 import mesh_cluster as model
from tools.hybrid4 import mesh_cluster_audit as audit
from tools.hybrid4 import mesh_cluster_place as place
from tools.hybrid4.mesh_cluster_screen import _geometry, evidence
from tools.hybrid4.mesh_cut_request import Archive


def fixture(second=1):
    """Two crossed arms and a shared, independently pinned capture control."""
    depth = max(2, second + 1)
    rows = [f"MESH 21 5 {depth} 7 6 0 58 17", "0 0 0 0 0", "0 20 0 20 0",
            "1 20 2 20 2", f"{second} 0 2 0 2", f"{depth} 0 4 0 4",
            f"{depth} 20 4 20 4", f"{depth} 10 4 10 4",
            "0 2", "1 3", "2 4", "3 5", "2 6", "3 6",
            "SHELVES" + " 0" * (2 * depth), "MOBILE 2 2 3", "SWITCHING 7 3 4 6 8 1 1 1"]
    archive = Archive.decode(("\n".join(rows) + "\n").encode("ascii"))
    net = replace(archive.net, capture=((1, 5, 7), (2, 6, 7))).check()
    return replace(archive, net=net)


def test_mst_differs_from_half_perimeter_and_respects_duplicate_terminals():
    rectangle = ((0, 0), (0, 4), (4, 0), (4, 4))
    assert model.tree(rectangle) == 12
    assert model.tree(tuple(sorted(set((*rectangle, rectangle[0]))))) == 12
    assert model.tree(((0, 0),)) == 0


def test_fixed_capture_and_private_launch_ownership():
    archive = fixture()
    demands = model.forest(archive.net, archive.prices)
    assert len(demands) == 4 and sum(len(t.members) for t in demands) == 6
    assert model.capture_groups(archive.net) == ((5, 6, 7),)
    driver = next(t for t in demands if t.owner == 3)
    cost = driver.estimate(archive.net)
    assert (driver.charge, driver.collector, driver.members) == (6, False, (5, 7))
    assert cost.vertical == 2 and cost.medium == cost.horizontal + 2
    assert cost.activity == 6 * (6 * cost.horizontal + 42 * cost.vertical)
    assert model.Timing(archive.net, archive.net.uses()).metrics()["max_group_spread_rt"] == 5


@pytest.mark.parametrize("second,kind", [(1, "EXCHANGE"), (3, "RETIME")])
def test_screen_shortens_crossed_arms_without_moving_any_real_contact(second, kind):
    archive = fixture(second)
    original = archive.net.payload()
    config = place.Config(trials=16, tile=32)
    candidate = place.Placement(archive, config)
    result, metrics = candidate.run()
    assert metrics["counts"][kind] == metrics["accepted"] == 1
    assert metrics["before"]["blocks"] > metrics["after"]["blocks"]
    assert metrics["before"]["activity"] > metrics["after"]["activity"]
    assert metrics["after"]["max_group_spread_rt"] == 5
    assert result.positions[3] == archive.net.positions[4]
    assert result.rank[3] == second
    assert original == archive.net.payload() and archive.net.capture == result.capture
    code, order = archive.encode(result)
    assert _geometry(archive, result, code, order)["ports"] == 3
    assert place.Placement(archive, config).run() == (result, metrics)
    with pytest.raises(ValueError, match="late projected"):
        model.check_permutation(result, archive.net)


def test_no_budget_for_rank_motion_empty_sweep_and_failed_move_is_atomic():
    archive = fixture(3)
    ledger = place.Placement(archive, place.Config(rank_radius=0))
    assert ledger.propose(3, 4) == ("PHASE", 0)
    with pytest.raises(ValueError, match="fixed exchange"):
        ledger.propose(3, 5)
    result, summary = ledger.run()
    assert result == archive.net and not summary["accepted"]
    assert summary["before"] == summary["after"]


def test_unreserved_slot_boundary_corruption_and_false_weight_mapping_fail():
    archive = fixture()
    board = model.adjusted(archive.net)
    board.positions[3] = (8, 2, 8, 2)
    with pytest.raises(ValueError, match="unreserved cell"):
        model.check_permutation(archive.net, board)
    moved = model.adjusted(archive.net)
    place.swap(moved, 5, 6)
    with pytest.raises(ValueError, match="moved a terminal"):
        model.check_permutation(archive.net, moved)
    raw, order = archive.encode(archive.net)
    with pytest.raises(ValueError, match="switching prices"):
        _geometry(archive, archive.net, raw.replace(b"3 4 6 8", b"4 3 6 8"), order)
    with pytest.raises(ValueError, match="missing physical correspondence"):
        _geometry(archive, archive.net, raw, order[:-1])


def test_bias_against_pressure_peak_even_when_global_length_would_improve():
    archive = fixture()
    density = place.Density(archive, 4, archive.net.uses())
    previous = density.load.copy()
    assert density.change({}, {(0, 0, 0): 10**6}) is None
    assert density.load == previous


def test_joint_move_removes_a_crossing_that_a_single_swap_would_only_relocate():
    data = (b"MESH 21 7 3 8 6 0 58 17\n0 0 0 0 0\n0 20 0 20 0\n1 20 2 20 2\n"
            b"1 0 2 0 2\n2 20 4 20 4\n2 0 4 0 4\n3 0 6 0 6\n3 20 6 20 6\n"
            b"0 2\n1 3\n2 4\n3 5\n4 6\n5 7\nSHELVES 0 0 0 0 0 0\nMOBILE 4 2 3 4 5\n")
    archive = Archive.decode(data)
    board = place.Placement(archive, place.Config(tile=32))
    assert board.propose(3, 4)[0] == board.propose(5, 6)[0] == "TREE"
    assert board.net == archive.net
    assert place.companion(board.net, board.uses, board.mobile, 3, 4, 0) == (5, 6)
    assert board.propose(3, 4, ((5, 6),))[0] == "EXCHANGE"
    assert board.total.horizontal == 6
    again = place.Placement(archive, place.Config(tile=32))
    actual, record = again.run()
    assert record["bundles"] == 1 and actual == board.net


def test_legacy_duplicate_filenames_do_not_hide_a_changed_positive_trace(tmp_path):
    ledger = {}
    for folder, status in (("positive", "PROVED"), ("wrong-polarity", "COUNTEREXAMPLE")):
        stage = tmp_path / "formal" / folder
        stage.mkdir(parents=True)
        trace = status.encode()
        (stage / "redproof.trace").write_bytes(trace)
        record = dict(status=status, miter_sha256="m", checked_bits=2,
                      evidence_sha256=sha256(trace).hexdigest())
        (stage / "redproof.json").write_text(json.dumps(record), encoding="utf8")
        for path in stage.iterdir():
            ledger[path.name] = sha256(path.read_bytes()).hexdigest()
    receipt = dict(hashes=ledger, proof=dict(checked_bits=2, miter="m"))
    complete = evidence(tmp_path, receipt)
    assert len(complete) == 4 and len(ledger) == 2
    (tmp_path / "formal" / "positive" / "redproof.trace").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="resolution"):
        evidence(tmp_path, receipt)


def test_short_arc_policy_inspects_each_arm_even_with_better_total_length():
    initial = {(1, 3): (1, 2, 3), (2, 4): (1, 10, 11)}
    assert not place._shorter(initial, {(1, 3): (1, 3, 4), (2, 4): (1, 1, 2)})
    assert not place._shorter(initial, {(1, 3): (1, 1, 4), (2, 4): (1, 1, 2)})
    assert not place._shorter(initial, {(1, 3): (3, 0, 3), (2, 4): (1, 1, 2)})
    assert place._shorter(initial, {(1, 3): (1, 1, 3), (2, 4): (1, 1, 2)})
    archive = fixture()
    config = place.Config(tile=32, guard=True)
    optimized, report = place.Placement(archive, config).run()
    # Although the unguarded exchange saves X/Z, it lengthens neither of
    # the two control branches, so the per-arm policy should still take it.
    assert report["accepted"] == 1
    control = place.guard_evidence(archive.net, optimized)
    assert control["protected"] == 6 and control["regressed"] == 0
    with pytest.raises(ValueError, match="protected short arm"):
        place.guard_evidence(optimized, archive.net)
    changed = fixture(3)
    safe = place.Placement(changed, config)
    assert safe.propose(3, 4)[0] == "SHORT_ARM"
    assert safe.net == changed.net


def test_external_auditor_replays_only_the_recorded_moves_and_rejects_swaps():
    archive = fixture()
    config = place.Config(guard=True, tile=32)
    engine = place.Placement(archive, config)
    output, _ = engine.run()
    slots, changed, report = audit._journal(archive, vars(config), engine.journal)
    assert changed == {3, 4} and report["committed"] == 1
    raw, order = archive.encode(output)
    audit._compare(archive, Archive.decode(raw), slots, order)
    with pytest.raises(ValueError, match="transaction ledger"):
        audit._compare(archive, archive, slots, order)
    with pytest.raises(ValueError, match="committed movement"):
        audit._journal(archive, vars(config), [(((3, 5),), "EXCHANGE", -100)])
    with pytest.raises(ValueError, match="unreported rank"):
        audit._journal(archive, vars(config), [(((3, 4),), "RETIME", -8)])
