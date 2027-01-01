"""Physical retiming checks use no RTL identifiers, examples or saved lab worlds."""

from __future__ import annotations

from copy import copy
from dataclasses import replace
from types import SimpleNamespace

import pytest

from rededa.pnr import near_bank
from tools.hybrid4 import async_decode as decode, async_decode_wave as wave
from tools.hybrid4.async_decode_lab import Branches


def _master():
    return near_bank.make(range(8), 8, 1, south_read=True, south_data=True)


def test_all_ordered_transitions_once_including_noops():
    for n in (2, 4, 8, 32):
        chain = wave.tour(n)
        assert set(zip(chain, chain[1:])) == {(a, b) for a in range(n) for b in range(n)}
        assert len(chain) == n * n + 1 and chain[0] == chain[-1] == 0


def test_delays_only_and_fully_open_actual_q(tmp_path):
    raw = _master()
    saved = dict(raw.blocks)
    before, after, report = decode.balance(raw)
    assert raw.blocks == saved
    assert len(after.q) == 64 and not after.timing.skew
    assert [before.timing.correction[p] for p in before.address] == [4, 2, 0]
    assert before.timing.critical == after.timing.critical
    assert report["original"]["skewed_devices"] > 0
    assert report["candidate"]["skewed_devices"] == 0
    assert report["original"]["graph_sha256"] == report["candidate"]["graph_sha256"]
    assert report["original"]["physical_sha256"] != report["candidate"]["physical_sha256"]
    assert all(
        before.e.kind(p) == "repeater"
        and before.e.delay[p] < after.e.delay[p] <= 4
        and p not in after.outputs
        for p in decode.edits(before)
    )
    record = decode.certify(tmp_path / "proof", after)
    assert record["proof"]["free_state_bits"] == 64
    assert record["proof"]["checked_bits"] == 136
    assert record["simultaneous_read"]["includes_skewed_launch"] is False
    assert decode.certify(tmp_path / "proof", after, replay=True) == record
    with pytest.raises(ValueError, match="staggered"):
        decode.gate_lemma(before)


def test_neither_spelling_nor_first_row_bit_pattern_selects_the_patches():
    a = _master()
    b = copy(a)
    labels = {name: f"z{61 + 13 * i}" for i, name in enumerate(a.inputs)}
    b.inputs = {labels[k]: p for k, p in a.inputs.items()}
    b.clock = labels[a.clock]
    b.outputs = {f"k{j * 97 + 3}": p for j, p in enumerate(a.outputs.values())}
    b.registers = {f"r{j * 31 + 11}": r for j, r in enumerate(a.registers.values())}
    first, second = decode.inspect(a), decode.inspect(b)
    assert first.inputs == second.inputs and first.outputs == second.outputs
    assert decode.edits(first) == decode.edits(second)
    changed = near_bank.make(tuple(reversed(range(8))), 8, 1, south_read=True, south_data=True)
    _, candidate, _ = decode.balance(changed)
    assert not candidate.timing.skew


def test_incomplete_retiming_and_remote_output_changes_are_rejected():
    before, after, _ = decode.balance(_master())
    changes = decode.edits(before)
    del changes[next(iter(changes))]
    partial = decode.inspect(decode.apply(before.master, changes))
    with pytest.raises(ValueError):
        decode.validate(before, partial)
    t = copy(after.master)
    t.blocks = dict(t.blocks)
    t.blocks[next(iter(t.outputs.values()))] = "air"
    with pytest.raises(ValueError):
        decode.validate(before, replace(after, master=t))
    with pytest.raises(ValueError):
        decode.apply(before.master, {before.q[0]: (1, 5)})
    with pytest.raises(ValueError, match="inconsistent polarity|conflicting pin"):
        decode.inspect(near_bank.make(range(8), 8, 1, south_read=False, south_data=True))


@pytest.mark.parametrize("reverse", [False, True])
def test_physical_address_and_unrestricted_skew_negative(tmp_path, reverse):
    old, matched, _ = decode.balance(_master())
    original = wave.expose(old, wave.sweep(old), tmp_path / "old.bin.gz", reverse=reverse, span=350)
    assert original["status"] == "REJECT" and original["extra_outlet_edges"] > 0
    path = tmp_path / "paired.bin.gz"
    balanced = wave.expose(matched, wave.sweep(matched), path, reverse=reverse, span=350)
    assert balanced["phases"] == 64 and not balanced["hazards"]
    assert balanced["expected_outlet_edges"] == balanced["actual_outlet_edges"]
    assert balanced["windows"] == 0 and balanced["truth_checked_sites"] == len(matched.graph)
    assert (
        wave.expose(matched, wave.sweep(matched), path, reverse=reverse, span=350, replay=True)
        == balanced
    )
    skew = wave.expose(
        matched,
        wave.staggered(matched),
        tmp_path / "skew.bin.gz",
        reverse=reverse,
        span=350,
        mode="staggered",
    )
    a, mid, b = skew["boundary_addresses"]
    assert (a ^ b).bit_count() == 2 and (a ^ mid).bit_count() == (mid ^ b).bit_count() == 1
    assert skew["status"] == "REJECT" and skew["actual_outlet_edges"] == 2
    assert skew["boundary_words"] == ["0" * 8, "1" + "0" * 7, "0" * 8]


@pytest.mark.parametrize(
    "events,status", [((2,), "OBSERVED"), ((3,), "REJECT"), ((2, 2, 2), "REJECT")]
)
def test_raw_controls_include_sub_gt_edges_and_validate_physical_time(events, status):
    base = SimpleNamespace(
        start=lambda *args: None,
        note=lambda *args: None,
        sample=lambda *args: None,
        result=lambda n: dict(status="OBSERVED"),
        phases=[SimpleNamespace(rising=False)],
    )
    view = SimpleNamespace(
        order=(0, 1),
        address=(0,),
        outputs=(1,),
        e=SimpleNamespace(qpins={}),
        timing=SimpleNamespace(
            skew=[], dynamic={0: (0, 0), 1: (1, 1)}, arrivals={0: {0: (0, 0)}, 1: {0: (1, 1)}}
        ),
        graph={0: (), 1: (0,)},
    )
    source = ("lever[powered=false]", "lever[powered=true]")
    diode = ("repeater[powered=false,locked=false]", "repeater[powered=true,locked=false]")
    tracker = Branches(base, view)
    tracker.start({0: source[0], 1: diode[0]}, 10, {})
    tracker.note(0, 11, *source)
    for i, dt in enumerate(events):
        tracker.note(1, 11 + dt, diode[i % 2], diode[1 - i % 2])
    tracker.sample(
        0, dict(start_tick=11, sample_tick=25), "1", "1", {0: source[1], 1: diode[1]}, {}
    )
    record = tracker.result(0)
    assert record["status"] == status
    assert record["read_cone"]["actual"]["outlet"] == len(events)
    assert record["read_cone"]["extra"].get("outlet", 0) == len(events) - 1
