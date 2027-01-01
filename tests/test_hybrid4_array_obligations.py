"""Contact coverage, free state and independently replayed hidden branch faults."""

from copy import copy
from dataclasses import replace

import pytest

from tools.hybrid4 import array_obligations as audit, async_decode, byte_lab_board
from tools.hybrid4 import array_obligations_binary as binary, array_obligations_voltage as voltage
from tools.hybrid4.array_obligations_core import clock_witness, window_witness


def _clock():
    return {
        "step": ("lever", (), 0, 0),
        "fast": ("torch", ("step",), 0, 1),
        "bend": ("repeater", ("fast",), 0, 1),
        "long": ("repeater", ("step",), 0, 4),
        "late": ("repeater", ("long",), 0, 2),
        "pulse": ("torch", ("bend", "late"), 0, 1),
    }


def test_command_uses_two_actual_delay_arms_and_independent_history(tmp_path):
    proof, cut = clock_witness(_clock(), {"pulse"}, "step")
    assert cut["leading_rt"] == 3 and cut["width_rt"] == 4
    assert cut["delayed_samples_rt"] == [0, 1, 2, 3, 4, 6, 7]
    checked = proof.prove(tmp_path / "clock", False)
    assert checked["checked_bits"] == 6 and checked["free_inputs"] == 7
    assert proof.prove(tmp_path / "clock", True) == checked
    for point, data in (
        ("late", ("repeater", ("long",), 0, 3)),
        ("fast", ("repeater", ("step",), 0, 1)),
        ("pulse", ("repeater", ("bend", "late"), 0, 1)),
    ):
        with pytest.raises(ValueError):
            clock_witness({**_clock(), point: data}, {"pulse"}, "step")


def test_actual_lock_is_not_assumed_open_and_has_an_exact_time(tmp_path):
    eq = {
        "inhibit": ("torch", ("pulse",), 0, 1),
        "blocked": ("torch", ("enable",), 0, 1),
        "lock": ("repeater", ("inhibit", "blocked"), 0, 1),
    }
    target = [("lock", "inhibit", {"enable": True}, False, (5,))]
    proof, result = window_witness(eq, "pulse", ("enable",), 3, target)
    assert result["delayed_raw_clock_samples_rt"] == [5, 9]
    assert proof.prove(tmp_path / "hold", False)["free_inputs"] == 3
    eq["lock"] = ("repeater", ("inhibit", "blocked"), 0, 2)
    with pytest.raises(ValueError, match="physical phase"):
        window_witness(eq, "pulse", ("enable",), 3, target)


@pytest.fixture(scope="module")
def pair():
    a, b = (byte_lab_board.Board(key) for key in "AB")
    _, view, _ = async_decode.balance(a.master)
    a.master = view.master
    a.blocks = {**view.e.b, **dict.fromkeys(a.outputs, "redstone_lamp")}
    a.fixture = replace(a.fixture, blocks=a.blocks)
    return a, b


def test_independent_physical_material_and_probe_order(pair):
    a, b = pair
    bad = copy(a)
    bad.blocks = dict(a.blocks)
    bad.blocks[a.drivers[0]] = "repeater[delay=2,facing=north]"
    bad.fixture = replace(a.fixture, blocks=bad.blocks)
    with pytest.raises(ValueError, match="one-tick output"):
        audit._terminals(bad)
    bad = copy(b)
    bad.probes = list(b.probes)
    bad.probes[0], bad.probes[1] = bad.probes[1], bad.probes[0]
    with pytest.raises(ValueError, match="misidentified"):
        voltage.extract(bad, audit._terminals(bad))
    bad = copy(b)
    bad.electrodes = dict(b.electrodes)
    x, y = list(bad.electrodes)[:2]
    bad.electrodes[x], bad.electrodes[y] = bad.electrodes[y], bad.electrodes[x]
    with pytest.raises(ValueError, match="misidentified"):
        voltage.extract(bad, audit._terminals(bad))


