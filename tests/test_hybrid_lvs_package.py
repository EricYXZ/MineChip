"""Exercise a complete physical package without a compiler checkpoint or a running game."""

from copy import deepcopy

import pytest

from rededa.pnr import io_package
from rededa.verify import hybrid_package as h, lvs, padcheck, preview


def demo():
    b = {
        (0, 15, 0): "glass",
        (15, 30, 15): "glass",
        (8, 20, 0): "lever[face=wall,facing=north]",
        (8, 20, 1): "cyan_concrete",
        (8, 20, 2): "repeater[delay=1,facing=north]",
        (8, 19, 2): "glass",
        (8, 20, 3): "cyan_concrete",
        (8, 26, 4): "repeater[delay=1,facing=north]",
        (8, 25, 4): "glass",
    }
    for y in range(21, 27):
        b[8, y, 3] = "redstone_torch" if y % 2 else "cyan_concrete"
    return dict(
        format="weave/3",
        inputs={"p": [8, 20, 0]},
        outputs={"q": [8, 26, 4]},
        clock=None,
        registers={},
        events=[],
        cells=[],
        distributed_io=True,
        low=[0, 15, 0],
        high=[15, 30, 15],
        size=[16, 16, 16],
        pads=[
            dict(kind="input", name="p", contact=[8, 20, 0], socket=[8, 20, 1], facing="north"),
            dict(
                kind="output",
                name="q",
                contact=[8, 26, 4],
                socket=[8, 26, 3],
                facing="south",
                source="logic",
            ),
        ],
        blocks=[[*q, s, "wire", "signal"] for q, s in sorted(b.items())],
    )


def test_wall_transport_and_output_recover_the_unwrapped_truth_table():
    bare = demo()
    pack = io_package.package(bare)
    report = h.audit(bare, pack)
    assert report["status"] == "PASS" and report["contacts"] == 2 and report["pad_y"] == 26
    assert report["commands"] == 1 and report["frame_blocks"] > 0
    assert report["packaged_delay_rt"] - report["bare_delay_rt"] == 4
    first, second = (lvs.extract(v) for v in (bare, pack))
    for bit in range(2):
        assert first.values({"p": bit}) == second.values({"p": bit})
    assert padcheck.verify(pack, second)["connected_inputs"] == 1
    devices, _ = preview.extract(pack)
    post = next(iter(pack["io_package"]["links"]))
    assert devices[tuple(post["reader"])].rear == (tuple(post["receiver"]),)
    assert devices[tuple(post["head"])].rear == (tuple(post["source"]),)


def _side_fixture(right):
    bare = demo()
    bare["high"][0] = right
    bare["size"][0] = right + 1
    next(r for r in bare["blocks"] if r[:3] == [15, 30, 15])[0] = right
    bare["core"] = {"low": [1, 20, 1], "high": [right, 26, 14]}
    return bare


def test_turned_output_is_one_site_beyond_core_while_frame_stays_on_the_die():
    bare = _side_fixture(14)
    route = io_package.Routing(bare, set())
    route.run(turn=(0, lvs.SIDE["east"]))
    assert route.high == tuple(bare["high"])
    package = io_package._finish(bare, route, (), False)
    point = package["outputs"]["q"]
    assert point[0] == 15 and point[1] == 26 and package["core"] == bare["core"]
    assert package["size"] == [16, 16, 16] and io_package.restore(package) == bare
    assert all(p[0] <= 14 for p in package["io_package"]["frame"])
    assert h.audit(bare, package)["status"] == "PASS"
    assert {tuple(row[:3]) for row in package["blocks"] if row[0] == 15} == {
        tuple(point), lvs.shift(tuple(point), lvs.DOWN)}
    with pytest.raises(ValueError, match="core identity"):
        wrong = deepcopy(package)
        wrong["core"]["high"][0] -= 1
        h.audit(bare, wrong)


def test_old_edge_contact_is_not_external_even_with_an_open_face(monkeypatch):
    bare = _side_fixture(14)
    # Reproduce the old route. The uncovered east face is still part of Core.
    monkeypatch.setattr(io_package.Routing, "output", io_package.Routing._output)
    route = io_package.Routing(bare, set())
    route.run(turn=(0, lvs.SIDE["east"]))
    package = io_package._finish(bare, route, (), False)
    assert package["outputs"]["q"][0] == 14
    with pytest.raises(ValueError, match="inclusive core"):
        h.audit(bare, package)


def test_a_shift_to_the_next_chunk_is_not_a_legal_pad_solution():
    bare = _side_fixture(15)
    route = io_package.Routing(bare, set())
    with pytest.raises(ValueError, match="add a chunk"):
        route.run(turn=(0, lvs.SIDE["east"]))
    assert route.high == tuple(bare["high"])


