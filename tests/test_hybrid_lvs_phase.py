"""Measure physical chunk crossings independently of the package search."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa.verify import hybrid_package, hybrid_phase, lvs


def _test_pair():
    unshifted = {
        "blocks": [[15, 20, 0, "repeater[facing=west]"], [16, 20, 0, "cyan_concrete"],
                   [15, 21, 3, "glass"]],
        "io_package": dict(frame=[[15, 21, 3]], bare_sha256="fixed"),
    }
    phase = dict(
        format="minechip/io-phase-1", offset=[2, 0, 0], before=2, after=1,
        clock_crossings=[1, 0], device_crossings=[1, 0],
        functional_sha256=hybrid_package._hash(unshifted["blocks"][:2]),
    )
    shifted = {
        "blocks": [[17, 20, 0, "repeater[facing=west]"], [18, 20, 0, "cyan_concrete"],
                   [19, 21, 3, "glass"]],
        "io_package": dict(frame=[[19, 21, 3]], bare_sha256="fixed", phase=phase),
    }
    blocks = lvs.layout_blocks(shifted)
    pin = (17, 20, 0)
    e = SimpleNamespace(
        layout=shifted, b=blocks, dirs={pin: lvs.SIDE["west"]}, clocks={pin: 1},
        kind=lambda p: lvs.parse(blocks[p])[0],
    )
    return unshifted, e


def test_two_sided_census_binds_electrical_geometry_but_allows_a_new_passive_frame():
    previous, shell = _test_pair()
    result = hybrid_phase.audit(shell, {(19, 21, 3)}, {(0, 0), (1, 0)}, True)
    assert result["clock_crossings"] == [1, 0] and result["after"] == 1
    assert hybrid_phase.witness(previous, shell.layout)["functional_blocks"] == 2
    previous["blocks"][0][3] = "repeater[facing=east]"
    with pytest.raises(ValueError, match="retained unshifted"):
        hybrid_phase.witness(previous, shell.layout)


@pytest.mark.parametrize("field,damage", [
    ("format", "changed"), ("offset", [0, 1, 0]), ("offset", [17, 0, 0]),
    ("offset", [0, 0, 0]), ("before", 3), ("after", 0),
    ("clock_crossings", [0, 0]), ("device_crossings", [0, 0]), ("functional_sha256", "stale"),
])
def test_neither_a_single_missing_crossing_nor_a_changed_material_is_accepted(field, damage):
    _, shell = _test_pair()
    shell.layout["io_package"]["phase"][field] = damage
    with pytest.raises(lvs.RuleError):
        hybrid_phase.audit(shell, {(19, 21, 3)}, {(0, 0), (1, 0)}, True)


def test_rigid_phase_binds_internal_contacts_and_the_untouched_oscillator():
    from rededa.pnr.io_package_phase import translate

    old, e = _test_pair()
    bare = dict(
        inputs={"c": [15, 20, 3]}, outputs={"x": [16, 20, 1]}, clock="c",
        pads=[], registers={}, low=[15, 20, 0], high=[16, 21, 3],
        cells=[dict(pos=[15, 20, 0])], blocks=old["blocks"],
        oscillator=dict(root=[15, 20, 0], clock=[15, 20, 3], run=[16, 21, 3],
                        control=[15, 20, 2], feedback=[16, 20, 2], period_gt=80),
    )
    board = translate(bare, 2, 0)
    board["io_package"] = e.layout["io_package"]
    assert hybrid_phase.move(bare, board)["cells"][0]["pos"] == [17, 20, 0]
    for point in ("root", "control", "feedback"):
        wrong = deepcopy(board)
        wrong["oscillator"][point][0] += 1
        with pytest.raises(lvs.RuleError, match="ring contact"):
            hybrid_phase.move(bare, wrong)
    wrong = deepcopy(board)
    wrong["cells"][0]["pos"][0] -= 2
    with pytest.raises(lvs.RuleError, match="nonrigid"):
        hybrid_phase.move(bare, wrong)
