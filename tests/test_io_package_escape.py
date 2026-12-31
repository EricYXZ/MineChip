"""Small independent fixtures for densely packed switches and multi-level lamp rows."""

from copy import deepcopy
import json

import pytest

from rededa import lvs
from rededa.pnr.clocktree import EAST, pad, SOUTH
from rededa.pnr.die import Geometry
from rededa.pnr.io_package import package, restore
from rededa.verify import hybrid_package


def _input(board, name, x, y, z):
    old = board.inputs[name] = x, y, 0
    socket = (x, y, 1)
    end = (x, y, z)
    board.put(old, "lever[face=wall,facing=north]")
    board.solid(socket, "input")
    pad(board, name, "input", old, socket, "north")
    board.solid(end, "input")
    board.route(socket, end)
    return end


def _output(board, name, root, delta):
    x, h, z = board.up(root, delta)
    board.diode((x, h, z + 1), SOUTH)
    lamp = board.outputs[name] = x, h, z + 2
    board.put(lamp, lvs.LAMP)
    pad(board, name, "output", lamp, lamp, "south")


def _signoff(board):
    bare = json.loads(json.dumps(board.layout("escapes")))
    finished = package(bare)
    assert restore(json.loads(json.dumps(finished))) == bare
    assert bare["size"] == finished["size"]
    assert hybrid_package.audit(bare, finished)["status"] == "PASS"
    return bare, finished


def test_three_live_inputs_share_only_static_wall_arms():
    board = Geometry()
    for x in (2, 4, 6):
        root = _input(board, f"r{x}", x, 64, 5)
        _output(board, f"s{x}", root, 8)
    for x in (1, 7):
        board.put((x, 64, 4), "gray_stained_glass")
    bare, finished = _signoff(board)
    links = finished["io_package"]["links"]
    assert len(links) == 3 and all(v["feed"] == "lever" and "toe" not in v for v in links)
    assert all(v["launch"] == v["contact"] and v["cap"] == v["socket"] for v in links)
    assert {row["delta_rt"] for row in finished["io_package"]["routes"]
            if row["kind"] == "input"} == {1}
    broken = deepcopy(finished)
    broken["io_package"]["links"][0]["launch"] = links[1]["contact"]
    with pytest.raises(ValueError):
        hybrid_package.audit(bare, broken)


def test_stacked_switches_turn_around_their_unchanged_first_buffers():
    board = Geometry()
    for x, y in ((1, 64), (5, 68)):
        root = _input(board, f"r{x}", 3, y, 5)
        end = x, y, 5
        board.solid(end, "input")
        board.route(root, end)
        _output(board, f"s{x}", end, 76 - y)
    for x in (0, 6):
        board.put((x, 64, 4), "gray_stained_glass")
    bare, finished = _signoff(board)
    links = finished["io_package"]["links"]
    assert len(links) == 2 and all(v.get("toe") == "turn" for v in links)
    before, after = lvs.layout_blocks(bare), lvs.layout_blocks(finished)
    assert all(before[3, y, 2] == after[3, y, 2] for y in (64, 68))


@pytest.mark.parametrize("offset", [3, 4, 8])
def test_lamp_lift_uses_a_positive_path_and_reports_every_stage(offset):
    board = Geometry()
    for x, y in ((4, 64), (12, 64 + offset)):
        root = _input(board, f"r{x}", x, y, 3)
        _output(board, f"s{x}", root, 8)
    for x in (0, 15):
        board.put((x, 64, 4), "gray_stained_glass")
    bare, finished = _signoff(board)
    lifts = [r for r in finished["io_package"]["routes"] if r["mode"] == "lift"]
    assert len(lifts) == 1 and lifts[0]["delay_rt"] == lifts[0]["delta_rt"] + 1
    assert lifts[0]["points"][0] == [4, 72, 3]
    assert lifts[0]["points"][-1][1] == 72 + offset
    lifts[0]["delay_rt"] -= 1
    with pytest.raises(ValueError):
        hybrid_package.audit(bare, finished)


