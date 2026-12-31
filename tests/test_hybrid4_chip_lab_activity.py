"""Offline power-accounting controls. These cases launch no server or full chip."""

from itertools import product

import numpy as np
import pytest

from rededa.pnr import hex_program
from rededa.verify import hybrid_rom
from tools.hybrid4 import chip_activity as study
from tools.hybrid4 import chip_transitions as transitions


@pytest.mark.parametrize("balanced", [False, True])
def test_isolated_receiver_does_not_charge_source_edges_as_extra(balanced):
    words = tuple(range(16))
    geometry = dict(x=64, y=70, address_z=[0, 6, 12, 18], data_z=[22, 24, 26, 28])
    tile = hex_program.make(words, balanced=balanced, **geometry)
    info = {**geometry, **{k: tile[k] for k in ("hex", "inputs", "outputs", "size")}}
    layout = {"program_rom": info, "blocks": tile["blocks"]}
    model = hybrid_rom.inspect(layout)
    addresses = [v for pair in product(range(16), repeat=2) for v in pair]
    excess = study._receiver(layout, model, addresses, words)
    assert excess.shape == (511, 4)
    assert bool(np.any(excess)) is not balanced
    assert np.all(excess % 2 == 0)


def test_captured_envelope_omits_pause_without_changing_measurement_denominator():
    samples = [("00", "01", "0"), ("00", "11", "0"), ("00", "10", "0"), ("00", "00", "0")]
    matrix = np.array([[1, 2, 3, 4], [4, 3, 2, 1]])
    phase, pc = study._profile(samples, np.array([0, 2]), matrix, ["a", "b"], ["b"], [0, 1])
    assert pc == [0, 1, 1, 0, 0]
    assert phase["windows"] == 2 and phase["excluded_partial_windows"] == 2
    assert phase["phase_floor"] == 6 and phase["calls_mean"] == 10
    assert phase["address_correlation"] is None
    actual = study._baseline({"torch": 4, "repeater": 4, "comparator": 1, "observer": 1}, 240, 4)
    assert actual["measured_calls_per_cycle"] == 60
    assert actual["modeled_by_kind"]["torch"] == 42
    assert actual["unassigned_calls_per_cycle"] == 7.5


def test_directed_address_walk_and_order_independent_recovery():
    pairs = transitions._walk(16)
    assert pairs[0] == pairs[-1] == 0 and len(pairs) == 257
    assert set(zip(pairs, pairs[1:])) == set(product(range(16), repeat=2))
    pins = dict(address_z=[0, 6], data_z=[12, 14, 16, 18], address_probes=[[4, 67, 0], [4, 67, 6]])
    row = transitions.address_matrix(pins, (0, 15, 2, 13), perturb=True)
    assert row["directed_pairs"] == 16
    reports = row["observations"]
    assert reports["aligned"]["extra_output_edges"] == 0
    assert reports["aligned"]["arrival_rt"] == [0, 3]
    assert len(reports["perturbations"]) == 4


def test_skew_target_respects_existing_longest_inlet_and_physical_pitch():
    pins = {"address_probes": [[5, 70, z] for z in (10, 16, 26, 32)]}
    assert transitions._phases(pins, [9, 18, 17, 20]) == [15, 18, 23, 26]
