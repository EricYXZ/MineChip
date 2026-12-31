"""M3 input coverage, same-distance material and domain-transition checks."""

import pytest
from tools.hybrid4 import bridge, bridge_ticks, bridge_workload as wl, bridge_extract


@pytest.mark.parametrize("width", [4, 8, 32])
def test_universal_local_combinations_and_directed_edges(width):
    ops = wl.combinations(width)
    assert wl.coverage(width, ops) == [512] * (width // 4)
    assert wl.combinations(width, wl.SEED + 1) != ops
    observed = wl.observed(width)
    assert all(
        values == [256] * (width // 4) for values in wl.observed_coverage(width, observed).values()
    )
    timed = wl.timed(width)
    assert len(timed) == wl.GROUP * (wl.SCORED + wl.WARMUP + 1)
    for n, f in enumerate(timed):
        if n == 0:
            continue
        if n % wl.GROUP != wl.SAMPLE:
            assert f.front == timed[n - 1].front
        if n % wl.GROUP != wl.CAPTURE:
            assert f.held == timed[n - 1].held
    chains = wl.cold(width)
    assert all(a[-1] == b[0] for a, b in zip(chains, chains[1:]))
    assert len(set(v[-1].held for v in chains)) == 4


@pytest.mark.parametrize("reverse", [False, True])
def test_balanced_pack_and_select_even_when_both_words_change(reverse):
    raw = bridge.build(4, variant=5, span=16)
    model = bridge_ticks.estimate(raw, wl.observed(4), warmup=0, sentinel=0, reverse=reverse)
    assert model["missing_edges"] == model["extra_edges"] == 0
    assert model["transition_gt"] == dict(
        packed_i=[14], packed_a=[14], bus_x=[34], bus_t=[42], sample=[24], commit=[26], lamp=[26]
    )


def test_real_distance_and_two_independent_clocks():
    near, far = [bridge.build(32, variant=5, span=n) for n in (0, 96)]
    a, b = map(bridge_extract.Extracted, (near, far))
    assert len(far.blocks) - len(near.blocks) == 96 * 16 * 3 // 2
    assert b.delay - a.delay == 48
    assert a.sample_rt == b.sample_rt == 12 and a.capture_rt == b.capture_rt == 13
    assert len(b.walls) == 3 and len(b.locks) == 129
    far.span = 64
    with pytest.raises(ValueError):
        bridge_extract.Extracted(far)
