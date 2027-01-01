"""Reproduce the proof and commissioning screens before any array measurement.

The new lab assemblies are not part of the default die. A physical cut
proof is kept distinct from a placed circuit and from timed admission.
"""

from __future__ import annotations

from tools.weave3_micro.meter import digest, require
from . import lab_io as io

NAMES = {
    "arithmetic-boundary": "result.json",
    "arithmetic-footprint": "result.json",
    "arithmetic-junctions": "result.json",
    "combined-boundary": "result.json",
    "combined-timeout": "failed.json",
    "rim-escape": "result.json",
    "switch-turn": "result.json",
    "storage-boundary": "result.json",
    "array-gate": "result.json",
    "array-obligations": "result.json",
    "array-margin": "result.json",
    "array-receipt-failure": "failed.json",
    "center-screen": "result.json",
    "center-observation": "result.json",
}


def _gate(row):
    verdict = row["verdict"]
    require(row["format"] == "minechip/array-gate-portable-1"
            and row["admission"] == "DEFER" and row["files"] > 0
            and verdict in {"FAILED", "REJECT", "DEFER", "REDESIGN", "PASS"}
            and row["scored"] is (verdict in {"PASS", "REDESIGN"}),
            "unverified array gate or promotion of a diagnostic run")
    if row["scored"]:
        orders = [g["order"] for g in row["crossover"] if g["status"] == "VALID"]
        require(orders == ["ABBA", "BAAB"] and not row["failed_prefixes"]
                and all(g["attempted"] == 4 and g["status"] in ("VALID", "INVALID")
                        for g in row["crossover"]), "incomplete bidirectional array measurement")
        for side in "AB":
            attempts = [r for r in row["cold"] if r["id"].startswith("cold-" + side + "-")]
            require(attempts and attempts[-1]["complete"] == 4 and not attempts[-1]["failure"]
                    and attempts[-1]["status"] == "CLOSED"
                    and all(r["status"] == "INVALID" for r in attempts[:-1]),
                    "array gate discarded a closure or omitted a reload")
    return verdict


def _storage(row):
    require(row["format"] == "minechip/open-storage-boundary-1" and row["verdict"] == "DEFER"
            and row["status"] in {"CUT_PROVED", "INCOMPATIBLE", "NO_COMPATIBLE_CUT"}
            and all(row[k] is False for k in ("production", "routed", "java"))
            and set(row["faults"]) == {"byte", "hole", "masked"}
            and all(v["status"] == "REJECT" for v in row["faults"].values()),
            "missing open storage assumptions or negative controls")
    if row["status"] == "CUT_PROVED":
        checks = row["checks"]
        require(row["replaced_state_bits"] == 4 * row["four_bit_sites"] > 0
                and row["replaced_state_bits"] + row["unchanged_state_bits"] == row["state_bits"]
                and checks["source"]["status"] == "PROVED" and checks["original"] == row["architectural_goals"]
                and checks["additional"] >= 4 * row["replaced_state_bits"]
                and set(checks["sides"]) == {"A", "B"}, "uncovered storage contact")
        for side in checks["sides"].values():
            direct = row["method"] == "compositional-and-direct"
            require(("direct" in side) == direct and all(side[k]["status"] == "PROVED"
                    and side[k]["checked"] == checks["checked"] for k in
                    (("composed", "direct") if direct else ("composed",))),
                    "unproved array or missing joint certificate")
    return "DEFER"


