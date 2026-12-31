"""Physical short-bank checks, including arbitrary-state and word-entry faults."""

from copy import deepcopy

import pytest

from rededa.pnr import near_bank, near_bank_lvs, near_place
from rededa.verify import lvs
from tools.hybrid4 import short_bank, short_bank_fit, short_bank_proof, short_bank_study


@pytest.mark.parametrize("count,width,pad", [(8, 8, 0), (15, 16, 1), (16, 8, 4)])
@pytest.mark.parametrize("packed", [False, True])
def test_two_real_decks_share_one_four_rt_pulse(count, width, pad, packed):
    rows = tuple(range(1, count + 1))
    source = near_bank.make(rows, width, clock_pad_rt=pad, south_read=True)
    candidate = short_bank.make(rows, width, clock_pad_rt=pad, packed=packed)
    old = near_bank_lvs._probe(source)
    new = near_bank_lvs._probe(candidate)
    contract = short_bank_proof.boundary(source, old)
    result = short_bank_proof.metrics(candidate, new)
    assert result["memory_bits"] == result["clock_sinks"] == count * width
    assert result["clock_rt"] == candidate.spec.clock_delay_rt
    assert result["skew_rt"] == 0 and result["width_rt"] == 4
    assert result["q_read_max_rt"] < short_bank_proof.metrics(source, old)["q_read_max_rt"]
    assert {r["q"][1] for r in new[0].reg.values()} == {40, 48}
    assert len(short_bank_study.timing(candidate, new, contract)) == width
    assert set(source.inputs) == set(candidate.inputs)
    assert all((p[1] - candidate.inputs[n][1]) % 4 == 0 for n, p in source.inputs.items())


def test_retiming_is_a_physical_constraint_and_cannot_be_overridden_by_a_header():
    master = short_bank.make(range(8), 8)
    real = near_bank_lvs._probe(master)
    side = next(iter(real[0].locks.values()))
    master.blocks[side] = master.blocks[side].replace("delay=1", "delay=2")
    with pytest.raises(lvs.RuleError, match="CLK.SKEW"):
        near_bank_lvs._probe(master)


def test_true_arbitrary_q_equivalence_including_masked_read_backfeed(tmp_path):
    folder = tmp_path / "test"
    rows = (4, 7, 2, 3, 5, 1, 6, 0)
    result = short_bank_study.run(folder, rows, 8, count=16, negative=True)
    proof = result["proof"]
    assert proof["state_bits"] == 64 and proof["checked_bits"] == 5 * 64 + 3 * 8
    assert result["crossfeed"]["result"]["status"] == "COUNTEREXAMPLE"
    assert result["proposed_events"]["extra_edges"]["suppress"] == 0
    assert result["proposed_events"]["extra_edges"]["sense"] == 0
    assert result["proposed_events"]["extra_edges"]["output"] == 0
    assert result == short_bank_study.run(folder, rows, 8, count=16, negative=True, replay=True)


def test_interstitial_collection_keeps_the_original_low_deck_holes():
    rows = tuple(range(16))
    normal = short_bank.plan(rows, 8)
    taps = (10, 14, None, 18, 26, 28, 32, 40)
    mixed = short_bank.plan(rows, 8, read_taps=taps)
    _, fixed, _ = short_bank_fit.clearance(normal)
    _, changed, _ = short_bank_fit.clearance(mixed)
    assert changed <= fixed
    master = short_bank.Array(mixed)
    baseline = near_bank.make(rows, 8, south_read=True)
    contract = short_bank_proof.boundary(baseline, near_bank_lvs._probe(baseline))
    trial = near_bank_lvs._probe(master)
    assert len(short_bank_study.timing(master, trial, contract)) == 8
    assert short_bank_proof.miter(contract, trial)[0].outputs


@pytest.mark.parametrize("mirror", [True, False])
def test_real_region_and_installed_clock_and_sense_crossings(mirror):
    from rededa.pnr import near_bank_proof

    rows = tuple(range(8))
    spec = near_bank.plan(rows, 8, q_y=-40, south_read=True)
    region = near_place.Region("x", 4, -40, 16, spec, -40)
    experiment = short_bank_fit.replan(region)
    assert experiment.back < region.back and experiment.top == region.plane
    master = short_bank.make(rows, 8)
    layout, masters, e, phy = short_bank_fit.build(master, mirror=mirror)
    assert phy.stats["cts"]["skew_rt"] == 0
    assert phy.stats["cts"]["insertion_rt"] == master.clock_delay_rt + 12
    desc = layout["near_banks"]["boundary"]
    actual = masters["boundary"]
    _, _, good = near_bank_proof._check(actual, e, desc["offset"], desc["names"])
    assert good["state_bits"] == 64
    alias = deepcopy(desc["names"])
    first, second, *_ = alias
    alias[first], alias[second] = alias[second], alias[first]
    with pytest.raises(lvs.RuleError):
        near_bank_proof._check(actual, e, desc["offset"], alias)