def test_binary_inputs_and_all_masked_contributions_are_independent_goals(pair, tmp_path):
    a, _ = pair
    view, eq, raw, pulse, _, metadata = binary.extract(a, audit._terminals(a))
    timing, envelope = binary.windows(view, eq, pulse, metadata["leading_rt"])
    assert len(timing.contacts) == envelope["gates"] == 256
    proof, topology = binary.build(view, eq, raw, pulse)
    assert len(topology["merges"]) == 7 * 32
    certificate = proof.prove(tmp_path / "all", False)
    assert certificate["free_state_bits"] == 256
    for role in ("physical_q", "write_data", "inhibit", "suppress", "sense"):
        assert certificate["roles"][role] == 256
    fault, _ = binary.build(view, eq, raw, pulse, fault=True)
    bad = fault.counterexample(tmp_path / "bad", False)
    assert bad["public"]["status"] == "PROVED" and bad["status"] == "COUNTEREXAMPLE"
    assert fault.counterexample(tmp_path / "bad", True) == bad


def test_voltage_uses_actual_mask_strength_before_and_after_every_read_merge(pair, tmp_path):
    _, b = pair
    lanes, _, clock = voltage.extract(b, audit._terminals(b))
    timing, intervals = voltage.windows(b, lanes, clock["leading_rt"])
    assert intervals["gates"] == len(timing.contacts) == 128
    assert timing.prove(tmp_path / "timed", False)["status"] == "PROVED"
    proof, topology = voltage.build(lanes[0])
    assert len(topology["merges"]) == 7
    certificate = proof.prove(tmp_path / "lane", False)
    assert certificate["free_state_bits"] == 32 and certificate["roles"]["read_merge"] == 7
    assert certificate["roles"]["adc_restore"] >= 12
    assert certificate["roles"]["read_gate"] == certificate["roles"]["retained"] == 8
    fault, _ = voltage.build(lanes[0], fault=True)
    bad = fault.counterexample(tmp_path / "bad", False)
    assert bad["public"]["status"] == "PROVED" and bad["status"] == "COUNTEREXAMPLE"
    assert fault.counterexample(tmp_path / "bad", True) == bad


def test_portable_geometry_round_trip_preserves_the_actual_fixture_and_cuts(pair, tmp_path):
    for board in pair:
        folder = tmp_path / board.side
        folder.mkdir()
        path = folder / "geometry.json"
        info = audit.io.freeze(path, audit._geometry(board), False)
        clone = audit.load_board(folder)
        assert audit.io.freeze(path, audit._geometry(clone), True) == info
        assert audit.io.identity(board.fixture) == audit.io.identity(clone.fixture)
        if clone.side == "A":
            assert binary.extract(clone, audit._terminals(clone))[0].e.b == audit._terminals(clone)
        else:
            assert len(voltage.extract(clone, audit._terminals(clone))[0]) == 8


def test_replay_refuses_a_different_ledger_before_opening_any_electrical_data(tmp_path):
    audit.io.freeze(tmp_path / "result.json", {"files_sha256": "a" * 64}, False)
    with pytest.raises(ValueError, match="different physical pair"):
        audit.main([str(tmp_path), "--expected-sha256", "b" * 64])


def test_no_default_state_or_name_selects_the_last_partial_read_tree(pair):
    a, _ = pair
    view, eq, raw, pulse, _, _ = binary.extract(a, audit._terminals(a))
    proof, topology = binary.build(view, eq, raw, pulse)
    assert proof.phy["initial_state"] == proof.ref.initial_state == {}
    assert len(proof.phy["state"]) == a.width * a.depth
    # Remove a single incoming sense operand from a wired OR. The public
    # output may remain zero for the parked fixture, but the graph no
    # longer has every independent row as a contributor.
    merge, _ = topology["merges"][-1]
    op, links, arg, delay = eq[merge]
    assert len(links) == 2
    bad = {**eq, merge: (op, links[:1], arg, delay)}
    with pytest.raises(ValueError, match="read tree"):
        binary.build(view, bad, raw, pulse)
