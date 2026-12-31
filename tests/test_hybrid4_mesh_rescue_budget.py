"""The relay census uses actual bed coordinates, shelf spacing and orientation."""

import json

from tools.hybrid4 import mesh_rescue_budget as budget


def test_gate_placement_is_not_the_proof_primitive_count(tmp_path):
    book = {"mesh": {"format": "weave/mesh-2",
                     "paths": [[0, 17, 1, 41, 2, 0, 8, "eU"],
                               [0, 17, 1, 42, 2, 0, 8, "eUN"]]}}
    levels = [{"y": -4}, {"y": 4}]
    records = [
        [3, -4, 8, "repeater[delay=1,facing=west]", "A", "x"],
        [4, -4, 8, "repeater[delay=1,facing=west]", "A", "x"],
        [5, -3, 8, "redstone_torch", "B", "join"],
        [5, -1, 8, "redstone_torch", "C", "join"],
        [5, 1, 8, "redstone_torch", "D", "join"],
        [5, 2, 7, "repeater[delay=1,facing=south]", "E", "z"],
        [15, -4, 8, "repeater[delay=1,facing=west]", "F", "clock"],
    ]
    path = tmp_path / "layout.json"
    path.write_text(json.dumps(dict(stages=levels, blocks=records), indent=2), encoding="utf8")
    sites, result = budget.deck(book, list(budget.rows(path, "stages")))
    assert result["horizontal"] == 3 and result["vertical"] == 3
    assert result["extra_stack"] == 2 and result["shared"]["diode"] == 2
    assert result["unshared"] == {"torch": 2, "shelf": 4, "diode": 5}
    census = budget.inventory(budget.rows(path), sites.copy())
    assert not census["absent"] and not census["mismatch"]
    assert census["checked"] == {"diode": 3, "torch": 1, "shelf": 2}
    assert census["roles"]["clock"]["seam_contacts"] == 1
    records[0][3] = "repeater[delay=1,facing=east]"
    records.pop(2)
    wrong = budget.inventory(records, sites)
    assert wrong["absent"] == 1 and wrong["mismatch"] == [[3, -4, 8, "repeater", "west"]]
