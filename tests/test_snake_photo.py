"""A board-sized lens test and receipt checks without a Minecraft or Java process."""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from pathlib import Path
from zipfile import ZipFile

import pytest

from rededa import camera_plan, panel_stage, photo


@pytest.fixture
def board():
    pads = []

    def add(name, kind, x, y):
        pads.append(dict(name=name, kind=kind, contact=(x, y, -34), socket=(x, y, -33)))

    for i, name in enumerate(("reset", "pause", "up", "right", "down", "left", "wrap", "seed")):
        add(name, "input", 168 - 2 * i, 66)
    add("clk", "clock", 161, 70)
    add("RUN", "run", 166, 70)
    for i in range(256):
        row, col = divmod(i, 16)
        add(f"led[{i}]", "output", 167 - 2 * col, 109 - 2 * row)
    scene = panel_stage.design(
        dict(
            top="vex_snake",
            lamp_panel="16x16",
            oscillator={"period_gt": 2392},
            blocks=[(0, 60, -34), (318, 225, 320)],
            pads=pads,
        )
    )
    # On edge 35 the head reaches the old food. The actual display changes on 36.
    lit = {
        1: (),
        7: (116, 117, 118, 120),
        21: (117, 118, 119, 120),
        36: (117, 118, 119, 120, 157),
        49: (118, 119, 120, 121, 157),
    }
    expected = []
    for edge in range(1, 97):
        if edge in lit:
            word = "".join("1" if i in lit[edge] else "0" for i in range(256))
        expected.append({"out": word})
    return scene, dict(inputs="0" * 9, period_gt=2392, sampleDelay=2384, expected=expected)


def test_first_growth_requires_only_run_and_stops_before_next_movement(board):
    scene, spec = board
    original = json.dumps(board)
    cfg = camera_plan.snake_plan(scene, spec)
    assert json.dumps(board) == original
    assert cfg["clocked"] and cfg["width"] == cfg["height"] == 1080
    assert cfg["heapMB"] <= 1536 and cfg["renderDistance"] <= 4
    assert [shot["edge"] for shot in cfg["views"]] == [0, 7, 7, 21, 36, 36]
    assert [shot["name"] for shot in cfg["views"]] == [
        "panel",
        "edge-00007",
        "console-00007",
        "edge-00021",
        "edge-00036",
        "console-00036",
    ]
    assert all(set(view) <= {"name", "pose", "edge", "fov", "settleTicks"} for view in cfg["views"])
    assert not {"inputs", "expected", "lamps", "rom", "q"} & cfg.keys()
    assert len(camera_plan.clocked_plan(scene, spec)["views"]) == 6


def test_every_lamp_and_console_switch_fits_square_frame(board):
    scene, spec = board
    for view in camera_plan.snake_plan(scene, spec)["views"]:
        x, y, z, yaw, pitch = view["pose"]
        assert yaw == 0
        angle = math.radians(-pitch)
        lens = math.tan(math.radians(view["fov"] / 2))
        objects = list(scene["terminals"]["outputs"])
        if not view["name"].startswith("edge-"):
            objects.extend(scene["terminals"]["inputs"])
        for obj in objects:
            bx, by, bz = obj["pin"]
            for sx, sy in itertools.product((0, 1), repeat=2):
                dx, dy, dz = bx + sx - x, by + sy - y - 1.62, bz - z
                depth = dz * math.cos(angle) + dy * math.sin(angle)
                vertical = dy * math.cos(angle) - dz * math.sin(angle)
                assert max(abs(dx), abs(vertical)) < depth * lens * 0.96


@pytest.mark.parametrize("fault", ["shape", "order", "orientation", "drive", "growth", "reset"])
def test_incompatible_geometry_and_traces_are_rejected(board, fault):
    scene, spec = board
    lamps = scene["terminals"]["outputs"]
    if fault == "shape":
        del lamps[128:]
    elif fault == "order":
        lamps[5], lamps[6] = lamps[6], lamps[5]
    elif fault == "orientation":
        lamps[0]["facing"] = "east"
    elif fault == "drive":
        spec["inputs"] = "000000001"
    elif fault == "growth":
        del spec["expected"][35:]
    else:
        spec["reset"] = [10, 12, 100]
    with pytest.raises(ValueError):
        camera_plan.snake_plan(scene, spec)


