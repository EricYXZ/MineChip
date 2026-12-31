"""Counterexamples from the XYZ solver keep exact electrical resource owners."""

from types import SimpleNamespace

import pytest

from tools.hybrid4 import mesh_recover, mesh_witness

REQUEST = b"""MESH 7 7 1 4 2 0 32 17
0 0 2 0 2
0 2 0 2 0
1 4 2 4 2
1 2 4 2 4
0 2
1 3
SHELVES 0 0
"""
PATHS = b"1 16 2\n14 16 18 67\n2 16 30 79\n"


def test_counterexample_recovers_fork_and_collector_ownership():
    assert mesh_witness.dispute(REQUEST, PATHS) == [[[2, 0, 2], [1, 2]]]
    after_rise = b"1 16 2\n14 63 65 67\n2 51 65 79\n"
    assert mesh_witness.dispute(REQUEST, after_rise) == [[[2, 1, 2], [-4, -3]]]
    # Both private wires jump over the collision. Its two physical
    # isolating diodes occupy the same cell despite disjoint endpoints.
    sideways = REQUEST.replace(b"0 0 2 0 2", b"0 0 3 0 3").replace(b"1 4 2 4 2", b"1 4 3 4 3")
    hidden = b"1 12 2\n21 23 25 74\n2 16 30 79\n"
    assert mesh_witness.dispute(sideways, hidden) == [[[2, 0, 3], [1, 2]]]
    sideways = sideways.replace(b"0 2 0 2 0", b"0 1 0 1 0").replace(b"1 2 4 2 4", b"1 1 4 1 4")
    double = b"1 12 2\n21 23 25 74\n1 15 29 78\n"
    assert mesh_witness.dispute(sideways, double) == [[[1, 0, 3], [1, 2]]]


def test_native_counter_must_equal_the_full_pitch_counter():
    keys = [(0, 11), (0, 12), (1, 13), (1, 14)]
    a, b, c, d = keys
    pack = SimpleNamespace(
        plan=SimpleNamespace(depth=1), grid=(4, 4),
        sinks={a: [c], b: [d]}, sources={c: [a], d: [b]},
        table={k: i for i, k in enumerate(keys)}, collisions=1,
        mesh={(a, c): [(0, 0, 2), (2, 0, 2), (4, 0, 2), (4, 1, 2)],
              (b, d): [(2, 0, 0), (2, 0, 2), (2, 0, 4), (2, 1, 4)]},
    )
    assert mesh_recover.resources(pack) == {(2, 0, 2): {1, 2}}
    pack.collisions = 3
    with pytest.raises(ValueError, match="congestion count"):
        mesh_recover.resources(pack)


@pytest.mark.parametrize("change", [
    (b"1 16 2", b"2 16 2"), (b"1 16 2", b"1 33 2"),
    (b"16 18 67", b"16 18 68"), (b"14 16 18", b"14 17 18"),
])
def test_counterexample_rejects_changed_budget_contact_or_claim(change):
    with pytest.raises(ValueError):
        mesh_witness.dispute(REQUEST, PATHS.replace(*change))
