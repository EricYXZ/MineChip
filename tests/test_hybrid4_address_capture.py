"""A physical 5-bit read hold must reject skew, missing locks and early release."""

from dataclasses import asdict

import pytest

from rededa.pnr import near_bank, near_bank_lvs
from rededa.verify.ticks import Device
from tools.hybrid4 import (
    address_capture as capture,
    address_capture_events,
    address_capture_inspect,
    address_capture_proof,
    address_capture_study,
    short_bank,
    short_bank_proof,
    short_bank_study,
)


@pytest.fixture(scope="module")
def bank():
    rows = tuple(range(1, 32))
    reference = near_bank.make(rows, 8, south_read=True)
    contract = short_bank_proof.boundary(reference, near_bank_lvs._probe(reference))
    master = short_bank.make(rows, 8, shared=True, share_data=True)
    pair = near_bank_lvs._probe(master)
    timing = dict(first_rt=48, last_rt=70, half_rt=152)
    trial = capture.build(master, timing)
    e, report = address_capture_inspect.inspect(master, trial, pair, contract, timing)
    return master, trial, pair, contract, timing, e, report


def test_gate_release_is_charged_to_every_bit_and_the_clock_can_stay_high(bank):
    master, trial, pair, contract, timing, e, report = bank
    assert trial.size == master.size
    assert report["clock_rt"] == master.clock_delay_rt
    assert report["close_rt"] + 2 <= timing["first_rt"]
    assert report["release_rt"] >= timing["last_rt"] + 2
    assert report["write_width_rt"] == 4 and report["skew_rt"] == 0
    assert len(report["address_locks"]) == 5 and report["state_bits"] == 248
    # The first bit moves three times. Individual high and low data
    # pulses are intentionally present while the address gates are held.
    active = dict(final=31, events=[
        (96, 0, 15), (100, 0, 0), (110, 2, 15), (120, 1, 15), (126, 0, 15),
        (132, 3, 15), (140, 4, 15),
    ])
    inactive = dict(final=0, events=[(96 + 8*j, j, 0) for j in range(5)])
    wave = dict(initial=0, frames=[active, inactive] * 4)
    writes = list(short_bank_study._stimuli(contract, 8, 123))
    open_result = address_capture_events.run(master, pair, contract, wave, writes, timing)
    assert open_result["extra_edges"]["address"] > 0
    assert open_result["extra_edges"]["suppress"] > 0
    for reverse in (False, True):
        new = address_capture_events.run(
            master, pair, contract, wave, writes, timing, guarded=(e, report), reverse=reverse,
            high_rt=timing["half_rt"] * (2 if reverse else 1),
        )
        assert new["gate_edges"] == 80 and not any(new["extra_edges"].values())
        assert new["write_opens"] == new["write_closes"] == open_result["write_opens"]
        assert new["final_memory_sha256"] == open_result["final_memory_sha256"]


def test_phase_proof_binds_the_real_diodes_and_replays_physical_faults(bank, tmp_path):
    master, trial, pair, contract, timing, e, report = bank
    results = []
    for replay in (False, True):
        proof = address_capture_proof.prove(
            tmp_path / "proof", e, pair, contract, report, replay=replay,
        )
        faults = address_capture_study._faults(
            tmp_path, master, trial, pair, contract, timing, report, replay,
        )
        assert proof["status"] == "PROVED" and proof["free_entrances"] == 5
        assert proof["checked_bits"] == 5 * 248 + 3 * 8 + 12 and proof["state_bits"] == 248
        assert faults["negative"]["status"] == "COUNTEREXAMPLE"
        assert len(faults["mutations"]) == 3
        results.append((proof, faults))
    assert results[0] == results[1]


def test_insufficient_low_phase_and_an_unbounded_input_window_do_not_qualify(bank):
    master, trial, pair, contract, limits, _, timing = bank
    with pytest.raises(ValueError, match="clock reversal"):
        address_capture_inspect.inspect(
            master, trial, pair, contract, dict(limits, half_rt=timing["hold_rt"])
        )
    with pytest.raises(ValueError, match="while transparent"):
        address_capture_inspect.inspect(
            master, trial, pair, contract, dict(limits, last_rt=timing["release_rt"] - 1)
        )
    with pytest.raises(ValueError, match="settling margin"):
        capture.build(master, limits, guard=0)


def test_quiescence_budget_accounts_for_reconvergent_pulse_stretch():
    a, b, q = (1, 1, 1), (3, 1, 1), (2, 1, 2)
    wiring = {a: Device("source"), b: Device("source"), q: Device("repeater", (a, b), delay_rt=4)}
    data = dict(
        format="minechip/address-projection-1", rows=[0, 1], period_gt=240,
        sources=[[a, "la", 1, 0, 0], [b, "lb", 1, 0, 4]], pins=[q],
        devices=[[p, asdict(d)] for p, d in wiring.items()],
    )
    limits = capture.bounds(data)
    assert limits["contacts"] == [(5, 12)] and limits["merges"] == 1
    assert limits["last_rt"] > 5 + 4
    data["devices"][2][1]["kind"] = "observer"
    with pytest.raises(ValueError, match="unbounded toggle"):
        capture.bounds(data)


def test_budget_reverses_real_loads_and_preserves_setup_and_readout_costs():
    from types import SimpleNamespace
    from tools.hybrid4.address_capture_budget import _suffix

    a, b, u, v, w, z = ((x, 0, 0) for x in range(6))
    topology = {a: (), b: (), u: (a,), v: (u, b), w: (v,), z: (u,)}
    lengths = {a: 1, b: 1, u: 2, v: 3, w: 1, z: 1}
    result = _suffix(SimpleNamespace(kind=lambda p: "repeater"), tuple(topology),
                     topology, lengths, [(w, 2), (u, 1)], [(z, 8)], [a, b])
    assert result["feedback"]["delay_rt"] == [8, 6]
    assert result["readout"]["delay_rt"] == [11, None]
    assert [row[-1] for row in result["feedback"]["paths"][0]] == [2, 3, 1]


def test_address_sweep_contains_every_pair_and_noncoincident_pulses():
    from tools.hybrid4.address_capture_sweep import _attack, walk

    sequence = walk(5)
    pairs = set(zip(sequence, sequence[1:]))
    assert len(sequence) == 1025 and pairs == {(i, j) for i in range(32) for j in range(32)}
    contacts = [(100 + i, 132 + i) for i in range(5)]
    for old, new in sorted(pairs):
        challenge = _attack(old, new, contacts)
        assert len(challenge["events"]) == 10 + (old ^ new).bit_count()
        value = old
        for gt, bit, high in challenge["events"]:
            earliest, latest = contacts[bit]
            assert 2 * earliest <= gt <= 2 * latest
            assert bool(high) != bool(value >> bit & 1)
            value ^= 1 << bit
        assert value == challenge["final"] == new
