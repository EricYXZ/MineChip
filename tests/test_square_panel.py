"""Exercise the real 16x16 lamp escape, clock, ROM and deck without routing an ALU."""

from functools import lru_cache
import hashlib
from itertools import product
import json
import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from rededa import (
    camera_plan,
    closure,
    die,
    fabric,
    lvs,
    padcheck,
    panel_stage,
    pixel_panel,
    program_bus,
    showcase,
    socket_proof,
)

CONTROLS = ["reset", "pause", "up", "right", "down", "left", "wrap", "seed"]
ADDRESS = [f"pc{i}" for i in range(6)]
ROM = [f"rom_data[{i}]" for i in range(32)]


def circuit(total, count):
    state = [f"q{i}" for i in range(total - len(ADDRESS))] + ADDRESS
    inputs = {name: total + i + 2 for i, name in enumerate(CONTROLS + ROM)}
    c = fabric.Circuit(inputs, {name: i + 2 for i, name in enumerate(state)}, "clk")
    c.outputs = {f"led[{i}]": i + 2 for i in range(count)}
    # Deliberately alternate high and low bits to distinguish physical outputs.
    words = [(0x9E3779B9 * i) & 0xFFFFFFFF for i in range(64)]
    return program_bus.bind(c, dict(data=ROM, projected_address=ADDRESS, words=words, socket=True))


@pytest.mark.parametrize("columns", [17, 18, 19, 24, 27, 32])
def test_square_bank_uses_distinct_pc_column(columns):
    c = circuit(16 * columns, 256)
    names = pixel_panel.bank_order(c, list(c.state)[::-1], columns, "16x16")
    assert sorted(names) == sorted(c.state)
    start = (columns - 16) // 2
    for row in range(16):
        begin = row * columns + start
        assert names[begin : begin + 16] == [f"q{16 * row + col}" for col in reversed(range(16))]
    assert names[columns - 1 :: columns][:6] == ADDRESS


def test_square_panel_rejects_partial_aliases_and_address_overlap():
    c = circuit(304, 256)
    with pytest.raises(ValueError, match="independent column"):
        pixel_panel.bank_order(c, list(c.state), 16, "16x16")
    with pytest.raises(ValueError, match="16 rows"):
        pixel_panel.bank_order(c, list(c.state), 20, "16x16")
    with pytest.raises(ValueError, match="permutation"):
        pixel_panel.bank_order(c, list(c.state)[:-1] + ["q0"], 18, "16x16")
    c.program["address"][0] = "q0"
    with pytest.raises(ValueError, match="independent column"):
        pixel_panel.bank_order(c, list(c.state), 18, "16x16")
    c.outputs["led[100]"] = c.outputs["led[101]"]
    with pytest.raises(ValueError, match="256 unique"):
        pixel_panel.bank_order(c, list(c.state), 18, "16x16")


def fixture(*, panel="16x16", columns=18, total=298, nx=108, nz=100, htree=True):
    """Build a real clock and register receiver array. Tie D low outside the fixture."""
    width, height = pixel_panel.SIZES[panel]
    c = circuit(total, width * height)
    p = die.Geometry(clock="clk", base=110)
    p.packed, p.front, p.io = True, False, "pads"
    p.pins = {}
    p.depth, p.half_rt = 24, 392
    p.top = p.base + 4 * p.depth
    p.plan = SimpleNamespace(c=c)
    pack = p.pack = SimpleNamespace(
        lamp_panel=panel,
        plan=p.plan,
        sites={},
        fixed={},
        left={},
        ring=True,
        tree=True,
        htree=htree,
        buried=True,
        console=True,
    )
    order = pixel_panel.bank_order(c, list(c.state), columns, panel)
    rows = math.ceil(total / columns)
    for i, name in enumerate(order):
        col, row = i % columns, i // columns
        x = 4 * col + round((nx - 4 * columns) * col / (columns - 1))
        z = 2 * row + round((nz - 2 * rows) * row / (rows - 1))
        pack.sites[name] = (2 * x, 2 * z)
        pack.left[0, c.state[name]] = x + 2
        pack.fixed[0, c.state[name]] = z
        p.solid((2 * x, p.top, 2 * z), "constant0")
    pixel_panel.switch_sites(pack, nx, nz)
    pack.coord = pack.fixed
    pack.spans = {k: SimpleNamespace(launch=x) for k, x in pack.left.items()}
    p.sources()
    p.bank()
    program_bus.attach(p)
    pixel_panel.attach(p)
    socket_proof.paint(p)
    p.refresh()
    return p


