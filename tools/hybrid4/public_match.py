"""Bind an independent, post-adoption CLI build to an earlier tested prototype.

A released snapshot and a later reproducibility experiment use different
publication timestamps. Both signatures stay visible. Compare the actual
layout, RTL, load commands, formal target, schedule and deployment metadata
under each signature. Never issue new test results for the later project.
"""

from __future__ import annotations

from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import chip_cold, chip_identity, lab_io as io

STATIC = (
    "input.sv", "process.json", "constraints.json", "program-rom.json", "lab.json",
    "states.json", "test.txt", "pin-map.json", "place.mcfunction", "vectors.json",
    "osc.json", "firmware/program.hex", "firmware/program.bin",
)


def _part(fresh, observed):
    original = io.read(observed / "signoff.json")
    selected = io.read(fresh / "signoff.json")
    left = chip_cold.project_summary(fresh)
    right = chip_cold.project_summary(observed)
    require(chip_identity._geometry(fresh) == chip_identity._geometry(observed),
            "an installed state differs from the fresh physical implementation")
    require(all(left[k] == right[k] for k in
                ("top", "blocks", "size", "volume", "checked", "rtl", "delay_rt",
                 "period_gt", "pins", "heights", "physical")),
            "distinct graph or implementation")
    require(all(original.get(k) == selected.get(k) for k in
                ("timing", "formal", "hybrid_census", "program_rom", "die", "core",
                 "pads", "area", "dust", "samples_per_load")),
            "different proof, launch, timing or exposure")
    fixed = {k: original["bindings"].get(k) for k in STATIC}
    require(fixed == {k: selected["bindings"].get(k) for k in STATIC}
            and all(fixed[k] for k in ("process.json", "place.mcfunction", "test.txt", "pin-map.json")),
            "different launch, stimulus or deployment contract")
    if "package" in left or "package" in right:
        require(all(left["package"].get(k) == right["package"].get(k)
                    for k in ("audit", "bare", "finished", "functional_blocks", "frame_blocks",
                              "phase", "service_window")), "changed assembly witness")
        require(io.read(fresh / "layout.json")["io_package"]["frame"]
                == io.read(observed / "layout.json")["io_package"]["frame"], "moved frame")
    return dict(fresh=left["signoff"], installed=right["signoff"],
                blocks=left["blocks"], graph=left["physical"], placement=fixed["place.mcfunction"],
                deployed=io.sha(fixed), identical_signature=left["signoff"] == right["signoff"])


def bind(folder, *, cold, rename, bare, package, replay=False):
    folder = Path(folder)
    cold, rename, bare, package = map(Path, (cold, rename, bare, package))
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    record = io.read(cold / "compile.json")
    chosen = io.read(cold / "selection.json")
    project = chip_cold.compile_case(cold, chosen["design"]["index"], hash_seed=chosen["hash_seed"],
                                     attempts=chosen["attempts"], replay=True)
    variant = io.read(rename / "identity.json")
    require(variant["status"] == "PASS" and variant["seed"] is not None
            and variant["mapping_size"] > 0 and not variant["differences"]
            and record["bare"]["signoff"] == variant["original_signoff"]
            and record["packaged"]["signoff"] == variant["packaged"]["original"],
            "identity is not bound to both default products")
    result = dict(
        format="minechip/integrated-cli-1", status="PASS",
        compile=digest(cold / "compile.json"), identity=digest(rename / "identity.json"),
        bare=_part(project, bare), packaged=_part(project / "packaged", package),
    )
    return io.freeze(folder / "result.json", result, replay)
