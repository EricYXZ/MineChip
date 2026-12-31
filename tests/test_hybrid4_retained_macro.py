"""Unlabelled storage extraction, free-Q setup and raw-event faults."""

from copy import deepcopy
from itertools import product
import json

import pytest

from tools.hybrid4 import retained_gt as gt, retained_lvs as lvs, retained_macro as macro
from tools.hybrid4 import retained_proof as proof, retained_ring as ring


@pytest.fixture(scope="module")
def board():
    return macro.build()


@pytest.fixture(scope="module")
def array(board):
    return lvs.Array(board)


def test_separate_read_and_write_all_address_pairs(array):
    old = (0, 4, 9, 15, 7, 13, 8, 1)
    for w, r, we in product(range(8), range(8), range(2)):
        pins = gt._bits((15 - old[w]), w, r, we)
        before = array.levels(pins, old)
        assert before[array.taps["bus"]] == old[r]
        pins[-1] = 1
        after = array.levels(pins, old)
        expected = tuple((15 - v if j == w and we else v) for j, v in enumerate(old))
        assert tuple(after[c.retained] for c in array.cells) == expected
        assert after[array.taps["bus"]] == expected[r]
        assert all(after[p] == 15 * ((expected[r] >> i) & 1) for i, p in enumerate(array.outputs))
    report = array.describe()
    assert report["loops"] == 8 and report["aperture_rt"] == [31, 32, 33]
    assert report["read_to_bus_rt"] == 50


def test_independent_formal_endpoints_and_passive_voxels(board):
    fresh = lvs.Array(ring.restore(json.loads(json.dumps(ring.snapshot(board)))))
    reference, physical, bits = proof.miter(fresh)
    assert set(reference.state) == set(physical["state"]) == set(physical["next"])
    assert len(set(physical["state"].values())) == 32
    assert len(reference.outputs) == len(physical["outputs"]) == 408
    assert bits == 440


def test_reject_alias_injected_row_and_crossed_sense(board):
    changed = deepcopy(board)
    changed.probes["q", 0] = changed.probes["q", 1]
    with pytest.raises(ValueError, match="duplicate or missing"):
        lvs.Array(changed)
    changed = deepcopy(board)
    changed.probes["read", 0] = changed.probes["read", 3]
    with pytest.raises(ValueError, match="crossed row"):
        lvs.Array(changed)
    changed = deepcopy(board)
    changed.inputs[4], changed.inputs[7] = changed.inputs[7], changed.inputs[4]
    with pytest.raises(ValueError, match="crossed row|unqualified write"):
        lvs.Array(changed)


def test_actual_twelve_pins_only_and_three_rt_is_not_a_four_rt_witness(array):
    cases = [(15, 1, 1, 1), (1, 1, 1, 1), (11, 7, 1, 0), (6, 2, 7, 1), (5, 3, 2, 0)]
    report, raw = gt.exercise(array, cases)
    assert report["status"] == "PASS"
    assert set(raw["order"][i] for _, i, _ in raw["drives"]) <= set(array.inputs)
    assert report["observed_rows"][2][2] == 15 and report["observed_rows"][3][2] == 1
    bad, _ = gt.exercise(array, cases, width_rt=3)
    assert bad["status"] == "REJECT"