@pytest.mark.parametrize(
    "failure",
    (
        "inverter",
        "duration",
        "direction",
        "elevation",
        "bypass",
        "frame",
        "timing",
        "lead",
        "count",
        "foreign",
    ),
)
def test_package_evidence_rejects_real_and_metadata_faults(failure):
    bare = demo()
    pack = deepcopy(io_package.package(bare))
    meta = pack["io_package"]
    span = meta["links"][0]

    def edit(q, raw):
        row = next(r for r in pack["blocks"] if r[:3] == q)
        row[3] = raw

    if failure == "inverter":
        edit([8, 25, 3], "glass")
    elif failure == "duration":
        meta["routes"][-1]["delay_rt"] += 1
    elif failure == "direction":
        span["actuator"] = "north"
    elif failure == "elevation":
        meta["y"] += 1
    elif failure == "bypass":
        span["receiver"] = span["destination"]
    elif failure == "frame":
        edit(meta["frame"][0], "cyan_concrete")
    elif failure == "timing":
        edit(span["launch"], "repeater[delay=2,facing=east]")
    elif failure == "lead":
        meta["routes"][-1]["points"].pop(1)
    elif failure == "count":
        meta["functional_blocks"] += 1
    else:
        pack["blocks"].append([5, 17, 5, "glass", "IO", "package_frame"])
    with pytest.raises(ValueError):
        h.audit(bare, pack)


