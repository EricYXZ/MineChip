"""Check world phase arithmetic independently of the production selector."""

from copy import deepcopy
from itertools import product

import pytest

from rededa.pnr import hex_program, io_package_phase as phase, program_bus


def test_shift_enumeration_matches_full_negative_coordinate_raster():
    xy = {(-18, -17), (-16, -1), (-2, -1), (-1, -4), (1, 11), (15, -2), (16, 0)}
    physical = {(x // 16, z // 16) for x, z in xy}
    result = {(dx, dz): c for dx, dz, c in phase._offsets(xy, physical, len(physical))}
    oracle = {}
    for dx, dz in product(range(-15, 16), repeat=2):
        target = {((x + dx) // 16, (z + dz) // 16) for x, z in xy}
        if target <= physical:
            oracle[dx, dz] = target
    assert result == oracle and (0, 0) in result
    assert all(c <= physical for c in result.values())


def _physical():
    pins = dict(x=-1, y=64, address_z=[-24, -18], data_z=[-14, -12, -10, -8, -6])
    rom = hex_program.make([1, 3, 7, 31], **pins, balanced=True)
    info = dict(pins, hex=rom["hex"], inputs=rom["inputs"], outputs=rom["outputs"],
                address_probes=[[0, 64, -24]], data_probes=[[-40, 70, -14]],
                rails=[[-44, 84, -14]], direct=True)
    info["mask"] = program_bus.mask_map(info)
    return dict(
        blocks=rom["blocks"], program_rom=info, low=rom["low"], high=rom["high"],
        inputs={"i": [-1, 64, -24]}, outputs={"o": [-2, 94, -14]}, spawn=[-16, 60, 0],
        oscillator=dict(root=[-3, 61, 0], run=[-4, 61, 0], clock=[-5, 61, 0],
                        feedback=[-3, 61, 1], control=[-6, 61, 0], period_gt=224),
        registers={"v": dict(q=[-7, 70, -4], feedback=[-8, 90, 2])},
        events=[dict(source=[-7, 70, -4], receiver=[-7, 68, -4], destination=[-9, 68, -4])],
        stages=[dict(nets=[1, 2, 3])], cells=[dict(pos=[1, 64, 3], pins=[1, 2, 3])],
        pads=[dict(name="i", contact=[-1, 64, -24], socket=[-2, 64, -24])],
        bank_clock={"bank_pulses": [dict(position=[-7, 71, 0], width_rt=4)]},
        vias=[dict(start=[1, 64, -2], end=[1, 66, -2])],
    )


@pytest.mark.parametrize("dx,dz", [(4, 1), (-8, 0), (0, -15)])
def test_world_shift_round_trips_all_real_flash_contacts_and_control_pins(dx, dz):
    bare = _physical()
    frozen = deepcopy(bare)
    moved = phase.translate(bare, dx, dz)
    assert bare == frozen and phase.translate(moved, -dx, -dz) == frozen
    assert moved["stages"] == bare["stages"] and moved["cells"][0]["pins"] == [1, 2, 3]
    assert moved["cells"][0]["pos"] == [1 + dx, 64, 3 + dz]
    assert moved["bank_clock"]["bank_pulses"][0]["position"] == [-7 + dx, 71, dz]
    assert moved["program_rom"]["mask"] == program_bus.mask_map(moved["program_rom"])
    assert list(hex_program.contacts(moved["program_rom"])) == [
        (row, bit, (x + dx, y, z + dz))
        for row, bit, (x, y, z) in hex_program.contacts(bare["program_rom"])
    ]
    for row, old in zip(moved["blocks"], bare["blocks"], strict=True):
        assert row == [old[0] + dx, old[1], old[2] + dz, *old[3:]]


def test_unsigned_or_unsupported_transform_is_not_silently_applied():
    bare = _physical()
    for dx, dz in ((True, 0), (0, 0.5)):
        with pytest.raises(ValueError, match="translation"):
            phase.translate(bare, dx, dz)
    assert not phase.eligible(dict(bare, distributed_io=True))
    with pytest.raises(ValueError, match="translation"):
        phase.translate(dict(bare, io_package={}), 2, 2)
