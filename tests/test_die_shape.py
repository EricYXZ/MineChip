"""Physical shape scoring, two-lane clock delivery and measured orthographic views."""

from copy import deepcopy
from types import SimpleNamespace

import numpy as np
import pytest

from examples.picorv32 import build, shape_report
from rededa.pnr import checkpoint, die_shape, fast_trunk
from tools.pico_render import die_pair


def _board():
    positions = [(x, 0, z) for x in range(16) for z in range(16)]
    return dict(
        blocks=[[*p, "blue_concrete", "ROM.row", "x"] for p in positions],
        program_rom={"tag_prefix": "ROM."},
        low=[0, 0, 0],
        high=[15, 15, 15],
        registers={
            f"gain[{i}]": {"master": [x, 9, z]} for i, (x, z) in enumerate(((0, 0), (8, 0), (0, 6)))
        },
        clusters=dict(groups=[dict(name="alu", words=["gain"])]),
        pads=[dict(kind="output", facing="south", contact=[x, 0, 15]) for x in (3, 5)],
    )


def test_archive_route_is_bound_to_the_dual_grid_signoff():
    seed = checkpoint.settings(build.stacked_route())
    assert seed["stacked"] and seed["fold_ingress"] and seed["fast_trunk"]
    assert seed["grid"] == [153, 149, 27]
    assert max(row[0] for row in seed["ingress"]["keys"]) == 9
    assert len(seed["sites"]) == 525 and len(seed["toggles"]) == 6


def test_an_internal_void_is_not_the_empty_space_above_a_roof():
    data = _board()
    data["size"] = [16, 32, 16]
    data["blocks"].append([0, 16, 0, "observer", "FF.q", "return"])
    metrics = shape_report.projections(data)
    assert metrics["occupied_bins"] == 5
    assert metrics["empty_interior_bins"] == metrics["longest_internal_gap_bins"] == 1
    assert metrics["coverage"]["XZ"] == 1
    assert metrics["coverage"]["XY"] == metrics["coverage"]["ZY"] == pytest.approx(17 / 512)


def test_exact_projection_includes_all_roles_and_ignores_air():
    b = _board()
    actual = die_shape.from_layout(b)
    assert (
        actual["module_rectangularity"] == actual["section_balance"] == actual["outline_fill"] == 1
    )
    assert actual["register_rectangularity"] == 0.75
    assert actual["register_groups"][0]["name"] == "alu@9"
    assert actual["boundary_planes"] == {"output.south": [15]}
    assert actual["occupied_ratio"] == 1 / 16
    assert actual["protruding_blocks"] == 0
    b["high"] = [39, 47, 15]
    b["blocks"].extend([x, 32, 1, "red_concrete", "CLK.BANK", "clock"] for x in range(16, 40))
    # One 8x8 grid cell of edge clearance, then two isolated runs.
    b["blocks"].append([39, 33, 1, "observer", "FF.q", "return"])
    b["pads"][0]["contact"][2] = 12
    a = die_shape.from_layout(b)
    assert a["protruding_blocks"] == 17 and a["protruding_area"] == 16
    assert a["protruding_cells"] == 2 and a["max_return_column"] == 1
    assert a["section_balance"] < 1 and a["layers"][1]["occupied"] == 0
    assert a["boundary_planes"] == {"output.south": [12, 15]}
    assert die_shape.penalty(a) > die_shape.penalty(actual)
    assert a["module_rectangularity"] == 1


def test_a_detached_rectangular_island_is_counted_as_an_outlier():
    b = _board()
    b["blocks"] += [
        [x + 160, y, z, block, name, role] for x, y, z, block, name, role in b["blocks"]
    ]
    b["high"][0] += 160
    s = die_shape.from_layout(b)
    assert s["protruding_blocks"] == 256 and s["protrusion_ratio"] == 0.5