def _dense_package(turn, lift, *, distance=2, second=False):
    """A two-stage inlet and optional same-face raised lamp, without the emitter."""
    from rededa.pnr.die_shape import from_layout

    north = "repeater[delay=1,facing=north]"
    lever = "lever[face=wall,facing=north]"
    high, edge = (25, 7) if lift else (26, 6)
    if second:
        high, edge = 26, 8
    old_in, old_seat = (8, 20, 0), (8, 20, 1)
    base = {
        (0, 15, 0): "glass",
        (15, 30, edge): "glass",
        old_in: lever,
        old_seat: "cyan_concrete",
        (8, 20, 2): north,
        (8, 19, 2): "glass",
        (8, 20, 3): "cyan_concrete",
        (8, 20, 4): north,
        (8, 19, 4): "glass",
        (8, 20, 5): "cyan_concrete",
    }
    height = 22 if lift else high
    for y in range(21, height + 1):
        base[8, y, 5] = "redstone_torch" if y % 2 else "cyan_concrete"
    base[8, height, 6], base[8, height - 1, 6] = north, "glass"
    old_out = (8, height, edge)
    if lift:
        base[old_out] = lvs.LAMP
        if second:
            base[8, height, 7], base[8, height - 1, 7] = north, "glass"
    old_driver = old_out if lift else (8, height, 5)

    def rows(blocks):
        return [[*p, b, "wire", "signal"] for p, b in sorted(blocks.items())]

    bare = dict(
        format="weave/3",
        inputs={"p": old_in},
        outputs={"q": old_out},
        registers={},
        events=[],
        cells=[],
        clock=None,
        distributed_io=not lift,
        low=[0, 15, 0],
        high=[15, 30, edge],
        size=[16, 16, edge + 1],
        pads=[
            dict(kind="input", name="p", contact=old_in, socket=old_seat, facing="north"),
            dict(
                kind="output",
                name="q",
                contact=old_out,
                socket=old_driver,
                facing="south",
                **({} if lift else dict(source="logic")),
            ),
        ],
        blocks=rows(base),
    )
    after = base.copy()
    del after[old_in], after[old_seat]
    x = 8 + distance if turn else 8
    contact, seat = (x, high, 0), (x, high, 1)
    reader = (x, 20, 1 if turn else 3)
    head, door = (x, high - 1, 2), (x, high - 1, 1)
    bulb, sensor = (x, 20, 2), (x, 21, 2)
    after.update(
        {
            contact: lever,
            seat: "cyan_concrete",
            bulb: lvs.BULB,
            sensor: "observer[facing=up]",
            door: "iron_trapdoor[half=bottom,facing=north]",
            reader: "comparator[mode=compare,facing=" + ("south" if turn else "north") + "]",
            lvs.shift(reader, lvs.DOWN): "glass",
        }
    )
    for y in range(22, high):
        after[x, y, 2] = "deepslate_brick_wall[east=low,west=low,up=false]"
        for dx in (-1, 1):
            after[x + dx, y, 2] = "gray_stained_glass"
    destination = (x, 20, 0 if turn else 4)
    if turn:
        for i in range(10, x):
            after[i, 20, 0] = "repeater[delay=1,facing=east]"
            after[i, 19, 0] = "glass"
        after.update(
            {
                destination: "cyan_concrete",
                (9, 20, 0): "repeater[delay=1,facing=east]",
                old_in: "cyan_concrete",
                old_seat: north,
                (9, 19, 0): "glass",
                (8, 19, 1): "glass",
            }
        )
    new_out, new_driver = old_out, old_driver
    out_mode, out_delay, out_delta = "keep", 0, 0
    out_points = [old_out, old_driver]
    if second:
        del after[old_out], after[8, 22, 7]
        new_out, new_driver = (8, 26, 8), (8, 26, 7)
        after.update(
            {
                (8, 22, 6): "redstone_wall_torch[facing=south]",
                (8, 23, 6): "cyan_concrete",
                (9, 23, 6): "redstone_wall_torch[facing=east]",
                (9, 24, 6): "cyan_concrete",
                (9, 24, 7): "redstone_wall_torch[facing=south]",
                (9, 25, 7): "cyan_concrete",
                (8, 25, 7): "redstone_wall_torch[facing=west]",
                new_driver: "cyan_concrete",
                new_out: lvs.LAMP,
            }
        )
        out_mode, out_delay, out_delta = "lift", 4, 2
        out_points = [(8, 22, 5), (8, 23, 6), (9, 24, 6), (9, 25, 7), new_driver, new_out]
    elif lift:
        del after[old_out]
        new_out, new_driver = (8, 25, 7), (8, 25, 6)
        after.update(
            {
                (8, 22, 6): "redstone_wall_torch[facing=south]",
                (8, 23, 6): "cyan_concrete",
                (8, 24, 6): "redstone_torch",
                new_driver: "cyan_concrete",
                new_out: lvs.LAMP,
            }
        )
        out_mode, out_delay, out_delta = "lift", 2, 1
        out_points = [(8, 22, 5), (8, 23, 6), new_driver, new_out]
    frame = (2, 16, 0)
    after[frame] = "glass"
    board = deepcopy(bare)
    board["blocks"] = rows(after)
    board["inputs"]["p"], board["outputs"]["q"] = contact, new_out
    board["pads"][0].update(contact=contact, socket=seat)
    board["pads"][1].update(contact=new_out, socket=new_driver)
    link = dict(
        kind="input",
        name="p",
        feed="lever",
        actuator="north",
        contact=contact,
        socket=seat,
        launch=contact,
        cap=seat,
        source=door,
        head=head,
        receiver=bulb,
        observer=sensor,
        reader=reader,
        destination=destination,
    )
    if turn:
        link.update(toe="turn")
    in_route = dict(
        kind="input",
        name="p",
        contact=contact,
        socket=seat,
        old_contact=old_in,
        old_socket=old_seat,
        facing="north",
        mode="wall",
        delay_rt=distance + 2 if turn else 2,
        delta_rt=distance + 2 if turn else 1,
        points=[contact, seat, seat, door, head, sensor, bulb, destination]
        + ([old_in, (8, 20, 2)] if turn else []),
    )
    out_route = dict(
        kind="output",
        name="q",
        contact=new_out,
        socket=new_driver,
        old_contact=old_out,
        old_socket=old_driver,
        facing="south",
        mode=out_mode,
        delay_rt=out_delay,
        delta_rt=out_delta,
        points=out_points,
    )
    board["io_package"] = dict(
        format="minechip/io-package-1",
        y=high,
        frame=[frame],
        frame_blocks=1,
        mask_sites=0,
        functional_blocks=len(after) - 1,
        bare_sha256=h._hash(bare),
        links=[link],
        bare=dict(from_layout(bare), loaded_chunks=1),
        finished=dict(from_layout(board), loaded_chunks=1),
        routes=[in_route, out_route],
    )
    return bare, board


@pytest.mark.parametrize("turn", [False, True])
@pytest.mark.parametrize("lift", [False, True])
def test_direct_lever_descent_stacked_return_and_lifted_lamp(turn, lift):
    bare, packaged = _dense_package(turn, lift)
    report = h.audit(bare, packaged)
    assert report["packaged_delay_rt"] - report["bare_delay_rt"] == (4 if turn else 1) + int(lift)
    for value in (0, 1):
        assert lvs.extract(bare).values({"p": value}) == lvs.extract(packaged).values({"p": value})
    with pytest.raises(ValueError):
        damaged = deepcopy(packaged)
        damaged["io_package"]["routes"][0]["delta_rt"] += 1
        h.audit(bare, damaged)
    with pytest.raises(ValueError):
        damaged = deepcopy(packaged)
        damaged["io_package"]["routes"][1]["points"].pop(0)
        h.audit(bare, damaged)


