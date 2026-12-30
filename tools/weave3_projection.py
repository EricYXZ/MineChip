"""Check the signed zero-start projection carried by a cold build receipt."""

from __future__ import annotations

import hashlib
import json
import re


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def check_projection(signed, recipe, proof):
    """Bind both inductive miters to the physical miter without a local build."""
    bindings = signed.get("bindings", {})
    if not isinstance(bindings, dict):
        raise ValueError("invalid signed artifact table")
    if "phase" not in signed and not any(k.startswith("phase/") for k in bindings):
        return
    phase = signed.get("phase")
    if not isinstance(phase, dict):
        raise ValueError("missing signed phase projection")
    # phase_proof._save publishes these exact bytes, including the final LF.
    raw = (json.dumps(phase, ensure_ascii=False, indent=2) + "\n").encode()
    if hashlib.sha256(raw).hexdigest() != bindings.get("phase/binding.json"):
        raise ValueError("changed phase binding")
    initial = proof.get("initial_state", {})
    if not (phase.get("format") == "minechip/phase-binding-1"
            and isinstance(phase.get("top"), str) and phase["top"]
            and phase.get("top") == signed.get("top") == recipe.get("top") == proof.get("top")
            and phase.get("status") == proof.get("status") == "PROVED"
            and phase.get("start") == "all-zero Q" and recipe.get("power_on") is True
            and recipe.get("frontend") == "native"
            and recipe.get("proof_engine") == proof.get("proof_engine") == "redproof-native"
            and proof.get("scope") == "single_clock_induction"
            and isinstance(initial, dict) and all(type(v) is int and v == 0 for v in initial.values())
            and isinstance(phase.get("reset_partition"), str) and phase["reset_partition"]
            and type(phase.get("phases")) is int and type(phase.get("loop")) is int
            and 1 <= phase["loop"] < phase["phases"] <= 4096):
        raise ValueError("invalid zero-start phase contract")
    if not (all(type(phase.get(k)) is int for k in ("full_q", "projected_q", "inputs", "outputs"))
            and 0 < phase["projected_q"] <= phase["full_q"] and phase["inputs"] > 0
            and phase["outputs"] >= 0
            and phase["projected_q"] == proof.get("state_bits")
            and phase["inputs"] == proof.get("data_bits")
            and phase["outputs"] == proof.get("output_bits")
            and phase["projected_q"] + phase["outputs"] == proof.get("checked_bits")):
        raise ValueError("phase interface differs from physical proof")
    for stage, key in (("original", "full_q"), ("projection", "projected_q")):
        miter = phase.get(stage + "_proof")
        if not (isinstance(miter, dict) and miter.get("status") == "PROVED"
                and miter.get("bits") == phase[key] + phase["outputs"]
                and _digest(miter.get("miter"))
                and all(_digest(bindings.get(f"phase/{stage}/redproof.{suffix}"))
                        for suffix in ("json", "trace"))):
            raise ValueError(f"incomplete {stage} phase proof")
    for key, path in (("cover_sha256", "cover.json"), ("state_map_sha256", "state-map.json"),
                      ("projected_sha256", "projected.sv")):
        if not _digest(phase.get(key)) or phase[key] != bindings.get("phase/" + path):
            raise ValueError("changed phase artifact")
    if not (phase["projected_sha256"] == bindings.get("input.sv")
            == bindings.get("formal/rtl/gold.sv")):
        raise ValueError("physical proof detached from phase projection")
    sources = phase.get("sources")
    expected = {k: v for k, v in bindings.items() if k.startswith("phase/rtl/")}
    if not (isinstance(sources, list) and sources and len(sources) == len(expected)
            and all(isinstance(s, dict) and isinstance(s.get("name"), str)
                    and _digest(s.get("sha256")) for s in sources)
            and {"phase/rtl/" + s["name"]: s["sha256"] for s in sources} == expected):
        raise ValueError("missing or changed original phase sources")