def grade(mode, row):
    if mode == "array-gate":
        return _gate(row)
    require(mode in NAMES and row["scored"] is False, "not a separately scored trial")
    if mode == "storage-boundary":
        return _storage(row)
    if mode == "switch-turn":
        revision = row["revised"]
        changes = revision["delta"]
        require(row["format"] == "minechip/paired-wall-review-1" and row["verdict"] == "DEFER"
                and row["status"] == "SCREENED" and row["java"] is False
                and row["terminal_failures"] == ["lever-open"]
                and revision["contacts"] == revision["earlier"] + revision["unchanged"]
                and revision["metrics"]["frame_only_sections"] == 0 and changes["active"] < 0
                and changes["crossings"] <= 0 and changes["blocks"] < changes["frame"]
                and row["socket"] > row["closed"] > 0 and row["strength"] > 0,
                "invalid functional reduction or missing rejected service aperture")
        return "SCREENED"
    if mode == "rim-escape":
        require(row["format"] in {f"minechip/rim-escape-screen-{i}" for i in (1, 2, 3)}
                and row["java"] == "NOT_RUN" and row["reference"] == "PHYSICAL_PASS"
                and ((row["status"] == row["candidate"] == "REJECT") or
                     (row["candidate"] == "PHYSICAL_PASS" and row["status"] == "NO_FUNCTIONAL_REDUCTION"
                      and row["earlier"] == row["substitutions"] == 0
                      and not any(row["delta"].values()))), "unconfirmed output escape result")
        return "REJECT" if row["status"] == "REJECT" else "SCREENED"
    if mode == "arithmetic-junctions":
        timing = row["timing"]
        require(row["format"] == "minechip/arithmetic-junctions-1" and row["status"] == "ANALYSIS"
                and row["routed"] is False and row["verdict"] == "DEFER" and timing["target_gt"] == 700
                and timing["minimum_gt"] >= timing["feedback_free_floor_gt"] > 0,
                "wrong clock limit or physical arithmetic promotion")
        return "ANALYSIS"
    if mode == "combined-timeout":
        require(row["format"] == "minechip/combined-physical-boundary-1" and row["status"] == "FAILED"
                and row["verdict"] == "DEFER" and row["reason"].startswith("direct: UNKNOWN TimeoutError")
                and all(f in row["files"] for f in ("direct/redproof.json", "cross/redproof.trace",
                        "inverted-receiver/counterexample.json")), "lost joint proof timeout or controls")
        return "FAILED"
    if mode == "combined-boundary":
        checks = row["checks"]
        require(row["format"] == "minechip/combined-physical-boundary-1" and row["status"] == "CUT_PROVED"
                and row["verdict"] == "DEFER" and all(row[k] is False for k in ("production", "java", "routed"))
                and checks["direct"]["status"] == checks["following"]["status"] == "PROVED"
                and checks["direct"]["checked"] == row["checked"] > row["original"]
                and checks["direct"]["free"] == row["free"]
                and checks["fault"]["status"] == "COUNTEREXAMPLE" and checks["fault_edge"] == 1
                and set(checks["fault"]["mismatches"]) == {"following_result", "following_operand"}
                and row["local_goals"] >= row["distinct_local_pairs"] > 0 and row["width"] == row["splices"],
                "lost an open memory or arithmetic obligation, clock or interconnect fault")
        return "DEFER"
    if mode == "arithmetic-footprint":
        require(row["format"] == "minechip/arithmetic-footprint-1" and row["verdict"] == "DEFER"
                and all(row[k] is False for k in ("production", "routed", "java"))
                and row["status"] in ("PRICED", "NO_FIXED_BOUNDARY")
                and sum(row["consumer_counts"].values()) == row["consumer_total"]
                and len(row["matched"]["bits"]) == row["literal_width"] == row["donor"]["width"]
                and row["grades"] and all(not v["obstacles"] or v["free_donor_saving_ceiling"] is None
                    for v in row["grades"].values()), "unverified arithmetic material saving")
        return "DEFER"
    if mode == "arithmetic-boundary":
        proofs = row["proofs"]
        require(row["format"] == "minechip/physical-addsub-cut-1"
                and row["status"] == "CUT_PROVED" and row["verdict"] == "DEFER"
                and all(row[k] is False for k in ("production", "routed", "java"))
                and all(proofs[k]["status"] == "PROVED" for k in ("original", "physical", "shell"))
                and all(proofs[k]["status"] == "COUNTEREXAMPLE" for k in
                        ("inverted-splice", "retained-branch", "masked-raw", "masked-complement"))
                and proofs["omitted-input"]["status"] == "PROVED"
                and proofs["omitted-input"]["checked"] + 1 == proofs["physical"]["checked"]
                and row["joint_goals"] > row["original_goals"] + row["original_m1_goals"]
                and row["physical_mask_input_bits"] == 4 * row["scope_counts"]["result_bits"]
                and (("direct" in proofs) == (row["method"] == "compositional-and-direct")),
                "unbound arithmetic substitution or missing masked control")
        if "direct" in proofs:
            require(proofs["direct"]["status"] == "PROVED"
                    and proofs["direct"]["checked"] == row["joint_goals"],
                    "no unpartitioned arithmetic certificate")
        return "DEFER"
    if mode == "array-obligations":
        require(row["format"] == "minechip/array-obligations-1" and row["lvs"] == "PASS"
                and row["status"] == "PROVED" and set(row["sides"]) == {"A", "B"}
                and row["free_state_bits"] == row["depth"] * row["width"] > 0
                and row["checked_bits"] == sum(s["checked_bits"] for s in row["sides"].values())
                and all(s["negative"] and s["negative"]["status"] == "COUNTEREXAMPLE"
                        and s["negative"]["public"]["status"] == s["status"] == "PROVED"
                        and s["lvs"] == "PASS" and s["free_state_bits"] == row["free_state_bits"]
                        for s in row["sides"].values()), "missing independent array-mask rejection")
        return "PROVED"
    if mode in ("array-margin", "array-receipt-failure"):
        require(row["format"] == "minechip/array-qualification-screen-1"
                and row["admission"] == "DEFER", "incorrect electrical analysis")
        if mode == "array-receipt-failure":
            require(row["status"] == "FAILED" and row["kind"] == "KeyError"
                    and row["reason"] == "'header_sha256'", "lost earlier manifest error")
            return "FAILED"
        verdict = row["verdict"]
        veto = verdict["electrical_veto"]
        require(row["status"] == verdict["status"] == ("REDESIGN" if veto else "DEFER")
                and verdict["allow_later_qualification"] is not veto
                and not row["measured_wall_time_comparison"]
                and not row["cold_loads"] and not row["abba_groups"],
                "the latency screen is not a crossover result")
        return row["status"]
    if mode == "center-screen":
        require(row["format"] == "minechip/central-collector-screen-1"
                and row["admission"] == "DEFER" and row["status"] == "SCREENED"
                and not row["java"] and row["fewer_blocks"] and row["checked_bits"] > 0
                and len(row["wave_audits"]) == 2, "unverified electrical redesign")
    else:
        take = row["take"]
        require(row["format"] == "minechip/central-collector-observation-1"
                and row["admission"] == "DEFER" and row["status"] == take["status"] == "PASS"
                and all(not take["physical"][k] for k in ("extra", "missing", "wrong", "sub_gt"))
                and take["physical"]["frames"] == take["ticks"] + 1, "incomplete commissioning")
    return "SCREENED"


