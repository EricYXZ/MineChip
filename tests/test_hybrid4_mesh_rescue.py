"""Directed crossings, shared limbs, collateral displacement and frozen failures."""

from copy import deepcopy
import json

import pytest

from tools.hybrid4 import mesh_rescue as rescue
from tools.hybrid4 import mesh_rescue_bottleneck as bottleneck


def _cell(x, h, z):
    return (9 * h + z) * 9 + x


def _cross(*, third=None, blocked=False, masks=()):
    """Two crossing trees. An optional third tree owns the sole escape."""
    inputs = [(0, 4), (4, 0)]
    outputs = [(8, 4), (4, 8)]
    roots = [0, 1]
    points = [[(x, 0, 4) for x in range(0, 9, 2)] + [(8, 1, 4)],
              [(4, 0, z) for z in range(0, 9, 2)] + [(4, 1, 8)]]
    masks = set(masks)
    if third == "sibling":
        outputs.append((6, 6))
        roots.append(0)
        points.append(points[0][:4] + [(6, 0, 6), (6, 1, 6)])
    elif third == "blocker":
        inputs.append((6, 2))
        outputs.append((6, 6))
        roots.append(2)
        points.append([(6, 0, 2), (6, 1, 2), (6, 1, 4), (6, 1, 6)])
    if blocked or third == "blocker":
        # With a blocker, the first horizontal tree can rise early only by
        # evicting the other vertical tree. That tree must then rise late.
        rises = set(outputs) if blocked else {(0, 4), (6, 2), *outputs}
        for x in range(9):
            for z in range(9):
                arm = x == 6 and 2 <= z <= 6 and third == "blocker"
                if x != 4 and z != 4 and not arm:
                    masks.add((x, 0, z, 0))
                if z != 4 and (x, z) != (4, 8) and not arm:
                    masks.add((x, 1, z, 0))
                if (x, z) not in rises:
                    masks.add((x, 0, z, 1))
    rows = [f"MESH 9 9 1 {len(inputs) + len(outputs)} {len(roots)} {len(masks)} 58 17"]
    rows += [f"0 {x} {z} {x} {z}" for x, z in inputs]
    rows += [f"1 {x} {z} {x} {z}" for x, z in outputs]
    rows += [f"{a} {b}" for b, a in enumerate(roots, len(inputs))]
    rows += [" ".join(map(str, m)) for m in sorted(masks)]
    rows.append("SHELVES 0 0")
    request = ("\n".join(rows) + "\n").encode("ascii")
    paths = [f"1 58 {len(points)}"]
    paths.extend(" ".join(str(_cell(*p)) for p in path) + " " for path in points)
    return request, ("\r\n".join(paths) + "\r\n").encode("ascii")


def test_crossing_has_real_native_round_trip_and_fixed_poses():
    request, response = _cross()
    output, trace, result = rescue.run(request, response)
    assert result["before"] == 1 and result["after"] == 0
    assert result["changed"] == result["unchanged"] == 1
    assert result["physical"]["status"] == "ROUTED" and result["physical"]["moved"] == 0
    assert output.splitlines()[0] == b"0 58 2"
    assert output.count(b"\r\n") == 3
    assert rescue.run(request, response) == (output, trace, result)
    frozen = json.loads(json.dumps(trace))
    assert rescue.verify(rescue.Geometry(request, response), frozen, output) == result
    cold, empty, again = rescue.run(request, output)
    assert cold == output and again["changed"] == 0 and not empty["attempts"]


def test_shared_trunk_counts_one_owner_and_can_only_move_as_a_bundle():
    request, response = _cross(third="sibling")
    b = rescue.Geometry(request, response)
    center = _cell(4, 0, 4)
    assert b.users(center, 1) == (0, 2)
    assert b.disputes == {center: frozenset((1, 2))}
    search = rescue.Search(b, rescue.Limits())
    assert search._try(center, 1, frozenset(), (4, 4, 480), False, frozenset(), False)
    assert not b.users(center, 1) and not b.disputes
    assert b.paths[1] == b.original[1]
    assert rescue.probe._score(request, b.serialize(), 0)["status"] == "ROUTED"
    b.reset()
    assert b.paths == b.original
    b.detach(2)
    diverged = [(0, 0, 4), (0, 0, 6), (2, 0, 6), (4, 0, 6),
                (4, 0, 4), (6, 0, 4), (6, 0, 6), (6, 1, 6)]
    with pytest.raises(ValueError, match="tree direction"):
        b.attach(2, tuple(_cell(*p) for p in diverged))


def test_atomic_local_exchange_evicts_only_the_blocking_tree():
    request, response = _cross(third="blocker")
    unchanged, failed, first = rescue.run(request, response, rescue.Limits(groups=1))
    assert unchanged == response and first["after"] == 1 and failed["attempts"]
    output, ledger, report = rescue.run(request, response)
    assert report["after"] == 0 and report["changed"] == 2
    transaction, = ledger["transactions"]
    assert len(transaction["groups"]) == 2
    assert output.splitlines(keepends=True)[2] == response.splitlines(keepends=True)[2]
    for field in ("owner", "at"):
        bad = deepcopy(ledger)
        bad["transactions"][0]["groups"][1][field] += 100
        with pytest.raises(ValueError):
            rescue.verify(rescue.Geometry(request, response), bad, output)


