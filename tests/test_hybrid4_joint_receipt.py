"""A correct result on a different physical board must not close a campaign."""

from copy import deepcopy

import pytest

from tools.hybrid4 import joint_receipt as joint


def example(packaged=False):
    before = dict(
        top="unit", signoff="signed", layout="placement", blocks=100,
        size=[12, 13, 14], volume=2184, checked=18, rtl="gold",
        delay_rt=9, period_gt=120, pins=3, heights=[77], physical="graph",
    )
    if packaged:
        before["package"] = dict(
            functional_blocks=94, frame_blocks=6,
            audit=dict(status="PASS", contacts=3, pad_y=77, packaged_blocks=100, frame_blocks=6),
        )
    observed = {b: deepcopy(before[a]) for a, b in joint.SHARED.items()}
    observed.update(status="CLOSED", base=joint.io.BASE, loads=2, socket_bits=21)
    return before, dict(status="CLOSED", clean=True, board=observed)


@pytest.mark.parametrize("name", list(joint.SHARED.values()) + ["loads", "base", "status"])
def test_every_closure_key_matters(name):
    before, trial = example()
    assert joint.bind_board(before, trial) == trial["board"]
    trial["board"][name] = "replaced"
    with pytest.raises(ValueError, match="accepted cold"):
        joint.bind_board(before, trial)


def test_inert_frame_is_separate_from_functional_silicon():
    before, trial = example(True)
    assert joint.bind_board(before, trial, packaged=True) == trial["board"]
    with pytest.raises(ValueError, match="interchanged"):
        joint.bind_board(before, trial)
    before["package"]["functional_blocks"] += 6
    with pytest.raises(ValueError, match="census"):
        joint.bind_board(before, trial, packaged=True)


def test_an_external_clock_has_no_invented_period():
    before, trial = example()
    before["period_gt"] = None
    trial["board"].pop("period_gt")
    joint.bind_board(before, trial)
    trial["board"]["period_gt"] = 100
    with pytest.raises(ValueError):
        joint.bind_board(before, trial)


@pytest.mark.parametrize("stage", ["bare", "wired", "finished"])
def test_frame_cannot_buy_a_balance_pass(stage):
    data = {k: dict(section_balance=.85, protrusion_ratio=0., protruding_blocks=0)
            for k in ("bare", "wired", "finished")}
    assert joint.shape_gate(data)
    data[stage]["section_balance"] = .849999
    assert not joint.shape_gate(data)
    data[stage]["section_balance"] = .90
    data[stage]["protruding_blocks"] = 1
    assert not joint.shape_gate(data)


def test_cannot_replace_reflashed_or_renamed_boards():
    _, release = example(True)
    physical = release["board"]
    record = dict(status="PASS", edges=40, input_sha256="replacement",
                  **{k: physical[k] for k in ("signoff_sha256", "layout_sha256", "socket_bits",
                                              "checked_bits")})
    joint.bind_flash(record, physical, record)
    for k in ("input_sha256", "layout_sha256", "signoff_sha256", "socket_bits", "checked_bits",
              "edges", "status"):
        with pytest.raises(ValueError, match="blind trial"):
            joint.bind_flash(record, physical, {**record, k: "not this run"})
    identity = dict(status="PASS", original_signoff="signed", mapping_size=247,
                    candidate={"blocks": 100}, geometric={"blocks": 100}, differences=[],
                    packaged=dict(original="signed", pads=3, y=77))
    joint.bind_identity(identity, physical, physical, count=247)
    with pytest.raises(ValueError):
        joint.bind_identity(identity, physical, physical, count=248)
    identity["packaged"]["original"] = "another package"
    with pytest.raises(ValueError):
        joint.bind_identity(identity, physical, physical, count=247)


def test_full_contract_binds_both_trials_to_the_published_assembly():
    from minechip.paths import ROOT

    board = dict(status="CLOSED", base=joint.io.BASE, top="unit", loads=2,
                 state_bits=1779, output_bits=24, checked_bits=1803,
                 socket_bits=1809, free_instruction_bits=32, skew_gt=0,
                 rtl_sha256="cpu", image_sha256="boot")
    selection = dict(design=dict(family="rv32", top="unit"), hash_seed=1729)
    rename = dict(mapping_size=247, seed=7)
    hash_test = dict(mapping_size=0, seed=None, hash_seed=3)
    flash = dict(status="PASS", edges=40, input_sha256=joint.digest(ROOT / "examples/picorv32/ram.S"))
    args = [board, board, board, selection, rename, hash_test, [flash, flash]]
    joint.full_contract(*args)
    for i, field, value in ((0, "state_bits", 1778), (1, "socket_bits", 1808),
                            (2, "free_instruction_bits", 31), (4, "mapping_size", 246),
                            (5, "hash_seed", 1729)):
        mutant = [*args]
        mutant[i] = {**args[i], field: value}
        with pytest.raises(ValueError):
            joint.full_contract(*mutant)
    with pytest.raises(ValueError, match="blind program"):
        joint.full_contract(*args[:-1], [flash, dict(flash, input_sha256="other")])