def _packed_word_cell():
    """A real one-shot and one locked storage bit beside a dense control wall."""
    _, board = _dense_package(False, False)
    board.update(clock="clk", sram={"mode": "1R1W"})
    board["inputs"]["clk"] = (1, 26, 0)
    board["pads"].append(
        dict(kind="clock", name="clk", contact=(1, 26, 0), socket=(1, 26, 1), facing="north")
    )
    points = {
        (1, 26, 0): "lever[face=wall,facing=north]",
        (1, 26, 1): "cyan_concrete",
        (2, 26, 1): "redstone_wall_torch[facing=east]",
        (3, 26, 1): "repeater[facing=west]",
        (4, 26, 1): "cyan_concrete",
        (1, 26, 2): "repeater[facing=north]",
        (1, 26, 3): "cyan_concrete",
        (2, 26, 3): "repeater[facing=west]",
        (3, 26, 3): "repeater[facing=west]",
        (4, 26, 3): "cyan_concrete",
        (4, 26, 2): "repeater[delay=3,facing=south]",
        (4, 27, 1): "redstone_torch",
        (4, 28, 1): "cyan_concrete",
        (4, 29, 1): "redstone_torch",
        (4, 30, 1): "cyan_concrete",
        (5, 30, 1): "repeater[facing=west]",
        (6, 30, 1): "repeater[facing=north]",
        (6, 30, 0): "black_terracotta",
    }
    for p, raw in tuple(points.items()):
        if raw.startswith("repeater"):
            points[lvs.shift(p, lvs.DOWN)] = "glass"
    board["blocks"].extend([*p, raw, "cell", "test"] for p, raw in sorted(points.items()))
    board["registers"] = {"s": dict(q=(6, 30, 1), slave=(6, 30, 1), d=(6, 30, 0), lock=(5, 30, 1))}
    return board


def test_word_cell_package_separates_command_walls_from_q_returns():
    from rededa.verify import memory_ticks

    board = _packed_word_cell()
    e = lvs.Extractor(board)
    phy = e.extract()
    assert phy.stats["clocked_bits"] == 1 and phy.stats["edge_receivers"] == 1
    assert phy.stats["cts"]["pulse_width_rt"] == 4
    memory_ticks.bind(e, phy.stats)
    assert set(e.reg) == {"s"} and "tap" not in e.reg["s"]
    assert phy.values({"p": 1}, {"s": 1})["next"] == {"s": False}
    reader, link = next(iter(e.external_links.items()))
    devices, _ = preview.extract(board)
    assert devices[reader].rear == (link["receiver"],)
    assert devices[link["source"]].rear == (link["contact"],)
    link["receiver"] = e.reg["s"]["q"]
    with pytest.raises(lvs.RuleError, match="RAM.EXTERNAL"):
        memory_ticks.bind(e, phy.stats)


@pytest.mark.parametrize("fault", ["extra-sensor", "missing-return", "overlap"])
def test_word_cell_package_still_accounts_for_all_feedback_mechanisms(fault):
    from rededa.synth import wordcells

    board = _packed_word_cell()
    if fault == "extra-sensor":
        board["blocks"].append([3, 16, 5, "observer[facing=up]", "x", "x"])
    elif fault == "missing-return":
        board["memories"] = {"peripheral_bits": 1}
    e = lvs.Extractor(board)
    e.trace_devices()
    if fault == "overlap":
        link = next(iter(e.external_links.values()))
        e.memory_walls.add(link["head"])
    with pytest.raises(lvs.RuleError, match="RAM.EDGE|RAM.ORPHAN"):
        wordcells.extract(e)


@pytest.mark.parametrize("distance", [2, 3, 4, 5])
def test_dense_input_traces_the_entire_inline_run_and_lamp_prefix(distance):
    bare, packaged = _dense_package(True, True, distance=distance, second=True)
    report = h.audit(bare, packaged)
    assert [p["delta_rt"] for p in report["paths"]] == [distance + 2, 2]
    assert report["packaged_delay_rt"] - report["bare_delay_rt"] == distance + 4
    bad = deepcopy(packaged)
    bad["io_package"]["routes"][1]["delta_rt"] += 1
    with pytest.raises(ValueError, match="original lamp"):
        h.audit(bare, bad)
    bad = deepcopy(packaged)
    row = next(v for v in bad["blocks"] if v[:3] == [8 + distance - 1, 20, 0])
    row[3] = row[3].replace("delay=1", "delay=2")
    with pytest.raises(ValueError):
        h.audit(bare, bad)