@pytest.mark.parametrize(("panel", "htree"), [("16x16", True), ("16x16", False), ("8x16", True)])
def test_complete_ragged_bank_and_clock_drive_only_their_own_lamps(panel, htree):
    p = fixture(panel=panel, htree=htree)
    c = p.plan.c
    size = 256 if panel == "16x16" else 128
    width = size // 16
    edge = -36 if size == 256 else -28
    assert len(p.pads) == size + 10
    assert set(v[2] for v in [*p.inputs.values(), *p.outputs.values(), p.oscillator["run"]]) == {
        edge
    }
    assert len([b for b in p.blocks.values() if b == "redstone_lamp"]) == size
    assert all("redstone_wire" not in b for b in p.blocks.values())
    # Extract using only in-world materials and coordinates. This also
    # checks feedback columns, side-lock isolation and all clock sinks.
    extractor = lvs.Extractor(vars(p), p.blocks)
    physical = extractor.extract()
    assert physical.stats["cts"]["skew_rt"] == 0
    assert physical.stats["clocked_bits"] == len(c.state)
    pins = padcheck.verify(vars(p), physical)
    assert pins["status"] == "PASS" and pins["contacts"] == size + 10
    signed = closure._lamp_panel(
        dict(outputs=p.outputs, lamp_panel=panel), dict(physical=dict(lamp_panel=panel)), pins
    )
    assert signed["size"] == [width, 16] and signed["pitch"] == 2
    assert signed["rows"][15][-1] == f"led[{size - 1}]"
    x, y, z = signed["top_left"]
    assert p.outputs[f"led[{size - 1}]"] == (x - 2 * (width - 1), y - 30, z)
    if panel == "16x16":
        # Both outer lanes of each odd row use the minimum legal escape.
        for row in range(1, 16, 2):
            for col in (0, 15):
                lx, ly, _ = p.outputs[f"led[{row * width + col}]"]
                assert p.blocks[lx, ly, -34] == p.palette["register"]
                assert p.blocks[lx, ly, -35].startswith("repeater[")
    # Independent cones plus both logic levels cover every combination,
    # including interaction with non-display registers or any primary pin.
    graph = physical.graph

    @lru_cache(None)
    def cone(net):
        op, children = graph["nodes"][net]
        if op in {"IN", "STATE"}:
            return frozenset({net})
        return frozenset().union(*(cone(n) for n in children))

    for i in range(size):
        assert cone(graph["outputs"][f"led[{i}]"]) == {graph["state"][f"q{i}"]}
    for bit in (0, 1):
        result = physical.values(
            dict.fromkeys(graph["inputs"], 1 - bit), dict.fromkeys(graph["state"], bit)
        )
        assert set(result["outputs"].values()) == {bit}
    # The six PC taps and every return wire stay live alongside the wider display.
    info = json.loads(json.dumps(p.program_rom))
    nets = dict(state=c.state, program_rom={"data": c.program_pins})
    assert program_bus._check_port(info, nets, vars(p), extractor, c.program["words"]) > 0


