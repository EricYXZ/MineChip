"""The in-place bank overlay must terminate on actual old signed connections."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from rededa.pnr import near_bank, near_bank_lvs
from rededa.pnr.clocktree import SOUTH
from rededa.pnr.die import Geometry
from rededa.verify import lvs
from tools.hybrid4 import (
    address_capture,
    address_install,
    address_install_verify,
    short_bank,
    short_bank_fit,
    short_bank_proof,
)


def test_spliced_clock_has_its_full_real_elapsed_delay_and_positive_polarity():
    board = Geometry(clock="clock")
    first, last = (0, 10, 0), (0, 14, 0)
    board.put((0, 10, -1), "lever[face=wall,facing=north]")
    for p in (first, last):
        board.solid(p, "clock")
    board.diode((0, 14, 1), SOUTH, "support_clock")
    wire = address_install._clock(board, first, last, 27)
    e = lvs.Extractor(dict(clock="clock", inputs=dict(clock=(0, 10, -1)), outputs={}), board.blocks)
    e.trace_devices()
    _, delay, path = address_install_verify._arrive(e, last, set(board.blocks), (0, 10, -1))
    assert wire["extra_rt"] == delay == sum(r[-1] for r in path) == 27
    assert sum(e.kind(tuple(r[:3])) in lvs.TORCH for r in path) == 2
    with pytest.raises(ValueError, match="clock extension"):
        address_install._clock(board, first, (0, 12, 0), 27)


def test_a_real_branch_may_not_be_erased_as_private_output_shipping():
    q, stage, second = ((k, 0, 0) for k in range(3))
    e = SimpleNamespace(driven={q: [stage]})
    with pytest.raises(ValueError, match="branches"):
        address_install.recover_escape(e, {stage: {second, (2, 1, 1)}}, q, 4)


def test_bank_selection_uses_only_verified_electrodes_and_shape():
    pins = {"raddr[0]": [0, 1, 2], "raddr[1]": [1, 1, 2]}
    projection = dict(rows=[0, 1, 2, 3], width=8, pins=[None, None], terminals=list(pins.values()))
    spec = dict(rows=projection["rows"], width=8, groups=1, inputs=pins)
    layout = {"near_banks": {"coordinate": spec, "other": dict(spec, width=16)}}
    assert address_install.select(layout, projection) == "coordinate"
    layout["near_banks"]["conflict"] = deepcopy(spec)
    with pytest.raises(ValueError, match="one bank"):
        address_install.select(layout, projection)


def test_same_signed_macro_contacts_hold_pre_and_post_transparent_read_cut():
    rows = tuple(range(1, 32))
    old = near_bank.make(rows, 32, south_read=True)
    original = dict(
        blocks=[[*q, raw] for q, raw in sorted(old.blocks.items())],
        registers=old.registers, inputs=old.inputs, outputs=old.outputs,
    )
    _, _, reference, native = short_bank_fit.build(old)
    sample = short_bank.make(rows, 32, shared=True, share_data=True)
    pair = near_bank_lvs._probe(sample)
    limits = dict(first_rt=97, last_rt=160, half_rt=238)
    hold = address_capture.build(sample, limits)
    contract = short_bank_proof.boundary(old, near_bank_lvs._probe(old))
    area, = reference.layout["near_banks"]
    layout, cells, design = address_install.build(reference, area, original, hold)
    original_graph = address_install_verify.prior(reference, area, original, design)
    e = lvs.Extractor(layout, cells)
    e.trace_devices()
    leads, remap, control = address_install_verify._leads(e, design)
    assert len(leads) == len(remap) == 32
    shell, timing, extra, gates = address_install_verify._phase(
        e, area, design, (sample, pair), hold, contract, limits,
    )
    signed = near_bank_lvs.extract(e)
    assert signed.stats["cts"]["skew_rt"] == 0
    assert signed.stats["cts"]["insertion_rt"] == native.stats["cts"]["insertion_rt"]
    assert e.arr[control] + timing["clock_rt"] == signed.stats["cts"]["insertion_rt"]
    e.inputs_by_device.update(extra)
    e.locks.update(gates)
    bound = address_install_verify._static(e, (sample, pair), hold, shell, area)
    assert len(bound["names"]) == 992
    private = {address_install.point(p, design["offset"]) for p in hold.blocks}
    private.update(design["service"])
    assert original_graph == address_install_verify.external(e, area, old=private, bind=remap)
    # The unchanged original still has its measured program and RF coordinates.
    assert all(reference.b[address_install.point(q, design["offset"])] == raw
               for q, raw in old.blocks.items())
    bad = deepcopy(design)
    first = next(iter(bad["outputs"].values()))
    first["delay_rt"] += 1
    with pytest.raises(ValueError, match="displaced output phase"):
        address_install_verify._leads(e, bad)


def test_clocked_row_pairs_remain_whole_and_do_not_overwrite_protected_columns():
    from tools.hybrid4 import address_install_spacing as gates

    rows = tuple(range(1, 32))
    blocks = {53, 59, 67, 75, 83}
    pattern = gates.pairs(rows, blocks)
    assert len(pattern) == len(rows)
    assert not blocks.intersection(pattern) and all(q % 2 for q in pattern)
    assert all(j - i == 2 for i, j in zip(pattern[::2], pattern[1::2]))
    master = short_bank.make(rows, 32, shared=True, share_data=True)
    plain = tuple(short_bank._z(i) for i in range(len(rows)))
    native, hold = gates.build(master, pattern, dict(first_rt=97, last_rt=160, half_rt=238))
    assert tuple(short_bank._z(i) for i in range(len(rows))) == plain
    assert native.clock_delay_rt == hold.clock_delay_rt > master.clock_delay_rt
    assert len(hold.registers) == 992
    assert not any(r["q"][2] in blocks for r in hold.registers.values())
    broken = list(pattern)
    broken[1] = broken[0] + 1
    with pytest.raises(ValueError, match="staggered row"):
        gates.build(master, broken, {})


def test_repaired_post_preserves_each_old_arm_and_never_replaces_an_active_site():
    from tools.hybrid4 import address_install_spacing as gates

    root = (2, 3, 4)
    e = SimpleNamespace(wall_uses={root})
    cells = {
        root: "deepslate_brick_wall[north=low,south=low,up=false]",
        (2, 3, 5): "blue_concrete", (1, 3, 4): "blue_stained_glass",
    }
    added, changed = gates.restore_braces(e, cells)
    assert added == {(2, 3, 3), (3, 3, 4)} and changed == {root}
    assert all(lvs.parse(cells[root])[1][name] == "low" for name in lvs.SIDE)
    cells[3, 3, 4] = "repeater[facing=east]"
    with pytest.raises(ValueError, match="wall arm"):
        gates.restore_braces(e, cells)


def test_complete_meter_needs_matching_real_traces_and_both_directions():
    from tools.hybrid4.address_install_meter import compare

    rows = []
    for family in ("base", "returns", "guarded"):
        for reverse in (True, False):
            rows.append(dict(
                variant=family, installed_sha256="layout", launch_sha256="osc",
                measurement=dict(
                    reverse=reverse, edges=24, trace_sha256="machine", period_gt=1084,
                    measured=dict(neighbor_calls=100 - int(family == "guarded"), peak_per_gt=88),
                    extra_edges=dict(address=0),
                ),
            ))
    assert compare(rows)["status"] == "SCREENED"
    with pytest.raises(ValueError, match="missing"):
        compare(rows[:-1])
    rows[-1]["measurement"]["extra_edges"]["address"] = 2
    assert compare(rows)["status"] == "REJECT"
    rows[-1]["measurement"]["trace_sha256"] = "changed"
    with pytest.raises(ValueError, match="workload"):
        compare(rows)
