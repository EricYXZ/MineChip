"""A shorter switch feed must improve the whole routed terminal group."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa.pnr import io_package, io_package_turn as turn
from rededa.pnr.io_package_route import Routing
from rededa.verify import hybrid_package, lvs
from tools.hybrid4.pad_alternatives_fixture import board


def _plan():
    return SimpleNamespace(
        low=[0, 0, 0], high=[31, 31, 31], y=20, pads=[{}, {}],
        routes=[dict(old_contact=[x, 10, 0], kind="input", delta_rt=2) for x in (4, 10)],
        changed={(x, 20, 4): [x, 20, 4, "repeater[facing=west]"] for x in (5, 7, 9)},
        removed=set(), layout={"blocks": []},
    )


@pytest.mark.parametrize("fault", ["slower", "alias", "lost", "height", "extent", "seam", "cosmetic"])
def test_material_credit_cannot_hide_late_missing_or_new_exterior_devices(fault):
    old, new = _plan(), _plan()
    del new.changed[5, 20, 4]
    new.routes[0]["delta_rt"] = 1
    assert turn.dominates(old, new)
    if fault == "slower":
        new.routes[1]["delta_rt"] = 3
    if fault == "alias":
        new.routes.append(deepcopy(new.routes[0]))
    if fault == "lost":
        del new.routes[0]
    if fault == "height":
        new.y += 1
    if fault in ("extent", "seam"):
        x = 32 if fault == "extent" else 15
        del new.changed[7, 20, 4]
        new.changed[x, 20, 4] = [x, 20, 4, "repeater[facing=west]"]
    if fault == "cosmetic":
        old.changed[5, 20, 4][3] = "glass"
    assert not turn.dominates(old, new)


def test_compact_frame_never_populates_an_empty_vertical_section_and_can_be_removed():
    layout = board()
    route = Routing(layout, set()).run()
    route.occupied_sections = {(x // 16, y // 16, z // 16) for x, y, z in route.b}
    result = io_package._finish(layout, route, (), False)
    frame = set(map(tuple, result["io_package"]["frame"]))
    assert frame and all(tuple(k // 16 for k in p) in route.occupied_sections for p in frame)
    assert io_package.restore(result) == layout
    assert hybrid_package.audit(layout, result)["status"] == "PASS"


def test_service_bay_follows_exterior_diode_but_cuts_the_recessed_rail():
    low = (0, 0, 0)
    high = (30, 31, 31)
    routing = SimpleNamespace(low=low, high=high, tickets={(0, 0), (1, 0), (0, 1), (1, 1)},
                              functional_limits=(low, (31, 31, 31)))
    trial = {(30, 31, z): "glass" for z in range(32)}
    marks, bay = io_package._marked_beams(routing, trial, [(29, 8, 9), (29, 8, 22)])
    assert bay == dict(axis=0, plane=31, start=8, end=23, y=31, contacts=2)
    assert (30, 31, 7) in marks and (30, 31, 24) in marks
    assert all((30, 31, z) not in marks for z in range(8, 24))


def test_unbranched_switch_tail_can_drive_hinge_without_a_separate_launch_diode():
    bare = board()
    original = Routing(bare, set()).run()
    result = turn.improve(original)
    assert result is not original
    assert turn.dominates(original, result)
    early = {r["kind"] for r in result.routes if r["delta_rt"] == 1}
    assert early == {"input"}
    assert all(link["feed"] == "lever" for link in result.links)
    chip = io_package._finish(bare, result, (), False)
    assert io_package.restore(chip) == bare
    assert hybrid_package.audit(bare, chip)["status"] == "PASS"
    other = deepcopy(bare)
    new = {d["name"]: f"z{j}" for j, d in enumerate(reversed(other["pads"]))}
    for p in other["pads"]:
        p["name"] = new[p["name"]]
    other["pads"].reverse()
    for role in ("inputs", "outputs"):
        other[role] = {new[k]: v for k, v in other[role].items()}
    renamed = turn.improve(Routing(other, set()).run())
    assert io_package._finish(other, renamed, (), False)["blocks"] == chip["blocks"]


@pytest.mark.parametrize("prefix", [1, 2, 3])
def test_direct_control_saving_must_not_slow_an_existing_turned_output(prefix):
    bare = board()
    route = Routing(bare, set()).run(turn=(prefix, lvs.SIDE["east"]))
    assert turn.improve(route) is route
    assert hybrid_package.audit(bare, io_package._finish(bare, route, (), False))["status"] == "PASS"