def test_program_service_aperture_recomputed_from_editable_coordinates():
    from test_hybrid_lvs_rom import _tile

    layout, _ = _tile(9)
    e = lvs.Extractor(layout)
    e.extract()
    window = dict(axis=2, plane=28, start=-9, end=-2, y=76, contacts=20)
    h._service_window(e, set(), window)
    for k in window:
        with pytest.raises(ValueError):
            h._service_window(e, set(), dict(window, **{k: window[k] + 1}))
    with pytest.raises(ValueError, match="crosses"):
        h._service_window(e, {(-4, 76, 28)}, window)


def test_discarded_lamp_bed_cannot_hide_an_unrouted_functional_block():
    bare, board = _dense_package(False, True)
    bed = next(r for r in board["blocks"] if r[:3] == [8, 21, 6])
    bed[3] = "cyan_concrete"
    with pytest.raises(ValueError, match="outside a verified package route"):
        h.audit(bare, board)


def test_lamp_bed_must_be_unobserved_and_have_no_other_support_role():
    bare, _ = _dense_package(False, True)
    e = lvs.Extractor(bare)
    bed, diode, side = (8, 21, 6), (8, 22, 6), (9, 21, 6)
    assert h._private_lamp_bed(e, bed, diode)
    e.kinds[side] = lvs.WALL
    assert not h._private_lamp_bed(e, bed, diode)
    e.kinds[side] = "observer"
    e.b[side] = "observer[facing=west]"
    assert not h._private_lamp_bed(e, bed, diode)
    e.kinds[side] = "redstone_wall_torch"
    e.dirs[side] = lvs.SIDE["west"]
    assert not h._private_lamp_bed(e, bed, diode)


def _split_bank():
    """One control fans out below a glass partition on the outlet shelf."""
    b = demo()
    body = {tuple(r[:3]): r[3] for r in b["blocks"]}
    for x in range(9, 27):
        body[x, 20, 3] = "repeater[delay=1,facing=west]" if x % 2 else "cyan_concrete"
        if x % 2:
            body[x, 19, 3] = "glass"
    for i, x in enumerate((18, 26)):
        for y in range(21, 27):
            body[x, y, 3] = "redstone_torch" if y % 2 else "cyan_concrete"
        body[x, 26, 4] = "repeater[delay=1,facing=north]"
        body[x, 25, 4] = "glass"
        name = f"r{i}"
        b["outputs"][name] = [x, 26, 4]
        b["pads"].append(dict(kind="output", name=name, contact=[x, 26, 4],
                              socket=[x, 26, 3], facing="south", source="logic"))
    for k in range(16):
        body[15, 26, k] = body[k + 16, 26, 0] = "gray_stained_glass"
    body[31, 30, 15] = "glass"
    b.update(high=[31, 30, 15], size=[32, 16, 16],
             blocks=[[*q, s, "wire", "signal"] for q, s in sorted(body.items())])
    return b


def test_bank_restarts_after_partial_removal_and_turns_outside_in():
    from rededa.pnr.io_package_route import Routing

    bare = _split_bank()
    failed = Routing(bare, set())
    with pytest.raises(ValueError, match="no output escape"):
        failed.run()
    assert (18, 26, 4) in failed.removed
    board = io_package.package(bare)
    assert io_package.restore(board) == bare
    report = h.audit(bare, board)
    assert report["status"] == "PASS" and report["contacts"] == 4 and report["pad_y"] == 26
    info = board["io_package"]
    assert info["bare"]["loaded_chunks"] == info["finished"]["loaded_chunks"] == 2
    assert [r["old_socket"][0] for r in info["routes"] if r["facing"] == "east"] == [26, 18]
    assert all(p["contact"][2] == 0 if p["facing"] == "north" else p["contact"][0] == 31
               for p in board["pads"])
    permuted = deepcopy(bare)
    permuted["pads"].reverse()
    for p in permuted["pads"]:
        aliases = permuted[p["kind"] + "s"]
        p["name"], old = "v_" + p["name"], p["name"]
        aliases[p["name"]] = aliases.pop(old)
    assert io_package.package(permuted)["blocks"] == board["blocks"]


def test_no_inset_pad_when_both_perpendicular_faces_are_blocked():
    bare = _split_bank()
    for z in range(1, 16):
        bare["blocks"].append([31, 26, z, "gray_stained_glass", "wire", "signal"])
    original = deepcopy(bare)
    with pytest.raises(ValueError, match="no output escape"):
        io_package.package(bare)
    assert bare == original
