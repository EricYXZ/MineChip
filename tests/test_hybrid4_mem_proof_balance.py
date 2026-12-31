"""Transition checks for address front alignment and the optional bank delay."""

from copy import deepcopy

import pytest

from tools.hybrid4 import memory, mem_ticks, rf_balance as balance, rf_compact
from tools.hybrid4.mem_extract import Extracted


def test_only_read_rails_change_across_all_address_transitions():
    raw = rf_compact.build(16, 8, 2, join=-7, align=False)
    original = deepcopy(raw)
    with pytest.raises(ValueError, match="skew"):
        balance.audit(original)
    with pytest.raises(ValueError, match="origin"):
        balance.balance(raw, starts=raw.starts, transposed=True)
    assert raw.blocks == original.blocks
    e = Extracted(raw)
    balance.balance(raw, starts=raw.starts, transposed=False)
    ports = {pin for i in range(e.reads) for pin in balance._addresses(e, i)}
    changes = {p for p, s in raw.blocks.items() if s != original.blocks[p]}
    assert len(changes) == 14 and original.blocks.keys() == raw.blocks.keys()
    assert all(
        e.eq[q][0] == "repeater" and len(e.support[q]) == 1 and e.support[q] <= ports
        for q in changes
    )
    assert balance.balance(raw).blocks == rf_compact.build(16, 8, 2, join=-7).blocks
    record = balance.audit(raw)
    assert record["integer"]["terminal_count"] == 64
    assert record["integer"]["transitions_per_port"] == 512
    assert record["integer"]["spurious_edges"] == record["integer"]["missing_edges"] == 0
    assert [p["max_adc_skew_rt"] for p in record["ports"]] == [7, 7]
    assert all(r["we_rt"] <= r["address_rt"] for p in record["ports"] for r in p["rows"])
    with pytest.raises(ValueError, match="spurious"):
        balance._verify_edges(Extracted(original))


def test_bank_equalization_is_optional_and_preserves_joint_release():
    b = rf_compact.build(16, 8, 2, join=-7)
    original = dict(b.blocks)
    a = mem_ticks.joint_clearance(b)
    balanced = balance.equalize_banks(b)
    assert original != balanced.blocks and set(original) == set(balanced.blocks)
    current = dict(balanced.blocks)
    assert balance.equalize_banks(balanced).blocks == current
    result = balance.audit(balanced)
    assert all(record["max_adc_skew_rt"] == 0 for record in result["ports"])
    assert result["integer"]["spurious_edges"] == 0
    z = mem_ticks.joint_clearance(balanced)
    assert a["contacts_sha256"] != z["contacts_sha256"]
    for old, new in zip(a["rows"], z["rows"], strict=True):
        assert old["latest_clock_close"] == new["latest_clock_close"]
        assert old["handoff_margin"] == new["handoff_margin"]
        assert new["setup_margin"] >= old["setup_margin"]


def test_transposed_address_tree_preserves_late_enable_rejection():
    # A centred address input and an edge WE can still be inconsistent.
    # Matching the four address literals alone does not repair this case.
    b = memory.build(16, 8, 2, variant=7)
    original = deepcopy(b.blocks)
    align = balance.balance(b, starts=(24, 18), transposed=True)
    assert align.blocks != original and balance._plan(Extracted(align)) == {}
    with pytest.raises(ValueError, match="WE reaches"):
        balance.audit(align)


@pytest.mark.parametrize("socket", [False, True])
def test_single_sense_decoder_never_gets_a_synthetic_write_strobe(socket):
    from tools.hybrid4 import rom

    if socket:
        board = balance.balance(rom.build(16, 8))
    else:
        board = memory.build(16, 8, 1, variant=10)
    e = balance._extract(board)
    assert not e.read_inhibited
    assert set(balance._addresses(e, 0)) == set(board.inputs[:4] if socket else board.inputs[-7:-3])
    assert all(not e.upstream[q] for q in balance._taps(e, 0).values())
    check = balance.audit(board)
    assert check["integer"]["transitions_per_port"] == 256
    assert check["integer"]["release_addresses"] == 0
    assert check["integer"]["terminal_count"] == 32
    assert check["integer"]["edges"] > 0
    assert check["integer"]["spurious_edges"] == check["integer"]["missing_edges"] == 0
    if not socket:
        assert check["ports"][0]["max_adc_skew_rt"] == 0
    else:
        # Force data dependence into one recovered select cone. The integer
        # checker must not silently seed the affected decoder from an image.
        q = next(iter(balance._taps(e, 0).values()))
        e.upstream[q] = frozenset({(0, 0)})
        with pytest.raises(ValueError, match="driven by storage"):
            balance._verify_edges(e)
