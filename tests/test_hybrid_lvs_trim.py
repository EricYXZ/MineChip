"""Independent trim fixture. The test does not ask the package router for a path."""

from copy import deepcopy

import pytest

from rededa.pnr.io_package import measure
from rededa.verify import hybrid_package, lvs


def _fixture(weak):
    base = {(0, 15, 1): "glass", (15, 30, 13): "glass"}
    north = "repeater[delay=1,facing=north]"
    lever = "lever[face=wall,facing=north]"
    initial, seat = (8, 20, -16), (8, 20, -15)
    base[initial] = lever

    def diode(b, y, z):
        b[8, y, z] = north
        b[8, y - 1, z] = "glass"

    for z in range(-15, 8, 2):
        base[8, 20, z] = "cyan_concrete"
        if z < 7:
            diode(base, 20, z + 1)
    origin = 8, 20, 7
    for h in range(21, 33):
        base[8, h, 7] = "redstone_torch" if h % 2 else "cyan_concrete"
    for z in range(8, 19, 2):
        diode(base, 32, z)
        if z < 18:
            base[8, 32, z + 1] = "cyan_concrete"
    old = 8, 32, 19
    base[old] = lvs.LAMP
    packed = {p: v for p, v in base.items() if p[2] >= 3 and p[1] <= 22 or p[0] != 8}
    packed[8, 20, 3] = lvs.BULB
    packed[8, 20, 4] = "comparator[facing=north,mode=compare]"
    contact, socket = (8, 26, 1), (8, 26, 2)
    packed[contact], packed[socket] = lever, "cyan_concrete"
    door, head = (8, 25, 2), (8, 25, 3)
    packed[door] = "iron_trapdoor[facing=north]"
    packed[8, 21, 3] = "observer[facing=up]"
    for y in range(22, 26):
        packed[8, y, 3] = "deepslate_brick_wall[east=low,west=low,up=false]"
        for x in (7, 9):
            packed[x, y, 3] = "gray_stained_glass"
    for y, z in ((22, 8), (23, 9)):
        packed[8, y, z] = "redstone_wall_torch[facing=south]"
        packed[8, y + 1, z] = "cyan_concrete"
    packed[8, 25, 9] = "redstone_torch"
    packed[8, 26, 9] = "cyan_concrete"
    for z in (10, 12):
        diode(packed, 26, z)
        packed[8, 26, z + 1] = "cyan_concrete"
    lamp = 8, 26, 14 if weak else 15
    if not weak:
        diode(packed, 26, 14)
    output = (8, 26, 13) if weak else lamp
    packed[lamp] = lvs.LAMP
    frame = 2, 16, 5
    packed[frame] = "glass"

    def layout(b, a, s, p, q):
        low, high = ([op(v[k] for v in b) for k in range(3)] for op in (min, max))
        return dict(
            format="weave/3",
            clock=None,
            inputs={"a": a},
            outputs={"y": p},
            registers={},
            cells=[],
            events=[],
            low=low,
            high=high,
            size=[v - u + 1 for u, v in zip(low, high)],
            pads=[
                dict(name="a", kind="input", contact=a, socket=s, facing="north"),
                dict(name="y", kind="output", contact=p, socket=q, facing="south"),
            ],
            blocks=[[*pos, state, "wire", "signal"] for pos, state in sorted(b.items())],
        )

    a = layout(base, initial, seat, old, old)
    b = layout(packed, contact, socket, lamp, output)
    link = dict(
        kind="input",
        name="a",
        contact=contact,
        socket=socket,
        launch=contact,
        cap=socket,
        source=door,
        head=head,
        observer=(8, 21, 3),
        receiver=(8, 20, 3),
        reader=(8, 20, 4),
        destination=(8, 20, 5),
        actuator="north",
        toe="trim",
        feed="lever",
    )
    in_route = dict(
        kind="input",
        name="a",
        old_contact=initial,
        old_socket=seat,
        contact=contact,
        socket=socket,
        mode="wall",
        facing="north",
        trimmed=True,
        delay_rt=2,
        delta_rt=-8,
        points=[
            contact,
            socket,
            socket,
            door,
            head,
            link["observer"],
            link["receiver"],
            link["destination"],
        ],
    )
    latency = 6 if weak else 7
    out_route = dict(
        kind="output",
        name="y",
        old_contact=old,
        old_socket=old,
        contact=lamp,
        socket=output,
        mode="trim",
        facing="south",
        delay_rt=latency,
        delta_rt=latency - 12,
        points=[
            origin,
            (8, 22, 7),
            (8, 23, 8),
            (8, 24, 9),
            (8, 26, 9),
            (8, 26, 11),
            (8, 26, 13),
            lamp,
        ],
    )
    b["io_package"] = dict(
        format="minechip/io-package-1",
        y=26,
        links=[link],
        routes=[in_route, out_route],
        frame=[frame],
        frame_blocks=1,
        functional_blocks=len(packed) - 1,
        mask_sites=0,
        bare_sha256=hybrid_package._hash(a),
        bare_bounds=[a["low"], a["high"]],
        bare=measure(a),
        finished=measure(b),
    )
    return a, b


@pytest.mark.parametrize("weak", [False, True])
def test_crc_independent_positive_paths_and_real_removed_chunks(weak):
    a, b = _fixture(weak)
    result = hybrid_package.audit(a, b)
    assert result["bare_delay_rt"] - result["packaged_delay_rt"] == (14 if weak else 13)
    assert b["io_package"]["bare"]["loaded_chunks"] == 3
    assert b["io_package"]["finished"]["loaded_chunks"] == 1
    for value in (0, 1):
        assert lvs.extract(a).values({"a": value}) == lvs.extract(b).values({"a": value})


@pytest.mark.parametrize(
    "defect", ["old-tap", "not-private", "direction", "delay", "frame", "hidden", "contact"]
)
def test_trim_does_not_authorize_unrelated_core_edits_or_branch_deletion(defect):
    a, b = _fixture(True)
    meta = b["io_package"]
    if defect == "old-tap":
        # A dangling but physically real tap can disappear without changing
        # the Boolean outputs. It still makes the old tower non-private.
        a["blocks"] += [
            [9, 22, 7, "repeater[facing=west]", "x", "x"],
            [9, 21, 7, "glass", "x", "x"],
        ]
    elif defect == "not-private":
        a["blocks"] += [
            [9, 20, -5, "repeater[facing=west]", "x", "x"],
            [9, 19, -5, "glass", "x", "x"],
        ]
    elif defect == "direction":
        meta["routes"][1]["points"].reverse()
    elif defect == "delay":
        meta["routes"][0]["delta_rt"] += 1
    elif defect == "frame":
        # Reclassification of an unchanged core support is not a frame.
        meta["frame"][0] = (0, 15, 1)
    elif defect == "hidden":
        a["blocks"].append([9, 21, 13, "glass", "x", "x"])
    else:
        meta["links"][0]["toe"] = "inline"
    meta["bare_sha256"] = hybrid_package._hash(a)
    meta["bare"] = measure(a)
    with pytest.raises(ValueError):
        hybrid_package.audit(a, deepcopy(b))
