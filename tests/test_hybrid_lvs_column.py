"""Package a real branched input while preserving both of its old receivers."""

from copy import deepcopy

import pytest

from rededa.pnr.die_shape import from_layout
from rededa.verify import hybrid_package, lvs, padcheck, preview


def _board():
    switch, landing = (4, 10, 2), (4, 10, 3)
    left, right = (0, 14, 3), (9, 14, 5)
    raw = {
        switch: "lever[face=wall,facing=north]",
        landing: "lime_concrete",
        (4, 10, 4): "repeater[facing=north]",
        (4, 9, 4): "glass",
        (4, 10, 5): "cyan_concrete",
        left: lvs.LAMP,
        right: lvs.LAMP,
    }
    for z in (3, 5):
        for y in range(11, 15):
            raw[4, y, z] = "redstone_torch" if y % 2 else "cyan_concrete"
    for x in range(1, 4):
        raw[x, 14, 3], raw[x, 13, 3] = "repeater[facing=east]", "glass"
    for x in range(5, 9):
        raw[x, 14, 5], raw[x, 13, 5] = "repeater[facing=west]", "glass"

    def rows():
        return [[*p, v, "net", "wire"] for p, v in sorted(raw.items())]

    bare = dict(
        format="weave/3",
        inputs={"i": switch},
        outputs={"u": left, "v": right},
        clock=None,
        registers={},
        events=[],
        cells=[],
        low=[0, 9, 2],
        high=[9, 14, 5],
        size=[10, 6, 4],
        pads=[
            dict(name="i", kind="input", contact=switch, socket=landing, facing="north"),
            dict(name="u", kind="output", contact=left, socket=left, facing="west"),
            dict(name="v", kind="output", contact=right, socket=right, facing="east"),
        ],
        blocks=rows(),
    )
    pad, seat, hinge = (3, 14, 1), (3, 14, 2), (4, 14, 1)
    bulb, first = (4, 10, 1), (4, 11, 1)
    raw[pad] = raw[switch]
    raw[seat] = "lime_concrete"
    raw[hinge] = "iron_trapdoor[half=bottom,facing=north]"
    raw[bulb] = lvs.BULB
    raw[switch] = "comparator[mode=compare,facing=north]"
    raw[4, 9, 2] = "glass"
    for y in range(11, 14):
        raw[4, y, 1] = "observer[facing=up]"
    finished = deepcopy(bare)
    finished.update(low=[0, 9, 1], size=[10, 6, 5], blocks=rows())
    finished["inputs"]["i"] = pad
    finished["pads"][0].update(contact=pad, socket=seat)
    link = dict(
        kind="input",
        name="i",
        actuator="north",
        feed="column",
        contact=pad,
        socket=seat,
        launch=pad,
        cap=seat,
        source=hinge,
        head=hinge,
        observer=first,
        receiver=bulb,
        reader=switch,
        destination=landing,
    )
    routes = []
    for old, new in zip(bare["pads"], finished["pads"], strict=True):
        column = old["contact"] == switch
        route = dict(
            new,
            old_contact=old["contact"],
            old_socket=old["socket"],
            mode="column" if column else "keep",
            delay_rt=4 if column else 0,
            delta_rt=4 if column else 0,
            points=[pad, seat, seat, hinge, hinge, first, bulb, landing]
            if column else [old["contact"], old["socket"]],
        )
        routes.append(route)
    finished["io_package"] = dict(
        format="minechip/io-package-1",
        y=14,
        links=[link],
        routes=routes,
        frame=[],
        frame_blocks=0,
        functional_blocks=len(raw),
        mask_sites=0,
        bare_sha256=hybrid_package._hash(bare),
        bare=dict(from_layout(bare), loaded_chunks=1),
        finished=dict(from_layout(finished), loaded_chunks=1),
        bare_bounds=[bare["low"], bare["high"]],
    )
    return bare, finished


def test_true_observer_delay_preserves_the_two_physical_loads():
    bare, finished = _board()
    report = hybrid_package.audit(bare, finished)
    assert report["packaged_delay_rt"] == report["bare_delay_rt"] + 4
    e = lvs.Extractor(finished)
    checked = e.extract()
    assert padcheck.verify(finished, checked)["connected_inputs"] == 1
    assert e.delay[4, 10, 2] == 4 and len(e.observers) == 3
    devices, _ = preview.extract(finished)
    assert devices[4, 14, 1].rear == ((3, 14, 1),)
    assert devices[4, 10, 2].rear == ((4, 10, 1),)
    for value in (0, 1):
        assert checked.values({"i": value}) == lvs.extract(bare).values({"i": value})


@pytest.mark.parametrize("fault", ["direction", "open", "alias", "timing", "claim", "grade"])
def test_column_cannot_hide_missing_or_changed_stages(fault):
    bare, finished = _board()
    link = finished["io_package"]["links"][0]
    route = finished["io_package"]["routes"][0]
    if fault == "direction":
        next(r for r in finished["blocks"] if r[:3] == [4, 12, 1])[3] = "observer[facing=down]"
    elif fault == "open":
        finished["blocks"] = [r for r in finished["blocks"] if r[:3] != [4, 12, 1]]
    elif fault == "alias":
        link["destination"] = link["receiver"]
    elif fault == "timing":
        route.update(delta_rt=3, delay_rt=3)
    elif fault == "grade":
        next(r for r in finished["blocks"] if r[:3] == [4, 10, 4])[3] = (
            "repeater[delay=2,facing=north]"
        )
    else:
        route["mode"] = "wall"
    with pytest.raises(ValueError):
        hybrid_package.audit(bare, finished)
