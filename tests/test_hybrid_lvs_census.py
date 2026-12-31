"""Keep Boolean proof expansion separate from physical forwarding counts."""

import pytest

from rededa.verify import lvs
from test_hybrid_lvs_package import demo, io_package
from test_hybrid_lvs_rom import _tile


def test_mixed_census_reconciles_physical_sites_and_proof_expansion():
    from collections import Counter
    from rededa.verify import hybrid_census

    layout, _ = _tile(9)
    e = lvs.Extractor(layout)
    physical = e.extract()
    data = hybrid_census.audit(e, physical)
    assert data == hybrid_census.inspect(layout)
    active = data["physical"]
    original = Counter(op for op, _ in physical.graph["nodes"].values())
    assert data["expanded_graph"]["classes"] == dict(original)
    assert data["expanded_graph"]["forwarding"] == original["BUF"] + original["NOT"]
    assert data["strength_expansion"]["nodes"] > len(e.hybrid_rom.devices)
    assert data["without_strength_expansion"]["nodes"] + data["strength_expansion"]["nodes"] == sum(
        original.values()
    )
    assert active["nodes"] == len(physical.ids)
    assert active["binary"]["nodes"] + active["strength"]["nodes"] == len(physical.ids)
    assert active["nodes"] + sum(data["outside_data_graph"].values()) == len(e.b)
    assert active["strength"]["classes"]["PROGRAM_REFERENCE"] == 2 * 4 * 2
    assert active["strength"]["classes"]["MAX_RESTORE"] == 4 * 2
    assert active["including_max_restore"] == active["forwarding"] + 4 * 2
    assert active["strength"]["classes"]["QUANTIZE"] == 7 * 2
    assert active["strength"]["forwarding"] == active["strength"]["classes"]["BUF4"]
    # Program changes may turn constant gates into larger proof expansions.
    # No physical arithmetic or transfer function moved.
    other, _ = _tile(9, 4, (0,) * 4)
    second = hybrid_census.inspect(other)
    assert second["physical"]["strength"] == active["strength"]
    assert second["strength_expansion"]["classes"] != data["strength_expansion"]["classes"]
    with pytest.raises(ValueError):
        hybrid_census.audit(lvs.Extractor(layout), physical)


def test_binary_census_and_instrumented_pad_transport_are_separate():
    from rededa.verify.hybrid_census import inspect

    bare = demo()
    board = io_package.package(bare)
    a, b = map(inspect, (bare, board))
    for row in (a, b):
        assert row["expanded_graph"] == row["without_strength_expansion"]
        assert row["strength_expansion"]["nodes"] == row["physical"]["strength"]["nodes"] == 0
        assert row["physical"]["strength"]["fraction"] is None
        assert sum(row["materials"].values()) == row["blocks"]
    assert b["physical"]["classes"]["EDGE_RECEIVER"] == 1
    assert b["outside_data_graph"]["deepslate_brick_wall"] > 0
    assert a["physical"]["classes"]["NOT"] == 3
    assert a["physical"]["classes"]["BUF"] == 2