def test_shape_and_rank_agree_after_layout_roundtrip():
    b = _board()
    p = SimpleNamespace(**{k: v for k, v in b.items() if k not in ("blocks", "clusters")})
    p.blocks = {tuple(q[:3]): q[3] for q in b["blocks"]}
    p.tags = {tuple(q[:3]): q[4] for q in b["blocks"]}
    p.classes = {tuple(q[:3]): q[5] for q in b["blocks"]}
    p.plan = SimpleNamespace(c=SimpleNamespace(cluster_report=b["clusters"]))
    s = die_shape.from_chip(p)
    assert s == die_shape.from_layout(b)
    r = dict(die_shape=s, score=12.5, volume=s["volume"], peak_per_gt=120, blocks=s["blocks"])
    t = deepcopy(r)
    t["die_shape"]["protrusion_ratio"] = 0.12
    assert die_shape.rank(r, "wallclock") < die_shape.rank(t, "wallclock")
    t["score"] -= 0.1
    assert die_shape.rank(t, "wallclock") < die_shape.rank(r, "wallclock")
    with pytest.raises(ValueError, match="out-of-envelope"):
        die_shape.from_layout(dict(b, high=[14, 15, 15]))
    with pytest.raises(ValueError, match="empty"):
        die_shape.from_layout(dict(b, blocks=[]))


@pytest.mark.parametrize("rail", [True, False])
def test_clock_corridor_moves_far_taps_inward_without_extra_distance(rail):
    start = (159, 76, -6)
    end = (260, 76, 13)
    p = SimpleNamespace(fold_ingress=True, grid=(153, 149))
    direct = [start, (260, 76, -6), end]
    assert fast_trunk.bank_corridor(None, start, end, 170, rail=rail) == direct
    assert fast_trunk.bank_corridor(p, start, end, 1, rail=rail) == direct
    path = fast_trunk.bank_corridor(p, start, end, 170, rail=rail)
    assert path == [start, (207, 76, -6), (207, 76, 2), (260, 76, 2), end]
    assert sum(sum(abs(x - y) for x, y in zip(a, b)) for a, b in zip(path, path[1:])) == 120
    assert len(fast_trunk.bank_corridor(p, start, (260, 76, 9), 170, rail=rail)) == 3


@pytest.mark.parametrize("height", [75, 76])
def test_busy_inset_bank_corridor_does_not_leak_partial_emission(height):
    from rededa.pnr.voxel import Chip

    point = (224, height, 2)

    def tapped(fold):
        chip = object.__new__(Chip)
        chip.pack = SimpleNamespace(grid=(153, 149), fold_ingress=fold)
        chip.clock_stem = (159, 52, -6), (159, 88, -6)
        chip.tag, chip.role = "FF.test", "register"
        chip.palette = dict(
            gate="orange_concrete", clock="red_concrete", support_clock="red_stained_glass"
        )
        chip.blocks = {point: "blue_concrete"}
        chip.tags, chip.classes, chip.events = {point: chip.tag}, {point: chip.role}, []
        delay = fast_trunk.connect_port(chip, (260, 76, 13), delay_rt=170)
        assert delay == 170 and chip.tag == "FF.test" and chip.role == "register"
        return chip.blocks, chip.events, chip.tags, chip.classes

    assert tapped(True) == tapped(False)


def test_die_cameras_are_orthogonal_and_match_material_depth():
    for view, axes in die_pair.VIEWS.items():
        mat = np.asarray(axes)
        assert np.array_equal(mat @ mat.T, np.eye(3) * 25**2)
        assert np.linalg.det(mat) < 0  # second basis vector is screen down
        for part in [
            "powered_rail[shape=east_west]",
            "lever[face=wall,facing=north]",
            "light_blue_concrete",
        ]:
            assert all(len(value[0]) for value in die_pair._surfaces(part, view).values())
    # Stand on the positive Z side. A red voxel occludes a blue voxel at the
    # exact same screen position, independent of the order of the block list.
    box = dict(low=[0, 0, 0], high=[2, 2, 2])
    sizes = die_pair.frame([[3, 3, 3]], "elevation")
    b = {(1, 1, 0): "blue_concrete", (1, 1, 2): "red_concrete"}
    picture = die_pair.project(b, box, "elevation", sizes)
    assert np.array_equal(
        picture, die_pair.project(dict(reversed(b.items())), box, "elevation", sizes)
    )
    assert np.array_equal(
        picture, die_pair.project({(1, 1, 2): "red_concrete"}, box, "elevation", sizes)
    )
    assert np.any(picture != die_pair.BACKGROUND)
    assert die_pair.png(picture).startswith(b"\x89PNG\r\n\x1a\n")
    with pytest.raises(ValueError, match="cropped"):
        die_pair.project(b, box, "oblique", (2, 2))