def test_single_existing_standoff_gets_an_opposing_wall_arm():
    board = Geometry()
    root = _input(board, "a", 4, 64, 5)
    _output(board, "b", root, 8)
    for x in (0, 8):
        board.put((x, 64, 4), "gray_stained_glass")
    board.put((5, 68, 1), "blue_stained_glass")
    _, finished = _signoff(board)
    body = lvs.layout_blocks(finished)
    assert body[5, 68, 1] == "blue_stained_glass"
    assert body[3, 68, 1] == "gray_stained_glass"
    assert all(name + "=low" in body[4, 68, 1] for name in lvs.SIDE)


def test_peripheral_cut_recognizers_refuse_shared_taps_and_wrong_polarity():
    """Inspect actual degree-one ingress and register-escape fragments."""
    from rededa.pnr.io_package_route import Routing
    from rededa.pnr.io_package_trim import _input as intake, _output as outlet

    board = Geometry()
    point, socket, landing = (1, 64, 0), (2, 64, 0), (22, 64, 0)
    board.inputs["d"] = point
    board.put(point, "lever[face=wall,facing=west]")
    for p in (socket, landing):
        board.solid(p, "input")
    board.route(socket, landing)
    pad(board, "d", "input", point, socket, "west")
    slave, tap, lamp = (25, 72, 4), (27, 72, 4), (34, 84, 4)
    board.diode(slave, EAST)
    board.diode((26, 72, 4), EAST)
    board.solid(tap, "input")
    top = board.up(tap, 12)
    board.outputs["q"] = lamp
    board.put(lamp, lvs.LAMP)
    board.route(top, lamp)
    pad(board, "q", "output", lamp, lamp, "east")
    route = Routing(board.layout("fragment"), set())
    a, b = route.pads
    short = intake(route, a, 16)
    assert short.receiver == (18, 64, 0) and short.delay == 9
    assert intake(route, a, 17) is None
    line = outlet(route, b, 31, 81, {slave})
    assert line.root == tap and line.lateral == line.vertical == 3
    alternate = outlet(route, b, 31, 83, {slave})
    assert (alternate.vertical, alternate.lateral, alternate.run) == (5, 1, 2)
    assert outlet(route, b, 28, 83, {slave}) is None
    assert outlet(route, b, 31, 81, set()) is None
    route.b[8, 65, 0] = "redstone_torch"
    assert intake(route, a, 16) is None
    route.b[27, 80, 5] = "redstone_wall_torch[facing=south]"
    assert outlet(route, b, 31, 81, {slave}) is None


def test_branch_socket_keeps_both_real_loads_on_its_original_conductor():
    board = Geometry()
    old = board.inputs["key"] = (6, 64, 1)
    base = (6, 64, 2)
    board.put(old, "lever[face=wall,facing=north]")
    board.solid(base, "input")
    pad(board, "key", "input", old, base, "north")
    for x in (4, 8):
        p = x, 64, 2
        board.solid(p, "input")
        board.route(base, p)
        _output(board, f"out{x}", p, 8)
    bare = json.loads(json.dumps(board.layout("branch")))
    wrapped = package(bare)
    assert restore(wrapped) == bare
    assert hybrid_package.audit(bare, wrapped)["commands"] == 1
    assert wrapped["io_package"]["links"][0]["feed"] == "column"
    assert wrapped["io_package"]["finished"]["loaded_chunks"] == 1
    previous, current = lvs.layout_blocks(bare), lvs.layout_blocks(wrapped)
    for x in (5, 6, 7):
        assert previous[x, 64, 2] == current[x, 64, 2]
    assert current[old].startswith("comparator")


def test_three_shelves_assign_the_middle_row_to_an_orthogonal_face():
    board = Geometry()
    for i, (x, z) in enumerate(((4, 5), (12, 9), (20, 13))):
        q = _input(board, f"d{i}", x, 64, z)
        start = board.up(q, 8 + i * 4)
        end = 31, start[1], z
        name = f"y{i}"
        board.outputs[name] = end
        board.put(end, lvs.LAMP)
        board.route(start, end)
        pad(board, name, "output", end, end, "east")
    board.put((0, 64, 15), "gray_stained_glass")
    bare, finished = _signoff(board)
    lanes = finished["io_package"]["routes"]
    middle, = [r for r in lanes if r["old_contact"] == [31, 76, 9]]
    assert middle["old_facing"] == "east" and middle["facing"] in ("north", "south")
    assert middle["points"][0][0] < 29 and middle["contact"][1] == 80
    assert len(finished["outputs"]) == len(bare["outputs"]) == 3