@pytest.mark.parametrize("period,delay", [(2392, 2384), (1796, 1788), (1752, 1680)])
def test_receipts_bind_rendered_views_to_one_continuous_physical_clock(board, period, delay):
    scene, spec = board
    spec.update(period_gt=period, sampleDelay=delay)
    cfg = camera_plan.snake_plan(scene, spec)
    saved = []
    for view in cfg["views"]:
        edge = view["edge"]
        receipt = dict(file=f"screenshots\\{view['name']}.png", width=1080, height=1080, edge=edge)
        if edge:
            receipt.update(
                sample_gt=3000 + (edge - 1) * spec["period_gt"] + spec["sampleDelay"],
                lamps=spec["expected"][edge - 1]["out"],
            )
        saved.append(receipt)

    photo._check_clocked(cfg, dict(saved=saved), spec, snake=True)
    for key, bad in (
        ("sample_gt", saved[-1]["sample_gt"] + 1),
        ("file", saved[1]["file"]),
        ("lamps", saved[1]["lamps"]),
        ("edge", 35),
        ("width", 960),
    ):
        forged = [*saved[:-1], {**saved[-1], key: bad}]
        with pytest.raises(ValueError):
            photo._check_clocked(cfg, dict(saved=forged), spec, snake=True)


def test_prepare_only_an_isolated_run_copy_without_driving_inputs(board, tmp_path, monkeypatch):
    """Stop at the launch boundary. No game process or substitute screenshot."""
    from minechip import verify

    project = tmp_path / "board"
    project.mkdir()
    scene, spec = board
    for name, document in (
        ("closure", {"top": "vex_snake", "status": "CLOSED"}),
        ("osc", spec),
        ("showcase", scene),
    ):
        (project / (name + ".json")).write_text(json.dumps(document))
    archive = project / "vex_snake.zip"
    with ZipFile(archive, "w") as target:
        target.writestr("copy/level.dat", b"fixture")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    monkeypatch.setattr(verify, "verify", lambda path: {"archive": {"sha256": digest}})
    monkeypatch.setattr(photo.runtime, "lab_command", lambda: ["lab"])
    copies = []

    def launch(args, *, cwd, check):
        assert args[0] == "lab" and "-WaitForExit" in args and check
        assert "-Play" not in args and "-BuildOnly" not in args
        assert Path(args[args.index("-Build") + 1]) == project.resolve()
        copy = Path(args[args.index("-Reload") + 1])
        copies.append(copy)
        assert not copy.is_relative_to(project) and (copy / "level.dat").read_bytes() == b"fixture"
        cfg = json.loads(Path(args[args.index("-Shots") + 1]).read_bytes())
        assert cfg == camera_plan.snake_plan(scene, spec)
        raise RuntimeError("stopped before launch")

    monkeypatch.setattr(photo.subprocess, "run", launch)
    with pytest.raises(RuntimeError, match="stopped before launch"):
        photo.main([str(project), "--snake"])
    assert len(copies) == 1 and not copies[0].exists()
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    assert not (project / "photos").exists()


def test_snake_mode_refuses_unsigned_or_manually_driven_projects(tmp_path):
    project = tmp_path / "board"
    project.mkdir()
    for top, status, args in (
        ("vex_snake", "LAYOUT_PROVED", []),
        ("vex_flash8", "CLOSED", []),
        ("vex_snake", "CLOSED", ["--sample", "21"]),
        ("vex_snake", "CLOSED", ["--full"]),
        ("vex_snake", "CLOSED", ["--aerial"]),
    ):
        (project / "closure.json").write_text(json.dumps(dict(top=top, status=status)))
        with pytest.raises(ValueError, match="released"):
            photo.main([str(project), "--snake", *args])


def test_parked_photography_has_no_clock_or_input_description(board):
    from examples.snake import parked

    scene, spec = board
    cfg = parked.views(scene, spec)
    assert cfg["clocked"] is False and cfg["width"] == cfg["height"] == 1080
    assert "inputs" not in cfg
    assert [v["name"] for v in cfg["views"]] == ["square", "console"]
    assert cfg["views"][0]["pose"] == scene["views"]["outputs"]
    for v in cfg["views"]:
        assert set(v) <= {"name", "pose", "settleTicks", "fov"}


def test_parked_snapshot_uses_real_terminals_and_rejects_missing_or_wrong_blocks(monkeypatch):
    from examples.snake import parked

    coords = [[1, 4, 1], [3, 4, 1]]
    blocks = {
        (1, 4, 1): "redstone_lamp[lit=true]",
        (3, 4, 1): "redstone_lamp[lit=false]",
    }

    def capture(world, low, high, margin):
        assert world == "read-only" and margin == 0
        assert low == (1, 4, 1) and high == (3, 4, 1)
        return blocks

    monkeypatch.setattr(parked.anvil, "read_blocks", capture)
    assert parked.bits("read-only", coords, "redstone_lamp", "lit") == "10"
    assert parked.bits("read-only", coords[::-1], "redstone_lamp", "lit") == "01"
    for bad in ("air", "waxed_copper_bulb[lit=false]", "redstone_lamp", "redstone_lamp[lit=2]"):
        blocks[(3, 4, 1)] = bad
        with pytest.raises(ValueError, match="terminal"):
            parked.bits("read-only", coords, "redstone_lamp", "lit")
