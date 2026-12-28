"""Inspect the emitted vanilla commands, independently of the layout builder."""

from __future__ import annotations

import json
import math
from collections import Counter
from itertools import product
from pathlib import Path
from zipfile import ZipFile

import nbtlib as n
import numpy as np
import pytest

from rededa.showcase import design

ROOT = Path(__file__).resolve().parents[1]
FACES = {"north": (0, 0, -1), "south": (0, 0, 1), "west": (-1, 0, 0), "east": (1, 0, 0)}


def sample(w=21, h=35, d=32, nin=9, nout=5, base=65):
    lo = (-7, base, -11)
    hi = (w - 8, base + h - 1, d - 12)
    blocks = [[*lo, "cyan_concrete"], [*hi, "blue_concrete"]]
    for j, color in enumerate(["lime", "magenta", "red", "orange", "yellow"]):
        blocks.append([lo[0] + 1, lo[1] + j + 1, lo[2] + 1, color + "_concrete"])
    inputs = {f"i[{i}]": [lo[0] + i % w, base, lo[2] + i // w] for i in range(nin)}
    outputs = {f"q[{i}]": [lo[0] + i % w, hi[1], lo[2] + i // w] for i in range(nout)}
    stages = [
        {
            "stage": j,
            "y": base + 2 + j * 4,
            "axis": "Z" if j % 2 else "X",
            "nets": [j, j + 1],
        }
        for j in range((h - 3) // 4 + 1)
    ]
    return {
        "top": "gray_pipeline",
        "blocks": blocks,
        "inputs": inputs,
        "outputs": outputs,
        "registers": {},
        "stages": stages,
        "events": [],
        "clock": None,
        "low": list(lo),
        "high": list(hi),
    }


def unpack(scene):
    """Replay the command language symbolically. Every coordinate is unique."""
    voxels = {}
    for cmd in scene["commands"]:
        assert "\n" not in cmd and "\r" not in cmd
        head, state = cmd.split(" minecraft:", 1)
        op, *args = head.split()
        assert op in ("fill", "setblock")
        assert len(args) == (6 if op == "fill" else 3)
        a = tuple(map(int, args[:3]))
        b = tuple(map(int, args[3:])) if op == "fill" else a
        shape = [v - u + 1 for u, v in zip(a, b, strict=True)]
        assert min(shape) > 0 and math.prod(shape) <= 32768
        name = state.split("[")[0]
        assert not any(
            k in name
            for k in (
                "redstone",
                "repeater",
                "comparator",
                "lever",
                "observer",
                "powered_rail",
                "_button",
                "command_block",
                "_bulb",
                "piston",
                "_door",
            )
        )
        if name.endswith("_sign"):
            assert op == "setblock"
            block, payload = state.split("{", 1)
            tag = n.parse_nbt("{" + payload)
            lines = tag["front_text"]["messages"]
            assert (
                len(lines) == 4
                and tag["is_waxed"]
                and tag["front_text"]["has_glowing_text"]
            )
            assert all(isinstance(s, n.String) for s in lines)
            if "_wall_sign" in block:
                face = block.split("facing=")[1][:-1]
                anchor = tuple(u - v for u, v in zip(a, FACES[face], strict=True))
            else:
                anchor = (a[0], a[1] - 1, a[2])
                assert tag["back_text"]["messages"] == lines
            assert anchor in voxels
        else:
            assert "{" not in state and " " not in state
        for x, y, z in product(*(range(u, v + 1) for u, v in zip(a, b, strict=True))):
            assert (x, y, z) not in voxels
            voxels[x, y, z] = name
    return voxels


def check_projection(layout, scene, voxels):
    # Independent projection of the full block volume into the game camera.
    # A corner of a unit cube can exceed its center on any screen edge.
    centers = (
        np.asarray([*voxels, *(q[:3] for q in layout["blocks"])], dtype=float) + 0.5
    )
    for key in ("overview", "iso", "front", "top"):
        x, y, z, yaw, pitch = scene["views"][key]
        yaw, pitch = map(math.radians, (yaw, pitch))
        eye = np.array([x, y + 1.62, z])
        forward = np.array(
            [
                -math.sin(yaw) * math.cos(pitch),
                -math.sin(pitch),
                math.cos(yaw) * math.cos(pitch),
            ]
        )
        horizontal = np.array([-math.cos(yaw), 0, -math.sin(yaw)])
        vertical = np.cross(horizontal, forward)
        for axis, width in ((horizontal, 1.6), (vertical, 1.0)):
            for sign in (1, -1):
                plane = (
                    sign * axis - 0.89 * width * math.tan(math.radians(35)) * forward
                )
                assert (
                    np.max((centers - eye) @ plane) + 0.5 * np.abs(plane).sum() < 0
                ), key


def check_scene(layout):
    original = json.dumps(layout)
    s = design(layout)
    assert json.dumps(layout) == original
    assert json.loads(json.dumps(s, ensure_ascii=False)) == s
    vox = unpack(s)
    check_projection(layout, s, vox)
    assert len(vox) == s["stats"]["blocks"]
    assert len(s["commands"]) == s["stats"]["commands"]
    assert len(s["annotations"]) == s["stats"]["signs"]
    assert Counter(vox.values()) == s["stats"]["materials"]
    assert len({(x, z) for x, y, z in vox}) == s["stats"]["footprint"]
    lo, hi = layout["low"], layout["high"]
    gaps = [
        max(max(l - v, v - h) for l, v, h in zip(lo, p, hi, strict=True)) - 1
        for p in vox
    ]
    assert min(gaps) >= 1 and min(gaps) == s["stats"]["clearance"]
    assert all(-64 <= p[1] <= 319 for p in vox)
    x, y, z = s["spawn"]
    assert y == 59 and z > hi[2]
    for offset in (-1, 0, 1):
        for depth in range(hi[2], z + 1):
            assert (x + offset, 60, depth) not in vox or vox[
                x + offset, 60, depth
            ].endswith("_sign")
            assert (x + offset, 61, depth) not in vox
    if layout.get("pads"):
        actual = [r for group in s["terminals"].values() for r in group]

        def bindings(rows, key):
            return Counter(
                (
                    row["kind"],
                    row["name"],
                    tuple(row[key]),
                    tuple(row["socket"]),
                    row["facing"],
                )
                for row in rows
            )

        assert bindings(actual, "pin") == bindings(layout["pads"], "contact")
        assert len({tuple(r["pin"]) for r in actual}) == len(actual)
        run = [r["pin"] for r in s["terminals"]["inputs"] if r["kind"] == "run"]
        assert run == (
            [layout["oscillator"]["run"]] if layout.get("oscillator") else []
        )
        assert all(r["kind"] == "output" for r in s["terminals"]["outputs"])
    for group in ("inputs", "outputs"):
        rows = s["terminals"][group]
        assert {r["name"]: r["pin"] for r in rows if r.get("kind") != "run"} == layout[
            group
        ]
        for r in rows:
            assert vox[tuple(r["sign"])].endswith("_wall_sign")
    # Camera interface is player position plus yaw, pitch. Eye height is 1.62.
    assert s["views"]["spawn"][3:] == [s["yaw"], s["pitch"]]
    for name, shot in s["views"].items():
        x, y, z, yaw, pitch = shot
        eye = math.floor(x), math.floor(y + 1.62), math.floor(z)
        assert eye not in vox, name
        assert any(v < a or v > b for a, v, b in zip(lo, eye, hi, strict=True)), name
        assert -180 <= yaw <= 180 and -90 <= pitch <= 90
    return s


@pytest.mark.parametrize(
    "w,h,d,nin,nout,base",
    [
        (8, 26, 7, 3, 2, 63),
        (17, 46, 17, 9, 5, 65),
        (43, 57, 49, 3, 11, 62),
        (31, 28, 39, 6, 2, 61),
        (200, 110, 200, 104, 207, 66),
        (15, 110, 15, 113, 97, 66),
    ],
)
def test_clearance_and_commands(w, h, d, nin, nout, base):
    check_scene(sample(w, h, d, nin, nout, base))


@pytest.mark.parametrize(
    "top",
    ["full_adder", "alu", "bcd_counter", "comet_board", "hex_font16", "sram_16x8"],
)
def test_published_v2_layout_when_available(top):
    folder = ROOT / "build" / "v2" / top
    if not (folder / (top + ".zip")).is_file():
        pytest.skip("optional published V2 project unavailable")
    layout = json.loads((folder / "layout.json").read_text(encoding="utf8"))
    assert layout["format"] == "weave/2" and layout["pads"]
    check_scene(layout)


def test_label_escape_and_long_bus():
    data = sample()
    data["top"] = "模块_AB_带参数的非常长的名字_#01"
    name = 'data_"a"_' + "t" * 36 + "[31]"
    data["inputs"][name] = data["inputs"].pop("i[0]")
    first = check_scene(data)
    assert first == design(data)
    indices = [r for r in first["terminals"]["inputs"] if r["name"] == name]
    assert len(indices) > 1
    assert len({r["id"] for r in indices}) == 1


def test_physical_palette_exists_in_target_registry():
    from rededa import runtime
    prepared = runtime.ROOT / "build/runtime/runtime.json"
    if not prepared.is_file():
        pytest.skip("run minechip prepare to check the optional Java 26.4 registry")
    jar = Path(json.loads(prepared.read_bytes())["client_jar"])
    if not jar.is_file():
        pytest.skip("local Java 26.4 assets not available")
    with ZipFile(jar) as archive:
        for material in design(sample())["stats"]["materials"]:
            assert f"assets/minecraft/blockstates/{material}.json" in archive.namelist()


def test_reject_invalid_clearance():
    with pytest.raises(ValueError, match="Y=58"):
        design(sample(base=60))
    with pytest.raises(ValueError, match="empty"):
        design({"blocks": []})


def test_saved_sign_text_checked_independently_when_available():
    from rededa.showcase import audit

    d = ROOT / "build/v2/alu"
    world = d / "alu.zip"
    if not world.is_file() or not (d / "place.mcfunction").is_file():
        pytest.skip("original save fixture not available")
    line = next(
        (
            line
            for line in (d / "place.mcfunction").read_text(encoding="utf8").splitlines()
            if "minecraft:warped_wall_sign[" in line and '"RedstoneEDA"' in line
        ),
        None,
    )
    assert line
    pos = list(map(int, line.split()[1:4]))
    scene = {"commands": [line], "box": [pos, pos], "stats": {"blocks": 1, "signs": 1}}
    result = audit(world, scene)
    assert result["status"] == "PASS", result
    scene["commands"][0] = line.replace('"RedstoneEDA"', '"BAD"')
    result = audit(world, scene)
    assert result["status"] == "FAIL"
    assert result["differences"][0]["field"] == "front_text"


def test_four_faces_label_real_contacts_and_leave_interaction_gap():
    layout = sample(w=31, h=31, d=32, nin=0, nout=0, base=68)
    x0, y, z0 = layout["low"]
    x1, _, z1 = layout["high"]
    ports = [
        ("input", "data[0]", (x0, y, z0 + 3), "west"),
        ("input", "data[1]", (x0, y, z0 + 5), "west"),
        ("output", "q", (x1, y + 4, z0 + 4), "east"),
        ("input", "en", (x0 + 8, y, z1), "south"),
        ("clock", "clk", (x0 + 8, y + 24, z0), "north"),
        ("run", "RUN", (x0 + 11, y + 24, z0), "north"),
    ]
    layout["pads"] = []
    layout["clock"] = "clk"
    layout["oscillator"] = {
        "run": list(ports[-1][2]),
        "period_gt": 120,
        "root": [1, 90, 0],
    }
    for kind, name, p, face in ports:
        socket = [a - b for a, b in zip(p, FACES[face], strict=True)]
        layout["pads"].append(
            {
                "kind": kind,
                "name": name,
                "socket": socket,
                "contact": list(p),
                "facing": face,
            }
        )
        if kind != "run":
            layout["outputs" if kind == "output" else "inputs"][name] = list(p)
        layout["blocks"] += [
            [*p, "lever" if kind != "output" else "redstone_lamp"],
            [*socket, "lime_concrete"],
        ]
    scene = check_scene(layout)
    voxels = unpack(scene)
    check_projection(layout, scene, voxels)
    assert not scene["markers"]
    assert any("120 GT" in cmd for cmd in scene["commands"])
    assert any("Hz" in cmd for cmd in scene["commands"])
    for row in scene["terminals"]["inputs"] + scene["terminals"]["outputs"]:
        x, y, z = row["pin"]
        dx, _, dz = FACES[row["facing"]]
        assert row["sign"] == [x + dx * 3, y - 1, z + dz * 3]
        assert row["stand"] == [x + dx * 4, y - 1, z + dz * 4]
        assert (x + dx * 4, y - 2, z + dz * 4) in voxels
        for d in range(1, 6):
            assert (x + dx * d, y, z + dz * d) not in voxels
    assert {"clock", "clock_contact", "run_contact"} <= set(scene["views"])


def test_staggered_pin_heights_leave_lower_sightlines_open():
    l = sample(nin=0, nout=0, base=61, h=40)
    x0 = l["low"][0]
    l["pads"] = []
    l["clock"] = "clk"
    for kind, name, y, z in [
        ("clock", "clk", 64, 8),
        ("run", "RUN", 62, 12),
        ("input", "reset", 72, 2),
        *(("output", f"q[{i}]", 69, 1 + 4 * i) for i in range(4)),
    ]:
        point = [x0, y, z]
        l["pads"].append(
            {
                "name": name,
                "kind": kind,
                "contact": point,
                "socket": [x0 + 1, y, z],
                "facing": "west",
            }
        )
        if kind != "run":
            l["outputs" if kind == "output" else "inputs"][name] = point
        l["blocks"].append([*point, "redstone_lamp" if kind == "output" else "lever"])
    l["oscillator"] = {"run": [x0, 62, 12], "root": [0, 62, 10], "period_gt": 256}
    s = check_scene(l)
    seen = unpack(s)
    assert (x0 - 2, 70, 1) not in seen
    assert all(not p["flight"] for group in s["terminals"].values() for p in group)