def test_impossible_contact_rolls_back_without_hiding_a_failure():
    request, response = _cross(blocked=True)
    output, trace, result = rescue.run(request, response)
    assert output == response and trace["before"] == trace["after"]
    assert not trace["transactions"] and trace["attempts"]
    assert result["physical"]["status"] == "REJECT" and result["after"] == 1
    assert not any(row["result"] == "COMMITTED" for row in trace["attempts"])
    assert bottleneck.inspect(rescue.Geometry(request, response))["fixed_minimum"] == 1


def test_empty_grid_bypass_is_not_an_admissible_physical_route():
    board = rescue.Geometry(*_cross(third="blocker"))
    result = bottleneck.inspect(board)
    assert result["fixed_minimum"] == result["limited"] == 0
    assert len(board.disputes) == 1
    bounded = bottleneck.inspect(board, budget=1)
    assert bounded["limited"] and not bounded["fixed_minimum"]


@pytest.mark.parametrize("mask,reason", [
    ((1, 0, 4, 2), "obstructed diode"),
    ((2, 0, 4, 0), "foreign gate or mask"),
    ((8, 0, 4, 1), "buried capture"),
])
def test_reject_obstructed_native_material_before_search(mask, reason):
    with pytest.raises(ValueError, match=reason):
        rescue.Geometry(*_cross(masks=[mask]))


def test_three_block_hop_checks_both_pockets_and_cannot_wrap():
    b = rescue.Geometry(*_cross())
    a, q = _cell(2, 0, 4), _cell(5, 0, 4)
    assert list(b.step(a, q)) == [_cell(3, 0, 4), _cell(4, 0, 4)]
    assert list(b.step(q, a)) == [_cell(4, 0, 4), _cell(3, 0, 4)]
    assert b._diode(a, q) != b._diode(q, a)
    for p, target in ((8, 10), (1, 11), (_cell(0, 1, 0), 0)):
        with pytest.raises(ValueError, match="directed step"):
            b.step(p, target)
    for mid in b.step(a, q):
        b.bed = {mid}
        path = (b.ends[0][0], a, q, _cell(8, 0, 4), b.ends[0][1])
        with pytest.raises(ValueError, match="obstructed diode"):
            tuple(b.material(0, path))


def test_positive_collector_cannot_acquire_a_new_parent():
    request = (b"MESH 9 9 2 3 2 0 58 17\n0 0 4 0 4\n0 4 0 4 0\n2 4 4 4 4\n"
               b"0 2\n1 2\nSHELVES 0 0 4 0\n")
    suffix = [(4, 1, 4), (4, 2, 4), (4, 3, 4)]
    paths = [[(0, 0, 4), (2, 0, 4), (4, 0, 4)] + suffix,
             [(4, 0, 0), (4, 0, 2), (4, 1, 2)] + suffix]
    response = ("0 58 2\n" + "".join(" ".join(str(_cell(*p)) for p in path) + "\n"
                                    for path in paths)).encode("ascii")
    b = rescue.Geometry(request, response)
    assert rescue._rt(b, b.paths[0]) == 7  # Two lateral, one stack of three, two single rises.
    b.detach(1)
    changed = paths[1][:3] + [(4, 2, 2)] + suffix[1:]
    with pytest.raises(ValueError, match="tree direction"):
        b.attach(1, tuple(_cell(*p) for p in changed))


def test_inverter_pocket_and_terminal_are_never_available_to_other_wires():
    request, response = _cross()
    request = request.replace(b"1 8 4 8 4", b"1 8 6 8 4")
    board = rescue.Geometry(request, response)
    assert board.hard[_cell(8, 1, 4)] == -3
    assert board.hard[_cell(8, 1, 5)] == board.hard[_cell(8, 1, 6)] == 0
    assert _cell(8, 2, 5) in board.bed
    bad = (*board.paths[0][:-1], _cell(8, 1, 6))
    with pytest.raises(ValueError, match="changed arc endpoints"):
        tuple(board.material(0, bad))


def test_frozen_witness_detects_omissions_old_path_mutations_and_side_effects():
    request, response = _cross()
    output, trace, _ = rescue.run(request, response)
    bad = deepcopy(trace)
    bad["transactions"][0]["groups"][0]["changes"][0]["old"] = (0,)
    with pytest.raises(ValueError, match="stale original"):
        rescue.verify(rescue.Geometry(request, response), bad, output)
    bad = deepcopy(trace)
    bad["transactions"][0]["groups"][0]["changes"].clear()
    with pytest.raises(ValueError, match="incomplete"):
        rescue.verify(rescue.Geometry(request, response), bad, output)
    with pytest.raises(ValueError, match="witness"):
        rescue.verify(rescue.Geometry(request, response), trace, output + b" ")
    with pytest.raises(ValueError, match="congestion"):
        rescue.Geometry(request, response.replace(b"1 58", b"3 58"))