def test_square_trim_signs_camera_and_minimum_clearance():
    p = fixture()
    data = dict(
        panel_labels=dict(
            title=["MINECHIP", "贪吃蛇", "SNAKE", "16 × 16"],
            cards=[["16 × 16"], ["VexRiscv"], ["初始长度 3", "长度达32胜"],
                   ["操作说明"], ["重新开局"]],
        ),
        top="vex_snake",
        lamp_panel="16x16",
        pads=p.pads,
        oscillator=p.oscillator,
        blocks=[p.low, p.high],
    )
    scene = showcase.design(data)
    assert scene["title"] == ["MINECHIP", "贪吃蛇", "SNAKE", "16 × 16"]
    _check_stands(scene)
    assert panel_stage.design({k: v for k, v in data.items() if k != "lamp_panel"}) == scene
    labels = {line for annotation in scene["annotations"] for line in annotation["lines"]}
    assert {"16 × 16", "VexRiscv", "初始长度 3", "长度达32胜"} <= labels
    assert {name.upper() for name in CONTROLS} | {"RUN", "STEP"} <= labels
    assert scene["stats"]["signs"] == 15
    assert scene["stats"]["clearance"] >= 1
    assert len(scene["terminals"]["outputs"]) == 256
    left, right, back, front = panel_stage.deck_bounds(p.pads)
    assert scene["box"][0][0] == left and scene["box"][1][0] == right
    assert scene["box"][0][2] == back and scene["box"][1][2] == front
    assert left <= scene["spawn"][0] <= right and back <= scene["spawn"][2] <= front
    spec = dict(inputs="0" * 9, expected=[{"out": "0" * 256}, {"out": "0" * 255 + "1"}])
    camera = camera_plan.clocked_plan(scene, spec, full=True)
    assert camera["width"] == camera["height"] == 1080
    assert [v["edge"] for v in camera["views"]] == [0, 0, 2, 2]
    assert pixel_panel.north_edge("4x6") == -18 and pixel_panel.north_edge("8x16") == -28