def replay(mode, folder, record, dependency, row):
    if mode == "array-gate":
        from . import array_gate_portable
        value = array_gate_portable.replay(dependency("source"), folder / "inventory.json",
                                           expected_sha256=row["index_sha256"])
    elif mode == "rim-escape":
        from . import rim_escape
        value = rim_escape.run(folder, replay=True)
    elif mode == "switch-turn":
        from . import turn_review
        value = turn_review.run(dependency("source"), dependency("offers"),
                                dependency("sample"), folder, replay=True)
    elif mode == "arithmetic-junctions":
        from . import arithmetic_footprint_junctions
        value = arithmetic_footprint_junctions.run(dependency("source"), dependency("material"),
                                                   folder, replay=True)
    elif mode == "combined-boundary":
        from . import combined_boundary
        previous = dependency("previous")
        combined_boundary.check_failure(previous)
        failed = io.read(previous / "direct/redproof.json")
        current = io.read(folder / "direct/redproof.json")
        require(failed["status"] == "UNKNOWN" and current["status"] == "PROVED" and
                all(failed[k] == current[k] for k in ("checked_bits", "symbolic_variables",
                    "physical_graph_sha256", "reference_sha256", "miter_sha256")) and
                all(digest(previous / name) == digest(folder / name) for name in (
                    "header.json", "mapping.json", "discovery.json", "crossing.json", "transfers.json")),
                "the later proof changed the timed-out problem")
        value = combined_boundary.run(dependency("source"), dependency("m1"), dependency("file_pair"),
                                      dependency("byte_pair"), dependency("arithmetic"), dependency("storage"),
                                      folder, replay=True, timeout_ms=1_200_000)
    elif mode == "combined-timeout":
        from . import combined_boundary
        value = combined_boundary.check_failure(folder)
        require(io.read(folder / "direct/redproof.json")["status"] == "UNKNOWN",
                "a timeout is not a completed proof")
    elif mode == "storage-boundary":
        from . import storage_boundary
        value = storage_boundary.run(dependency("source"), dependency("file_pair"),
                                     dependency("byte_pair"), folder, replay=True, timeout_ms=1_200_000)
    elif mode == "arithmetic-footprint":
        from . import arithmetic_footprint
        value = arithmetic_footprint.run(dependency("source"), dependency("m1"),
                                         dependency("arithmetic"), folder, replay=True, timeout_ms=480_000)
    elif mode == "arithmetic-boundary":
        from . import arithmetic_boundary
        value = arithmetic_boundary.run(dependency("source"), dependency("m1"), folder,
                                        replay=True, timeout_ms=480_000)
    elif mode == "array-obligations":
        from . import array_obligations
        value = array_obligations.replay(folder, expected_sha256=record["inventory"])
    elif mode == "array-margin":
        from . import array_qualification
        value = array_qualification.run(folder, replay=True)
    elif mode == "array-receipt-failure":
        from . import byte_rf_observe
        data = io.read(folder / "inputs.json")
        require(digest(folder / "inputs.json") == row["manifest"] and data["kind"] == "file"
                and data["files"] == byte_rf_observe._files(folder / "inputs")
                and not (folder / "result.json").exists(), "changed failed inputs")
        original = io.read(folder / "inputs/voltage/B/result.json")
        require(original["plan_sha256"] == digest(folder / "inputs/voltage/plan.json")
                and "header_sha256" not in original, "a different historical receipt was substituted")
        return
    elif mode == "center-screen":
        from . import array_qualification_candidate
        value = array_qualification_candidate.run(folder, replay=True)
    else:
        from . import array_qualification_observe
        center = dependency("source")
        require(folder.resolve() == (center / "observation").resolve()
                and digest(center / "result.json") == record["previous"],
                "observation belongs to a different collector")
        value = array_qualification_observe.run(center, replay=True)
    require(value == row, "independent boundary replay changed its verdict")
