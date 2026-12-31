"""Small exhaustive controls for the detached mesh-cut experiments."""

from dataclasses import replace
from itertools import product

import pytest

from rededa.synth.fabric import Gate
from rededa.verify import redproof
from tools.hybrid4 import mesh_cut as mc
from tools.hybrid4 import mesh_cut_cost, mesh_cut_proof, mesh_cut_request


def _network():
    return mc.Network(
        free=(1, 2, 3, 4),
        gates={
            5: Gate((1, 2)),
            6: Gate((1, 2, 3), True),
            7: Gate((5, 4)),
            8: Gate((6,)),
            9: Gate((7,)),
        },
        ports=(8, 9),
        rank={1: 0, 2: 0, 3: 0, 4: 0, 5: 1, 6: 2, 7: 2, 8: 3, 9: 3},
        capture=((1, 8, 9), (2, 9, None)),
    ).check()


def test_complete_free_source_cut_and_resolution_replay(tmp_path):
    source = _network()
    trial, data = mc.rewrite(source)
    assert data["counts"]["edited"] and mc.bound(trial)["arcs"] < mc.bound(source)["arcs"]
    assert source.free == trial.free and source.capture == trial.capture
    for vector in product(range(2), repeat=len(source.free)):
        old = mesh_cut_proof._simulate(source, vector)
        assert old == mesh_cut_proof._simulate(trial, vector)
    proof = mesh_cut_proof.prove(source, trial, tmp_path / "proof")
    assert proof["checked_bits"] == 4 and proof["negative"]["observed"]
    assert mesh_cut_proof.prove(source, trial, tmp_path / "proof", replay=True) == proof


def test_duplicate_q_and_real_input_substitution_are_rejected(tmp_path):
    original = _network()
    with pytest.raises(ValueError, match="independent Q"):
        replace(original, capture=((1, 8, 9), (1, 9, None))).check()
    faulty = replace(original, gates={**original.gates, 5: Gate((1, 3))})
    trial = redproof.prove(
        mesh_cut_proof._reference(original), mesh_cut_proof._physical(faulty),
        tmp_path / "failure", top="mesh_cut",
    )
    assert trial["status"] == "COUNTEREXAMPLE"
    with pytest.raises(ValueError, match="ports"):
        mesh_cut_proof.prove(original, replace(original, ports=(9, 8)), tmp_path / "wrong")


def test_physical_eight_slot_strip_requires_all_q_d_and_one_enable(tmp_path):
    sites = [(x, 2) for x in range(0, 48, 6)]
    gates = {9 + i: Gate((1 + i,)) for i in range(8)}
    gates[17] = Gate((1, 2))
    places = {}
    for i, (x, z) in enumerate(sites):
        p = x + 4, z, x + 4, z
        places[1 + i] = places[9 + i] = p
    places[17] = (24, 6, 24, 6)
    net = mc.Network(
        tuple(range(1, 9)), gates, tuple(gates),
        {n: 4 if n in gates else 0 for n in places}, places, tuple(range(0, 18, 2)),
    ).check()
    restored = mesh_cut_request.capture_sites(net, sites, 6)
    assert restored.capture == tuple((v, v + 8, 17) for v in net.free)
    assert mc.bound(restored)["capture_groups"] == 1
    assert mesh_cut_proof.prove(restored, restored, tmp_path / "q")["checked_bits"] == 17
    with pytest.raises(ValueError):
        mesh_cut_request.capture_sites(net, sites[:-1], 6)
    with pytest.raises(ValueError):
        mesh_cut_request.capture_sites(
            replace(net, positions={**places, 17: (30, 6, 30, 6)}), sites, 6,
        )


def test_anonymous_request_keeps_locked_poses_and_exact_tree_deltas():
    raw = (
        b"MESH 25 17 2 6 4 0 32 17\n"
        b"0 2 2 2 2\n0 18 2 18 2\n1 18 2 18 2\n1 2 2 2 2\n"
        b"2 2 2 2 2\n2 18 2 18 2\n0 2\n1 3\n2 4\n3 5\n"
        b"SHELVES 0 0 0 0\nMOBILE 2 2 3\n"
    )
    archive = mesh_cut_request.Archive.decode(raw)
    old = archive.net
    assert archive.encode(old)[0] == raw
    assert mc.Network.read(old.payload()) == old
    new, _ = mc.rewrite(old)
    priced, _ = mesh_cut_cost.select(old, new, protect=True)
    assert mc.bound(priced)["arcs"] == 2
    assert mesh_cut_request.Archive.decode(archive.encode(priced)[0]).net.ports == (3, 4)
    moved = replace(old, positions={**old.positions, 5: (8, 2, 8, 2)})
    with pytest.raises(ValueError, match="fixed landing"):
        archive.encode(moved)
