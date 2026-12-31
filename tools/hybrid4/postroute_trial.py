"""Validate a new mechanical phase of a previously selected cold implementation."""

from __future__ import annotations

from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import chip_cold, chip_identity, lab_io as io


def bind(folder, *, parent, source, variant, replay=False):
    """Do not attribute the new post-route product to the original cold command."""
    parent, source, variant = (Path(p) for p in (parent, source, variant))
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    identity = io.read(parent / "identity.json")
    checked = chip_identity.compare_packages(source, variant)
    after = chip_cold.project_summary(source)
    after_renamed = chip_cold.project_summary(variant)
    first = after["package"]
    second = after_renamed["package"]
    phase = first["phase"]
    require(identity["status"] == "PASS" and identity["mapping_size"] > 0
            and first["parent_signoff_sha256"] == identity["original_signoff"]
            and second["parent_signoff_sha256"] == identity["candidate_signoff"]
            and first["phase"] == second["phase"]
            and phase["after"] < phase["before"]
            and phase["after"] == first["finished"]["loaded_chunks"]
            and after["signoff"] == checked["original"]
            and after_renamed["signoff"] == checked["candidate"],
            "post-route product altered its parent or is not the same physical choice")
    result = dict(format="minechip/post-route-witness-1", status="PASS",
                  parent=digest(parent / "identity.json"), phase=phase, product=after,
                  identity=checked, assignments=identity["mapping_size"])
    return io.freeze(folder / "result.json", result, replay)
