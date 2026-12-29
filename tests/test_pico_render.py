"""Physical selection and lossless Blender instance packing, without starting Blender."""

import hashlib

import numpy as np
import pytest

from tools.pico_render import geometry, scope


def test_render_scope_clips_taps_and_excludes_io_and_external_clock():
    selected = scope.Selection.__new__(scope.Selection)
    selected.regs = {b"FF.cpu.cpuregs[1][1]": "cpu.cpuregs[1][1]", b"FF.ram[0][2]": "ram[0][2]"}
    selected.selected = {"cpu.cpuregs[1][1]"}
    selected.ram = {"ram[0][2]"}
    selected.seen = set()
    selected.offset = (7, 0)
    selected.cpu_clock = {(4, 100, 3)}
    selected.ram_clock = {(4, 120, 3)}
    cpu = ("CPU", "Signal", "Layer 02")
    ram = ("RAM", "Signal", "Layer 02")
    selected.tracks = {b"L2.88": [(cpu, 0, 8, 15, True), (ram, 0, 11, 19, False)]}
    assert selected.choose((11, 100, 3), "repeater", b"CLK.H", b"clock")[0] == "CPU"
    assert selected.choose((11, 120, 3), "repeater", b"CLK.H", b"clock")[0] == "RAM"
    assert selected.choose((11, 120, -6), "repeater", b"CLK.H", b"clock") is None
    for k in ("lever", "redstone_lamp", "oak_sign", "birch_wall_sign"):
        assert selected.choose((12, 100, 3), k, b"L2.88", b"x") is None
    assert selected.choose((12, 100, 3), "repeater", b"L2.88", b"x") == cpu
    assert selected.choose((18, 100, 3), "repeater", b"L2.88", b"x") == ram
    assert selected.choose((20, 100, 3), "repeater", b"L2.88", b"x") is None
    assert selected.choose((9, 90, 2), "observer", b"FF.led[0]", b"return") is None
    with pytest.raises(ValueError, match="missing physical register"):
        selected.verify()
    assert selected.choose((9, 90, 2), "observer", b"FF.cpu.cpuregs[1][1]", b"return") == (
        "CPU",
        "Returns",
        "Register file",
    )
    assert selected.choose((10, 90, 2), "repeater", b"FF.ram[0][2]", b"register") == (
        "RAM",
        "Storage",
        "State",
    )
    selected.verify()


def test_packing_round_trip_preserves_groups_coordinates_and_power():
    cells = [(x + dx, 79, -1, dx, 0) for x in range(-16, 112, 8) for dx in (0, 1)]
    cells.extend([(17, 80, -1, 1, 1), (17, 81, -1, 0, 1), (18, 90, -1, 1, 2)])
    xyz = np.array(cells, dtype=np.int32)
    info = dict(
        **geometry.measure(xyz),
        palette=["redstone_torch[lit=false]", "redstone_torch[lit=true]"],
        sections=[
            ("CPU", "Signal", "Layer 02"),
            ("RAM", "Returns", "State"),
            ("ROM", "Signal", "Layer 01"),
        ],
    )
    assert info["occupied_chunks"] == 8
    packed, masters = geometry.pack(xyz, info)
    assert len(packed) < len(xyz)
    check = geometry.verify(xyz, info, packed, masters)
    assert check == geometry.verify(xyz[::-1], info, packed, masters)
    xyz[-1, 3] ^= 1
    with pytest.raises(ValueError, match="reproduce"):
        geometry.verify(xyz, info, packed, masters)


def test_unsanctioned_or_tampered_world_cannot_be_rendered(tmp_path):
    with pytest.raises(ValueError, match="closed Java world"):
        geometry.load_world(tmp_path, dict(top="pico_board", status="LAYOUT_PROVED"))
    seal = dict(
        top="pico_board",
        status="CLOSED",
        game="PASS",
        archive_sha256=hashlib.sha256(b"").hexdigest(),
    )
    (tmp_path / "pico_board.zip").write_bytes(b"modified")
    with pytest.raises(ValueError, match="archive changed"):
        geometry.load_world(tmp_path, seal)
