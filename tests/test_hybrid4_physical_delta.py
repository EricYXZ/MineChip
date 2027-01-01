"""Disjoint material and operation views of the same comparison."""

from copy import deepcopy

import pytest

from tools.hybrid4 import physical_delta as cost


def _lane(groups, forwarding):
    n = sum(groups.values())
    return dict(classes=groups, nodes=n, forwarding=forwarding,
                fraction=(forwarding / n if n else None))


def _observed():
    binary = _lane(dict(BUF=3, NOT=2, NOR=1), 5)
    strength = _lane(dict(BUF4=1, MAX_RESTORE=1), 1)
    actual = _lane(dict(binary["classes"], **strength["classes"]), 6)
    actual.update(binary=binary, strength=strength, materials={"repeater": 3, "comparator": 2,
                                                              "redstone_torch": 3})
    expanded = _lane(dict(BUF=6, NOT=42, OR=12), 48)
    census = dict(format="minechip/hybrid-census-1", physical=actual, expanded_graph=expanded,
                  materials={**actual["materials"], "glass": 2}, outside_data_graph={"glass": 2})
    return dict(blocks=10, census=census, operations=deepcopy(expanded["classes"]),
                formal_fraction=.8, forwarding_fraction=.75)


@pytest.mark.parametrize("target", [80, 85])
def test_deleting_a_unary_device_changes_both_numerator_and_denominator(target):
    with pytest.raises(ValueError, match="bad forwarding"):
        cost._gap(dict(nodes=2, forwarding=2), target)
    for n in range(2, 120):
        for keep in range(1, n+1):
            relay = n - keep
            gap = cost._gap(dict(nodes=n, forwarding=relay), target)
            delta = gap["remove_at_least"]
            assert 100*(relay-delta) <= target*(n-delta)
            assert delta == 0 or 100*(relay-delta+1) > target*(n-delta+1)


def test_neither_a_boolean_expansion_nor_a_multidriver_restore_counts_as_a_wire():
    from tools.hybrid4.review_book import _count_row

    data = _observed()
    census = cost._census(data)
    displayed = _count_row(data)
    assert displayed["split"] == [3, 2, 1]
    assert displayed["electrical"]["fraction"] == .75 and displayed["proof"]["fraction"] == .8
    assert displayed["remove"] == 0
    assert census["proof"]["nodes"] == 60 and census["electrical"]["nodes"] == 8
    assert census["electrical"]["forwarding"] == 6
    assert census["strength"]["forwarding"] == 1
    for change in ("proof", "restore", "materials", "bits", "drop"):
        row = deepcopy(data)
        physical = row["census"]["physical"]
        if change == "proof":
            row["formal_fraction"] = row["forwarding_fraction"]
        elif change == "restore":
            physical["strength"]["forwarding"] += 1
        elif change == "materials":
            row["census"]["outside_data_graph"]["glass"] -= 1
        elif change == "bits":
            physical["classes"]["BUF4"] -= 1
        else:
            del row["operations"]["OR"]
        with pytest.raises(ValueError):
            cost._census(row)


def test_count_chunks_at_negative_coordinates_and_reject_coincident_devices():
    rows = [[-1, -2, 0, "repeater[facing=north]", "unused", "z"],
            [0, -1, 0, "redstone_torch", None, "join"],
            [0, -2, 0, "minecraft:glass", None, "join"]]
    result = cost._classify(iter(rows))
    assert result["blocks"] == 3 and result["size"] == [2, 2, 1]
    assert result["roles"] == {"z": 1, "join": 2}
    assert result["materials"] == {"glass": 1, "repeater": 1, "redstone_torch": 1}
    assert result["occupied_chunks"] == 2
    with pytest.raises(ValueError, match="repeated voxel"):
        cost._classify([*rows, rows[0]])
    with pytest.raises(ValueError, match="empty location"):
        cost._classify([[0, 0, 0, "air", "", "join"]])


def test_negative_terms_and_inert_frame_survive_reconciliation():
    raw = dict(blocks=100, frame=0, roles={"join": 90, "gate": 10},
               materials={"glass": 70, "repeater": 30}, mesh={"steps": 12}, timing={},
               electrical={"nodes": 30, "forwarding": 25})
    new = dict(raw, blocks=102, frame=8, roles={"join": 70, "gate": 24, "frame": 8},
               materials={"glass": 71, "comparator": 15, "repeater": 16})
    delta = cost._diff(raw, new)
    assert delta["blocks"] == 2 and delta["without_framework"] == -6
    assert delta["materials"]["repeater"] == -14 and delta["roles"]["join"] == -20
    new["roles"].pop("frame")
    with pytest.raises(ValueError, match="lost a change"):
        cost._diff(raw, new)
