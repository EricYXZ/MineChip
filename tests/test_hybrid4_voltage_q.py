"""No launcher or archived game required to check the typed-Q contract."""

from dataclasses import replace
from time import monotonic

import pytest

from rededa import redproof
from tools.hybrid4 import mem_extract, memory, voltage_q as q, voltage_q_evidence as evidence


@pytest.fixture(scope="module")
def real():
    e = mem_extract.Extracted(memory.build(16, 4, 1, variant=10))
    return e, q.extract(e)


def test_one_native_comparator_provides_four_independent_state_slots(real):
    e, sites = real
    before = e.blocks.copy()
    m = q.manifest(e, sites)
    assert (m["state_bits"], m["receiver_bits"], m["added_blocks"]) == (64, 4, 0)
    values = q.exercise(e, sites)
    assert values["independent_basis"] == 64
    assert len(sites) == len({s.comparator for s in sites}) == 16
    assert all(set(column) == set(range(16)) for column in zip(*values["samples"], strict=True))
    assert e.blocks == before
    assert len(evidence._controls(e, sites)) == 6


@pytest.mark.parametrize("bad", [True, -1, 16, None, 0.0, "3"])
def test_reject_missing_powered_or_invalid_amplitude(real, bad):
    _, sites = real
    levels = {s.comparator: 1 for s in sites}
    levels[sites[0].comparator] = bad
    with pytest.raises(ValueError, match="OutputSignal"):
        q.decode(sites, levels)


def test_no_aliases_or_cross_slot_reconstruction(real):
    e, sites = real
    levels = {s.comparator: 1 for s in sites}
    malformed = replace(sites[1], bit_slots=sites[0].bit_slots)
    with pytest.raises(ValueError, match="duplicated"):
        q.decode((sites[0], malformed, *sites[2:]), levels)
    with pytest.raises(ValueError, match="aliased"):
        q.decode((*sites[:-1], sites[0]), levels)
    with pytest.raises(ValueError, match="order"):
        q.miter(e, sites[::-1])


def test_opaque_source_labels_cannot_change_decoding(real):
    import random

    e, sites = real
    levels = {s.comparator: s.row for s in sites}
    expected = q.raw_bits(e, range(16))
    names = [f"opaque_{j:x}" for j in range(64)]
    random.Random(735).shuffle(names)
    assert q.sample_state(sites, levels, names) == dict(zip(names, expected, strict=True))
    with pytest.raises(ValueError, match="logical Q"):
        q.sample_state(sites, levels, [*names[:-1], names[0]])
    bad = replace(sites[0], bit_slots=(False, True, 2, 3))
    with pytest.raises(ValueError, match="order"):
        q.manifest(e, (bad, *sites[1:]))


def test_repeater_replacing_a_sample_cannot_be_a_voltage_state(real):
    import copy

    e, sites = real
    bad = copy.copy(e)
    bad.eq = dict(e.eq)
    p = sites[0].comparator
    bad.eq[p] = ("repeater", *bad.eq[p][1:])
    with pytest.raises(ValueError, match="strength"):
        q.extract(bad)


def test_every_state_is_free_and_all_endpoints_survive_random_renaming(real):
    e, sites = real
    g, p, bits = q.miter(e, sites)
    h, a, renamed = q.miter(e, sites, seed=9182)
    assert bits == renamed == 660
    assert not set(g.inputs).intersection(h.inputs)
    assert not set(g.state).intersection(h.state)
    assert not set(g.outputs).intersection(h.outputs)
    assert list(p["state"].values()) == list(a["state"].values())
    assert p["nodes"] == a["nodes"] and set(p["next"]) == set(p["state"])
    for gold, physical in ((g, p), (h, a)):
        circuit, meta, _ = redproof._start(monotonic(), 10_000, gold, physical, None)
        assert meta["checked_bits"] == bits and meta["state_bits"] == 68
        assert meta["symbolic_variables"] == len(gold.inputs) + 68
        assert len(set(circuit.external)) == len(circuit.external)
    for seed in (None, 9182):
        _, _, partial = q.miter(e, sites, seed=seed, split_adc=True)
        gd, net, converted = q.converter(e, seed=seed)
        _, meta, _ = redproof._start(monotonic(), 10_000, gd, net, None)
        assert partial + converted == bits
        assert meta["data_bits"] == 4 and meta["checked_bits"] == converted


@pytest.mark.parametrize("powered", [True, False])
def test_native_proof_replay_and_false_boolean_shadow(real, tmp_path, powered):
    e, sites = real
    bundle = q.encoding_miter(e, sites, powered=powered)
    first = evidence._proof(tmp_path, "trial", bundle, cache=None, replay=False, negative=powered)
    assert first["status"] == ("COUNTEREXAMPLE" if powered else "PROVED")
    assert first["checked_bits"] == 128
    assert (
        evidence._proof(tmp_path, "trial", bundle, cache=None, replay=True, negative=powered)
        == first
    )
    if powered:
        assert any(0 < x < 15 for x in first["counterexample"])
    trace = tmp_path / "trial/redproof.trace"
    trace.write_bytes(trace.read_bytes() + b"x")
    with pytest.raises(ValueError):
        evidence._proof(tmp_path, "trial", bundle, cache=None, replay=True, negative=powered)
