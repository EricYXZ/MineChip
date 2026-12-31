"""Bind an independent, post-adoption CLI build to an earlier tested prototype.

A released snapshot and a later reproducibility experiment use different
publication timestamps. Both signatures stay visible. Compare the actual
layout, RTL, load commands, formal target, schedule and deployment metadata
under each signature. Never issue new test results for the later project.
"""

from __future__ import annotations

from copy import deepcopy
from math import isfinite
from pathlib import Path

from tools.weave3_micro.meter import digest, require
from . import chip_cold, chip_identity, lab_io as io

STATIC = (
    "input.sv", "process.json", "constraints.json", "program-rom.json", "lab.json",
    "states.json", "test.txt", "pin-map.json", "place.mcfunction", "vectors.json",
    "osc.json", "firmware/program.hex", "firmware/program.bin",
    "physical.json", "layout.json", "formal/redproof.trace", "firmware/socket/redproof.trace",
    "firmware/strength/redproof.trace", "firmware/socket/binding.json",
)


def _proof_profile(data, keys):
    """Separate runtime from the proof claim and retain every other field."""
    work = data.copy()
    elapsed = {k: work.pop(k) for k in keys}
    require(all(type(v) in (int, float) and isfinite(v) and v >= 0 for v in elapsed.values()),
            "invalid proof duration")
    return work, elapsed


def _proofs(project, sign):
    programs = deepcopy(sign["program_rom"])
    bound = sign["bindings"]
    signatures = {}
    clock = {}
    for file in ("formal/equivalence.json", "formal/redproof.json", "firmware/socket/redproof.json",
                 "firmware/strength/redproof.json"):
        require(digest(project / file) == bound[file], "replaced evidence before clock separation")
        keys = ("elapsed_ms", "solver_ms") if file == "formal/equivalence.json" else ("elapsed_ms",)
        normalized, clock[file] = _proof_profile(io.read(project / file), keys)
        signatures[file] = io.sha(normalized)
    proof = programs["strength"]
    require(proof == io.read(project / "firmware/strength/summary.json")
            and proof["hashes"]["redproof.json"] == bound["firmware/strength/redproof.json"]
            and proof["hashes"]["redproof.trace"] == bound["firmware/strength/redproof.trace"]
            and clock["formal/equivalence.json"]["solver_ms"]
            == clock["formal/redproof.json"]["elapsed_ms"], "unbound solver duration or trace")
    proof["hashes"]["redproof.json"] = signatures["firmware/strength/redproof.json"]
    return dict(targets=signatures, program=io.sha(programs)), clock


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
                ("timing", "formal", "hybrid_census", "die", "core",
                 "pads", "area", "dust", "samples_per_load")),
            "different proof, launch, timing or exposure")
    earlier, before_ms = _proofs(observed, original)
    repeated, after_ms = _proofs(fresh, selected)
    require(earlier == repeated, "different proof after separating elapsed time")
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
                deployed=io.sha(fixed), proofs=earlier, installed_runtime_ms=before_ms,
                fresh_runtime_ms=after_ms, identical_signature=left["signoff"] == right["signoff"])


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