@pytest.mark.parametrize("fault", ["duplicate", "offset", "geometry", "missing"])
def test_operator_deck_rejects_mixed_or_incomplete_lamp_planes(fault):
    lamps = [
        dict(kind="output", contact=[2 * (i % 16), 80 + 2 * (i // 16), -36]) for i in range(256)
    ]
    if fault == "duplicate":
        lamps[0] = lamps[1]
    elif fault == "offset":
        lamps[-1]["contact"][2] += 1
    elif fault == "missing":
        lamps.pop()
    panel = "8x16" if fault == "geometry" else "16x16"
    with pytest.raises(ValueError, match="one complete, planar"):
        panel_stage.design(
            dict(top="vex_snake", lamp_panel=panel, pads=lamps, blocks=[(0, 60, -36), (60, 112, 0)])
        )


def _stage_blocks(commands):
    """Independently expand the actual placement instructions, including signs."""
    cells = {}
    for command in commands:
        prefix, material = command.split(" minecraft:", 1)
        op, *coords = prefix.split()
        assert op in ("setblock", "fill")
        start = list(map(int, coords[:3]))
        end = start if op == "setblock" else list(map(int, coords[3:]))
        for point in product(*(range(a, b + 1) for a, b in zip(start, end, strict=True))):
            assert point not in cells
            cells[point] = material.split("[", 1)[0]
    return cells


def _check_stands(scene):
    cells = _stage_blocks(scene["commands"])
    controls = scene["terminals"]["inputs"]
    assert controls == [r for r in scene["markers"] if r["kind"] != "output"]
    assert len(controls) == 10
    for record in controls:
        x, feet, z = record["stand"]
        px, py, pz = record["pin"]
        assert not record["flight"] and record["facing"] == "north"
        assert x == px and 2 <= pz - z <= 4
        assert (x, feet, z) not in cells and (x, feet + 1, z) not in cells
        assert not cells[x, feet - 1, z].endswith(("_sign", "_slab"))
        eye = (x + 0.5, feet + 1.62, z + 0.5)
        lever = (px + 0.5, py + 0.5, pz + 0.75)
        assert math.dist(eye, lever) <= 4.5
        for i in range(65):
            ray = tuple(math.floor(a + (b - a) * i / 64) for a, b in zip(eye, lever, strict=True))
            assert ray not in cells, (record["name"], ray)
    return {record["name"]: record["stand"] for record in controls}


@pytest.mark.parametrize(
    "top,panel,first_x,front,clock_x,lamp_x,lamp_y,period,sha",
    [
        (
            "vex_snake",
            "16x16",
            160,
            -34,
            157,
            160,
            109,
            1796,
            "fcfc6edce316a4fee919af7d8efbe9c27ebc4b60e6982ed7ec41b3357f5ff9a6",
        ),
        (
            "vex_flash8",
            "8x16",
            116,
            -22,
            103,
            116,
            109,
            1568,
            "745b866481d7d81b84bd44636dbf0692689ad4402a3f6e38df147ad66018cc72",
        ),
        (
            "serv_falling_compact",
            "4x6",
            102,
            -18,
            87,
            92,
            87,
            1232,
            "6ef574f28c825262a31ede8ae354d66624fb61d5e09557d84198209123755ccf",
        ),
    ],
    ids=["snake-16x16", "flash-8x16", "compact-4x6"],
)
def test_released_decks_keep_certified_commands_and_clear_all_controls(
    top, panel, first_x, front, clock_x, lamp_x, lamp_y, period, sha
):
    # Small snapshots of the released contact geometry. No saved world or
    # unsigned build directory is needed to reproduce these command hashes.
    width, height = pixel_panel.SIZES[panel]
    names = (
        CONTROLS
        if top == "vex_snake"
        else ["reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4))]
    )

    def pad(name, kind, x, y):
        contact = [x, y, front]
        socket = contact if kind == "output" else [x, y, front + 1]
        return dict(name=name, kind=kind, contact=contact, socket=socket, facing="north")

    pads = [pad(name, "input", first_x - 2 * i, 66) for i, name in enumerate(names)]
    pads.extend([pad("clk", "clock", clock_x, 70), pad("RUN", "run", clock_x + 5, 70)])
    pads.extend(
        pad(f"led[{i}]", "output", lamp_x - 2 * (i % width), lamp_y - 2 * (i // width))
        for i in range(width * height)
    )
    scene = showcase.design(
        dict(
            top=top,
            panel_labels=json.loads(
                Path(__file__).with_name("fixtures").joinpath("released_panel_labels.json").read_bytes()
            )[top],
            lamp_panel=panel,
            pads=pads,
            oscillator=dict(period_gt=period),
            blocks=[(0, 54, front), (330, 195, 322)],
        )
    )
    commands = "\n".join(scene["commands"]) + "\n"
    assert hashlib.sha256(commands.encode("utf-8")).hexdigest() == sha
    stands = _check_stands(scene)
    if panel == "16x16":
        assert stands["down"] == [152, 66, -38]  # On the lowest copper step.
        assert stands["right"] == [154, 65, -38]  # Below the taller stair.
        assert stands["clk"] == [157, 69, -38]  # On the manual clock landing.
    if panel == "8x16":
        assert stands["slot[0]"] == [112, 66, -24]  # High stair blocks the old position.


@pytest.mark.parametrize("defect", ["floor", "slab", "head", "sign", "sight", "height"])
def test_invalid_positions_are_never_recommended(defect):
    stage = SimpleNamespace(cells={(1, 64, -4): showcase.CERAMIC}, signs={})
    if defect == "floor":
        stage.cells.clear()
    elif defect == "slab":
        stage.cells[1, 64, -4] = "smooth_quartz_slab[type=bottom]"
    elif defect == "head":
        stage.cells[1, 66, -4] = showcase.COPPER
    elif defect == "sign":
        stage.signs[1, 65, -4] = "warped_wall_sign"
    elif defect == "sight":
        stage.signs[1, 66, -2] = "dark_oak_wall_sign"
    elif defect == "height":
        stage.cells = {(1, 60, -4): showcase.EDGE}
    with pytest.raises(ValueError, match="no clear standing position"):
        panel_stage._stand(stage, (1, 66, 0))
