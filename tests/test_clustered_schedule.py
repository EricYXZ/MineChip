"""Checks on both the production hierarchy and independent routing contracts."""

import json
from types import SimpleNamespace

import pytest

from examples.picorv32 import build, firmware, simulate
from rededa import negotiated
from rededa.pnr import chunk_fit, clustered, near_rom, terrace
from rededa.synth import storage_cut


def test_same_rtl_and_switches_in_clustered_project():
    p = json.loads(build.project(clustered=True))
    ref = json.loads(build.project(compact=True))
    assert p == json.loads((firmware.HERE / "pico_board_clustered.minechip").read_bytes())
    assert p["sources"] == ref["sources"] and p["bundle"] == ref["bundle"]
    assert p["options"]["--objective"] == "wallclock"
    assert p["options"]["--schedule"] == "clustered"
    assert p["options"]["--bare"] == "true" and "--lamp-panel" not in p["options"]
    assert tuple(map(int, p["options"]["--grid"].split("x"))) == build.CLUSTERED_GRID
    assert int(p["options"]["--max-peak-per-gt"]) > 0


@pytest.mark.parametrize("cover", storage_cut.CLUSTER_COVERS)
def test_cluster_boundaries_and_private_heights(cover):
    original = simulate.graph()
    g = near_rom.open_design(original, firmware.sources(), firmware.TOP, adder="auto")
    cut = storage_cut.split(g, toggles=cover != "compact")
    c = storage_cut.map_partition(cut, cover=cover)
    plan = clustered.schedule(c)
    routed = negotiated.prepare_plan(plan, 1, "4x6")
    report = c.cluster_report
    assert len(c.state) + len(cut.toggles) + sum(
        len(b.rows) * b.width for b in cut.banks
    ) == len(original.state_bits)
    assert len(set(routed.end(n) for n in c.state)) >= 3
    assert len(report["groups"]) >= 4
    assert report["internal_edges"] > 0.8 * report["gate_edges"]
    assert report["saved_landing_stages"] > 0
    assert all(routed.end(k) == group["height"] + 2
               for group in report["groups"]
               for k, owner in c.clusters.items() if owner == group["name"])
    for k, d in c.next.items():
        landing = routed.end(k)
        assert d in routed.rows[landing]
        assert all(d not in row for row in routed.rows[landing + 1:])
    assert len(clustered.clearances(routed)) >= 2


def test_two_buried_shelves_only_block_their_own_crossings():
    p = SimpleNamespace(
        plan=SimpleNamespace(returns={"start": 6, "middle": 12}),
        sites={"start": (4, 6), "middle": (14, 16)},
        keys=[(6, 18), (12, 19), (1, 20)],
        sinks={(6, 18): [(7, 21)], (12, 19): [(13, 22)]},
    )
    vias = terrace.crossings(p)
    assert len(vias) == 2
    assert (2, 3) in vias[(6, 18), (7, 21)]
    assert (2, 3) not in vias[(12, 19), (13, 22)]
    assert (7, 8) in vias[(12, 19), (13, 22)]
    p.guard_caps = True
    assert (6, 3) in terrace.keepouts(p)[6]


def test_loaded_chunk_cost_accounts_for_negative_phase_and_edge_overflow():
    a = {(0, 63, -16), (15, 63, -1), (6, 241, -6)}
    assert chunk_fit.loaded(a, [], deck=False) == 1
    assert chunk_fit.loaded(a | {(16, 64, -2)}, [], deck=False) == 2
    assert chunk_fit.steps((160, 151, 28)) < chunk_fit.steps((161, 151, 28))
    assert chunk_fit.steps((157, 151, 28)) < chunk_fit.steps((157, 152, 28))
