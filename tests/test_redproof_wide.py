"""Wide read-port equivalence must still produce ordinary resolution proofs."""

from __future__ import annotations

import pytest

from rededa import redproof
from rededa.gold import Reference


def _decoder(width, *, defect=None):
    """Binary reference reductions vs. a flat, one-hot redstone read port."""
    bits = (width - 1).bit_length()
    inputs = {f"a[{bit}]": bit + 1 for bit in range(bits)}
    inputs.update({f"d[{row}]": bits + row + 1 for row in range(width)})
    nodes = {key: ("IN", []) for key in inputs.values()}
    gates = []

    def reference(op, *args):
        key = len(inputs) + len(gates) + 1
        gates.append((key, op, args))
        return key

    def physical(op, args):
        key = len(nodes) + 1
        nodes[key] = (op, args)
        return key

    addr = list(range(1, bits + 1))
    inverted = [reference("NOT", bit) for bit in addr]
    selected = []
    result = None
    for row in range(width):
        mask = [bit if row >> i & 1 else -bit for i, bit in enumerate(addr)]
        reference_mask = [bit if bit > 0 else inverted[-bit - 1] for bit in mask]
        active = reference_mask[0]
        for bit in reference_mask[1:]:
            active = reference("AND", active, bit)
        term = reference("AND", active, inputs[f"d[{row}]"])
        result = term if result is None else reference("OR", result, term)
        source = row - 1 if row == defect else row
        select = physical("AND", mask)
        selected.append(physical("AND", [select, inputs[f"d[{source}]"]]))
    gold = Reference(inputs, {"y": result}, {}, {}, None, gates, "", "fixture", {})
    return gold, {"inputs": inputs, "outputs": {"y": physical("OR", selected)}, "nodes": nodes}


def test_sparse_decoder_closes_by_checked_cut_lemmas(tmp_path, monkeypatch):
    gold, physical = _decoder(256)

    # A performance assertion that does not depend on machine speed. The
    # ordinary whole-cone search must not be needed for this read port.
    def unexpected(*args, **kwargs):
        pytest.fail("fell back to whole-cone search for a 256-way read")

    monkeypatch.setattr(redproof, "Prover", unexpected)
    result = redproof.prove(gold, physical, tmp_path, lemmas=True)
    assert result["status"] == "PROVED" and result["resolution_steps"] > 0
    monkeypatch.setattr(redproof, "CutProver", unexpected)
    assert redproof.replay(gold, physical, tmp_path) == result


def test_flat_read_preserves_binding_and_older_direct_evidence(tmp_path, monkeypatch):
    gold, physical = _decoder(128)
    old = redproof.prove(gold, physical, tmp_path / "plain", lemmas=False)
    new = redproof.prove(gold, physical, tmp_path / "cuts", lemmas=True)
    assert old["status"] == new["status"] == "PROVED"
    for key in ("miter_sha256", "reference_sha256", "physical_graph_sha256", "solver", "format"):
        assert old[key] == new[key]

    def unexpected(*args, **kwargs):
        pytest.fail("replay cannot depend on the candidate sampling policy")

    monkeypatch.setattr(redproof._Circuit, "candidates", unexpected)
    assert redproof.replay(gold, physical, tmp_path / "plain") == old
    assert redproof.replay(gold, physical, tmp_path / "cuts") == new


def test_read_error_in_upper_half_returns_a_real_witness(tmp_path):
    gold, physical = _decoder(256, defect=197)
    result = redproof.prove(gold, physical, tmp_path, lemmas=True)
    assert result["status"] == "COUNTEREXAMPLE", result
    pins = result["counterexample"]["inputs"]
    assert sum(pins[f"a[{bit}]"] << bit for bit in range(8)) == 197
    assert pins["d[196]"] != pins["d[197]"]
    assert redproof.replay(gold, physical, tmp_path) == result
