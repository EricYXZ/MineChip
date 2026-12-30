"""A projected cold proof retains its original machine and starting domain."""

import hashlib
import json
from pathlib import Path

import pytest

from tools.weave3_projection import check_projection


def _receipts():
    root = Path(__file__).resolve().parents[1] / "benchmarks/wallclock/picorv32/weave3/cold"
    for path in sorted(root.glob("*/signoff.json")):
        yield tuple(json.loads((path.parent / name).read_bytes())
                    for name in ("signoff.json", "recipe.json", "formal/equivalence.json"))


def _projected():
    return next(row for row in _receipts() if "phase" in row[0])


def test_signed_cold_receipts_cover_both_projected_and_plain_designs():
    found = set()
    for signed, recipe, proof in _receipts():
        found.add("phase" in signed)
        check_projection(signed, recipe, proof)
    assert found == {False, True}


def test_deleting_a_projection_or_its_bound_artifacts_fails_closed():
    signed, recipe, proof = _projected()
    phase = signed.pop("phase")
    with pytest.raises(ValueError, match="missing signed phase"):
        check_projection(signed, recipe, proof)
    signed["phase"] = phase
    for key in (k for k in list(signed["bindings"]) if k.startswith("phase/")):
        value = signed["bindings"].pop(key)
        with pytest.raises(ValueError):
            check_projection(signed, recipe, proof)
        signed["bindings"][key] = value


@pytest.mark.parametrize("path", [
    "start", "loop", "full_q", "projected_q", "original_proof.bits", "projection_proof.bits",
    "original_proof.status", "projection_proof.status", "projected_sha256", "cover_sha256",
])
def test_even_a_rebound_phase_must_agree_with_both_miters(path):
    signed, recipe, proof = _projected()
    phase = signed["phase"]
    obj = phase
    *parts, field = path.split(".")
    for name in parts:
        obj = obj[name]
    obj[field] = 0 if isinstance(obj[field], int) else "different"
    with pytest.raises(ValueError, match="changed phase binding"):
        check_projection(signed, recipe, proof)
    raw = (json.dumps(phase, ensure_ascii=False, indent=2) + "\n").encode()
    signed["bindings"]["phase/binding.json"] = hashlib.sha256(raw).hexdigest()
    with pytest.raises(ValueError):
        check_projection(signed, recipe, proof)


def test_zero_start_and_projected_output_width_cannot_be_dropped():
    signed, recipe, proof = _projected()
    with pytest.raises(ValueError, match="zero-start"):
        check_projection(signed, dict(recipe, power_on=False), proof)
    with pytest.raises(ValueError, match="zero-start"):
        check_projection(signed, recipe, dict(proof, initial_state={"q": 1}))
    with pytest.raises(ValueError, match="interface"):
        check_projection(signed, recipe, dict(proof, output_bits=proof["output_bits"] + 1))
    signed["bindings"]["formal/rtl/gold.sv"] = "0" * 64
    with pytest.raises(ValueError, match="detached"):
        check_projection(signed, recipe, proof)
