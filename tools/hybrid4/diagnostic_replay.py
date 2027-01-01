"""Offline checks that distinguish physical screens from timed qualifications."""

from __future__ import annotations

from tools.weave3_micro.meter import digest, require
from . import boundary_replay, lab_io as io


NAMES = {
    **boundary_replay.NAMES,
    "interior-pad": "result.json",
    "measured-paths": "result.json",
    "physical-delta": "result.json",
    "run-budget": "result.json",
    "async-retiming": "result.json",
    "async-observation": "result.json",
    "async-interrupted": "failed.json",
    "identity-rejected": "result.json",
    "pad-phase": "result.json",
    "mux-coverage": "result.json",
    "nested-hold": "result.json",
    "rf-stream": "result.json",
    "rf-blind": "plan.json",
    "address-transfer": "transfer.json",
    "address-install": "summary.json",
    "address-orders": "result.json",
    "relay-budget": "budget.json",
    "mesh-rescue": "result.json",
    "mesh-radius": "result.json",
    "mesh-levels": "result.json",
    "mesh-cluster": "result.json",
    "mesh-collective": "result.json",
    "mesh-transaction": "result.json",
    "byte-interfaces": "result.json",
    "byte-observe": "result.json",
    "byte-interrupted": "failed.json",
    "byte-armed": "result.json",
    "byte-arm-failed": "failed.json",
    "byte-release": "result.json",
    "rf-topology": "result.json",
    "rf-dual": "result.json",
    "rf-negative": "result.json",
    "rf-quote": "result.json",
}


def grade(mode, row):
    if mode in boundary_replay.NAMES:
        return boundary_replay.grade(mode, row)
    if mode == "interior-pad":
        require(row["format"] == "minechip/interior-pad-refusal-1" and row["status"] == "REJECT"
                and row["hardware"] == "CLOSED" and row["scored"] is False
                and 0 < len(row["invalid"]) < row["pins"], "unverified interior pin refusal")
        return "REJECT"
    if mode == "measured-paths":
        require(row["format"] == "minechip/clock-path-study-1" and row["mode"] == "diagnostic-only"
                and row["budget"]["period_gt"] == 700
                and not row["actual"]["hold_violations"] and not row["actual"]["master_violations"]
                and row["actual"]["minimum_period_gt"] <= row["actual"]["fitted_period_gt"]
                and set(row["sha256"]) == {"signoff.json", "layout.json", "report.json"},
                "missing actual path proof or substituted electrical budget")
        return "SCREENED"
    if mode == "physical-delta":
        require(row["format"] == "minechip/hybrid-physical-delta-1" and row["base"] == io.BASE
                and row["status"] == "SCREENED" and row["scored"] is False
                and set(row["chips"]) == {"base", "bare", "package"}
                and set(row["deltas"]) == {"reference", "packaging", "finished"},
                "incomplete material comparison or substituted timing result")
        return "SCREENED"
    if mode == "run-budget":
        require(row["format"] == "minechip/hybrid-run-budget-1" and row["base"] == io.BASE
                and row["scored"] is False and row["scored_jvms"] == 24
                and row["invalid_jvms"] >= 0 and row["invalid_jvms"] % 4 == 0
                and set(row["comparisons"]) == {"reference", "packaging", "finished"},
                "incomplete Java counter reconstruction")
        return "SCREENED"
    if mode == "async-retiming":
        require(row["format"] == "minechip/async-retiming-screen-1" and row["java"] is False
                and row["status"] in {"SCREENED", "REJECT"} and row["kind"] in {"byte", "file"}
                and row["scored"] is False and row["admission"] == "DEFER",
                "incorrect asynchronous scope")
        seen = {(v["variant"], v["mode"], v["reverse"]): v["status"] for v in row["runs"]}
        expected = {(variant, scenario, reverse):
                    ("SCREENED" if variant == "candidate" and scenario != "staggered" else "REJECT")
                    for variant in ("original", "candidate")
                    for scenario in ("payload", "all_pairs", "staggered")
                    if scenario != "staggered" or variant == "candidate"
                    for reverse in (False, True)}
        require(len(row["runs"]) == len(seen) == 10 and set(seen) == set(expected)
                and (seen == expected) == (row["status"] == "SCREENED"),
                "missing retiming run or concealed staggered address failure")
        return row["status"]
    if mode in ("async-observation", "async-interrupted"):
        require(row["format"] == "minechip/async-read-observation-1" and row["scored"] is False
                and row["admission"] == "DEFER", "retiming check is not a speed trial")
        if mode == "async-interrupted":
            require(row["status"] == "FAILED" and "original" in row, "missing Java failure")
            return "FAILED"
        require(row["status"] == row["take"]["status"] and row["status"] in {"PASS", "REJECT", "INVALID"},
                "inconsistent retimed observation")
        if row["status"] == "PASS":
            control = row["take"]["physical"]["read_cone"]
            require(control["watched"] > 0 and not control["extra"] and not control["off_time"]
                    and not control["first"], "an internal transition was missed")
            return "SCREENED"
        return row["status"]
    if mode == "identity-rejected":
        require(row["format"] == "minechip/permutation-failure-1" and row["status"] == "FAILED"
                and row["recovered"] == "ELABORATED" and row["cold_claim"] is False
                and row["memories"] and row["negative"]["formal"] != row["negative"]["rewritten"],
                "scope correction cannot retroactively qualify a previous release")
        return "FAILED"
    if mode == "pad-phase":
        require(row["format"] == "minechip/pad-phase-witness-1" and row["status"] == "REPRODUCED"
                and row["installation_status"] == "FAILED" and row["release_qualified"] is False
                and row["current_audit"] == "PASS" and row["false_positives"] == 26
                and row["actual_negative_controls"] == 2, "wrong phase failure or retroactive admission")
        return "FAILED"
    if mode == "mux-coverage":
        bounds = row["lower"]
        require(row["format"] == "minechip/mux-islands-1" and row["status"] == "ANALYSIS"
                and row["baseline"] == io.BASE and row["production"] is False
                and 0 <= bounds["bare"] - bounds["catalogue_union"] == bounds["free_catalogue_floor"],
                "inconsistent fixed-interface material credit")
        return "ANALYSIS"
    if mode == "nested-hold":
        p = row["proof"]
        require(row["format"] == "minechip/paired-aperture-1" and row["status"] == "CUT_PROVED"
                and row["scored"] is row["production"] is False and row["verdict"] == "DEFER"
                and p["status"] == "PROVED" and p["total"] == p["original"] + p["exposed"]
                and p["exposed"] == 4 * row["full"]["switched"] > 0
                and p["proofs"]["positive"]["status"] == "PROVED"
                and all(p["proofs"][k]["status"] == "COUNTEREXAMPLE" for k in ("guard", "masked")),
                "not a qualified open-state logical cut")
        return "CUT_PROVED"
    if mode == "rf-stream":
        require(row["format"] == "minechip/offline-file-monitor-1" and row["hardware"] is False
                and row["scored"] is False and row["admission"] == "DEFER"
                and [(p["side"], p["reverse"]) for p in row["profiles"]]
                == [(s, r) for s in "BA" for r in (False, True)], "missing offline sensor control")
        return "ANALYSIS"
    if mode == "rf-blind":
        require(row["format"] == "minechip/native-file-observation-1" and row["base"] == io.BASE
                and row["game"] == "Java 26.4" and row["scored"] is False
                and row["admission"] == "DEFER" and set(row["bindings"]) == {"A", "B"},
                "the storage observation is not a scored comparison")
        return "DEFER"
    if mode == "address-orders":
        variants = {"base", "returns", "guarded"}
        orders = ("forward", "reverse")
        require(row["format"] == "minechip/address-install-crossover-1"
                and row["status"] in {"SCREENED", "REJECT"} and row["verdict"] == "DEFER"
                and set(row["cases"]) == variants and row["edges"] == 24 and row["states"] == 1779
                and set(row["measurements"]) == {v + "-" + d for v in variants for d in orders}
                and [item["order"] for item in row["differences"]] == list(orders),
                "incomplete or improperly promoted STEP comparison")
        return row["status"]
    if mode == "address-install":
        require(row["format"] == "minechip/address-install-screen-1"
                and (row["status"], row["verdict"]) in {("SCREENED", "DEFER"), ("REJECT", "REJECT")},
                "a static splice cannot earn game qualification")
        return row["verdict"]
    if mode == "address-transfer":
        require(row["format"] == "minechip/address-fast-transfer-1" and row["verdict"] == "DEFER"
                and row["fault"]["status"] == "REJECT" and row["status"] in {"SCREENED", "REJECT"},
                "no independent address transfer or negative control")
        return row["verdict"]
    if mode == "relay-budget":
        require(row["format"] == "minechip/physical-relay-budget-2" and row["matched"] is True
                and not row["mismatch"] and not row["absent"], "unmatched physical census")
        return "ANALYSIS"
    if mode == "mesh-rescue":
        require(row["format"] == "minechip/paired-local-mesh-1" and row["production"] is False
                and row["status"] in {"REJECT", "SCREENED"}, "local mesh is not a release")
        return row["status"]
    if mode == "mesh-radius":
        require(row["format"] == "minechip/bounded-displacement-1" and row["status"] == "ANALYSIS"
                and row["estimates"][0]["radius"] == 0, "missing fixed reference")
        return "ANALYSIS"
    if mode == "mesh-levels":
        require(row["format"] == "minechip/free-logic-placement-1" and row["status"] == "ANALYSIS"
                and row["original"] >= row["current_shelves"]["minimum"]
                >= row["zero_extra_clearance"]["minimum"], "invalid scope for displacement bounds")
        return "ANALYSIS"
    if mode == "mesh-cluster":
        require(row["format"] == "minechip/paired-cluster-routes-1" and row["production"] is False
                and row["status"] in {"REJECT", "SCREENED"}, "unqualified cluster revision")
        return row["status"]
    if mode == "mesh-collective":
        require(row["format"] == "minechip/collective-displacement-1" and row["scored"] is False
                and row["status"] in {"REJECT", "SCREENED", "ANALYSIS"}
                and (row["routing"] is None) == (row["status"] == "ANALYSIS"),
                "projected price is not a timed result")
        return row["status"]
    if mode == "mesh-transaction":
        require(row["format"] == "minechip/paired-transaction-1" and row["production"] is False
                and row["status"] in {"REJECT", "SCREENED"}
                and len(row["controls"]) >= 2, "missing cold control or invalid routing grade")
        return row["status"]
    if mode == "byte-interfaces":
        require(row["format"] == "minechip/byte-read-interfaces-1" and row["status"] == "DEFER"
                and row["java"] is False and row["scored"] is False, "unsupported read interface")
        return row["status"]
    if mode in ("byte-interrupted", "byte-arm-failed"):
        require("original" in row and "reason" in row, "missing original launch failure")
        return "FAILED"
    if mode in ("byte-observe", "byte-armed"):
        if mode == "byte-armed":
            require(row["format"] == "minechip/byte-observation-2" and row["side"] == "B"
                    and row["startup_sha256"], "missing independent reference-last startup")
        else:
            require(row["format"] == "minechip/byte-observation-1", "different observation format")
        require(row["scored"] is False
                and row["admission"] == "DEFER" and row["side"] in {"A", "B"}
                and row["status"] == row["take"]["status"]
                and row["status"] in {"PASS", "INVALID", "REJECT"}, "unscored observation required")
        return "SCREENED" if row["status"] == "PASS" else row["status"]
    if mode == "byte-release":
        require(row["format"] == "minechip/byte-lab-1" and row["base"] == io.BASE
                and row["game"] == "Java 26.4" and row["scored"] is False
                and row["status"] in {"REJECT", "DEFER", "READY"}, "incomplete array history")
        return "SCREENED" if row["status"] == "READY" else row["status"]
    if mode == "rf-topology":
        require(row["status"] == "DEFER" and row["scored"] is False and row["java"] is False
                and row["arrays"], "unsupported array placement admission")
        return "REJECT" if any(t.get("status") == "REJECT" for t in row["arrays"]) else "DEFER"
    if mode == "rf-dual":
        require(row["format"] == "minechip/single-copy-dual-sense-1" and row["status"] == "SCREENED"
                and row["scored"] is False and row["admission"] == "DEFER"
                and row["native_rings"] == 1 and row["free_state_bits"] == 4, "wrong dual read claim")
        return "SCREENED"
    if mode == "rf-negative":
        require(row["format"] == "minechip/dual-read-controls-1" and row["status"] == "REJECT"
                and row["swapped"]["native_result"] == "COUNTEREXAMPLE"
                and row["java"] is False and row["scored"] is False, "missing read grant negative")
        return "REJECT"
    if mode == "rf-quote":
        require(row["format"] == "minechip/voltage-file-quote-1" and row["java"] is False
                and row["scored"] is False and row["admission"] == "DEFER"
                and row["status"] in {"REJECT", "SCREENED"}, "paired model is not a clock run")
        return row["status"]
    raise ValueError("unknown engineering protocol")


def replay(root, record, folder):
    from .chip_lab_board import safe

    def input_dir(name):
        path = safe(root, record[name])
        require(path.is_dir(), f"incomplete dependency {name}")
        return path

    mode = record["protocol"]
    got = io.read(folder / NAMES[mode])
    status = grade(mode, got)
    if mode in boundary_replay.NAMES:
        boundary_replay.replay(mode, folder, record, input_dir, got)
    elif mode == "interior-pad":
        from . import exterior_reject
        require(exterior_reject.run(folder, input_dir("source"), replay=True) == got,
                "different rejected surface")
    elif mode == "physical-delta":
        from . import physical_delta
        require(physical_delta.run(input_dir("source"), folder, replay=True) == got,
                "different signed material or clock budgets")
    elif mode == "measured-paths":
        from . import chip_path
        source = input_dir("source")
        die = io.read(source / "closure.json")
        require(die["status"] == "CLOSED" and die["game"] == "PASS" and die["loads"] == 2
                and die["signoff_sha256"] == got["sha256"]["signoff.json"]
                and die["timing"]["oscillator_gt"] == got["actual"]["fitted_period_gt"]
                and die["blocks"] == got["blocks"], "timing study on different electronics")
        io.freeze(folder / NAMES[mode], chip_path.inspect(source), True)
    elif mode == "run-budget":
        from . import run_budget
        measured = run_budget.run(*(input_dir(k) for k in ("reference", "packaging", "finished")))
        io.freeze(folder / NAMES[mode], measured, True)
    elif mode == "async-retiming":
        from . import async_decode_study
        require(async_decode_study.run(folder, replay=True) == got,
                "different electrical replay of the address change")
    elif mode in ("async-observation", "async-interrupted"):
        from . import async_decode_lab
        parent = input_dir("source")
        require(folder.resolve() == (parent / "observation").resolve()
                and digest(parent / "result.json") == record["screen_sha256"]
                and async_decode_lab.observe(parent, replay=True) == got,
                "wrong electrical reference for blind observation")
    elif mode == "identity-rejected":
        from . import identity_reject
        require(identity_reject.run(input_dir("source"), folder, replay=True) == got,
                "different rejected RTL elaboration")
    elif mode == "pad-phase":
        from . import pad_phase_witness
        before = safe(root, record["prior"])
        require(before.is_file() and digest(before) == record["prior_sha256"]
                and pad_phase_witness.run(input_dir("source"), input_dir("failed"), before, folder) == got,
                "missing failed audit or different initial state")
    elif mode == "mux-coverage":
        from . import mux_island_screen
        require(mux_island_screen.run(folder) == got, "different selector wiring coverage")
    elif mode == "nested-hold":
        from . import pulse_cover_trial
        require(pulse_cover_trial.run(input_dir("source"), folder, replay=True) == got,
                "changed shared hold selection")
    elif mode == "rf-stream":
        from . import byte_rf_observe_stream
        require(byte_rf_observe_stream.run(folder, input_dir("source"), replay=True) == got,
                "different offline voltage sensor replay")
    elif mode == "rf-blind":
        from . import byte_rf_observe
        result = byte_rf_observe.replay(folder)
        require(result["plan"] == got and result["observations"] == record["observations"],
                "missing array observation or changed grade")
    elif mode == "address-orders":
        from . import address_install_meter_batch
        result = address_install_meter_batch.replay(
            input_dir("source"), input_dir("transfer"), input_dir("installed"), folder,
            expected_sha256=record["inventory"])
        require(result["status"] == "REPLAYED" and result["cases"] == 6
                and result["evidence_sha256"] == record["inventory"]
                and result["measured"] == status and result["verdict"] == "DEFER"
                and result["trace_sha256"] == got["trace_sha256"]
                and result["differences"] == got["differences"], "changed STEP comparison")
    elif mode == "address-transfer":
        from . import address_fast_study
        result = address_fast_study.replay(folder, expected_sha256=record["inventory"])
        require(result["status"] == "REPLAYED" and result["verdict"] == status
                and result["measured"] == got["status"] and result["checked_bits"] == got["checked_bits"]
                and result["proposed"] == got["proposed"], "changed transfer calculation")
    elif mode == "address-install":
        from . import address_install_study
        result = address_install_study.replay(input_dir("source"), input_dir("transfer"), folder,
                                              expected_sha256=record["inventory"])
        require(result["status"] == "REPLAYED" and result["measured"] == got["status"]
                and result["verdict"] == status and result["stage"] == got["stage"],
                "different splice or failed stage")
    elif mode == "relay-budget":
        from . import mesh_rescue_budget
        result = mesh_rescue_budget.run(input_dir("source"), folder, replay=True)
        require(result == got, "different contact census")
    elif mode == "mesh-rescue":
        from . import mesh_rescue_replay, mesh_rescue_bottleneck
        source, paired, witness = map(input_dir, ("source", "paired", "witness"))
        result = mesh_rescue_replay.run(source, paired, folder, replay=True)
        require(digest(witness / "result.json") == record["witness_sha256"]
                and result == got, "different residual geometry")
        check = mesh_rescue_bottleneck.run(source, folder, witness, replay=True)
        require(check["parent"] == record["sha256"] and check["observations"].keys()
                == result["observations"].keys(), "unrelated blocked-site analysis")
    elif mode == "mesh-radius":
        from . import wiring_radius
        require(wiring_radius.run(input_dir("source"), folder, replay=True) == got,
                "changed movement bounds")
    elif mode == "mesh-levels":
        from . import wiring_layers
        require(wiring_layers.run(input_dir("source"), folder, replay=True) == got,
                "changed three-dimensional placement bounds")
    elif mode == "mesh-cluster":
        from . import mesh_cluster_route, mesh_cluster_audit
        source, placement, audit = map(input_dir, ("source", "placement", "audit"))
        require(mesh_cluster_route.run(source, placement, folder) == got,
                "changed cluster route")
        checked = mesh_cluster_audit.run(source, placement, folder, audit, replay=True)
        require(checked["decision"] == status and checked["audited"] == record["sha256"]
                and record["audit_sha256"] == digest(audit / "result.json"), "unrelated slot audit")
    elif mode == "mesh-collective":
        from . import collective_screen
        require(collective_screen.run(input_dir("source"), folder, replay=True) == got,
                "changed joint displacement")
    elif mode == "mesh-transaction":
        from . import mesh_transaction_replay
        require(mesh_transaction_replay.run(input_dir("source"), input_dir("placement"), folder) == got,
                "different route rollback or physical response")
    elif mode == "byte-interfaces":
        from . import byte_lab, byte_lab_interfaces
        direct = input_dir("source")
        pair = byte_lab.audit(direct, deep=True)
        result = byte_lab_interfaces.run(folder, direct, replay=True)
        require(result == got and got["selection"] == pair["selection_sha256"],
                "wrong direct reference for capture comparison")
    elif mode in ("byte-armed", "byte-arm-failed"):
        from . import byte_lab_arm, byte_lab_observe
        former = input_dir("former")
        direct = input_dir("source")
        first = byte_lab_observe.run(former, replay=True)
        require(first["side"] == "B" and first["status"] == "FAILED"
                and first["failure"]["reason"] == "lost output state on cold startup"
                and digest(former / "failed.json") == record["former_sha256"]
                and digest(former / "selection.json") == digest(direct / "selection.json")
                and all(digest(folder / "contract" / f) == digest(former / f)
                        for f in ("header.json", "board-B.json", "selection.json")),
                "different physical array, blind workload or prior cold failure")
        obs = byte_lab_arm.run(folder, replay=True)
        if mode == "byte-arm-failed":
            require(obs["status"] == "FAILED" and obs["failure"] == got, "different startup failure")
        else:
            require(obs == got and got["startup_sha256"] == digest(folder / "startup.json"),
                    "changed analog startup observation")
    elif mode in ("byte-observe", "byte-interrupted"):
        from . import byte_lab_observe
        obs = byte_lab_observe.run(folder, replay=True)
        if mode == "byte-interrupted":
            require(obs["status"] == "FAILED" and obs["failure"] == got, "different launch failure")
            require(obs["side"] == record["side"] and (folder / "selection.json").is_file()
                    and digest(folder / "selection.json") == digest(input_dir("source") / "selection.json"),
                    "unbound interrupted observation")
        else:
            require(obs == got and record["side"] == obs["side"]
                    and io.read(folder / "header.json")["selection_sha256"]
                    == digest(input_dir("source") / "selection.json"),
                    "unmatched one-launch read")
    elif mode == "byte-release":
        from . import byte_lab
        require(byte_lab.audit(folder) == got, "changed cold admission history")
    elif mode == "rf-topology":
        from . import byte_rf_study
        require(byte_rf_study.run(folder, replay=True) == got, "changed read-port or array study")
    elif mode == "rf-dual":
        from . import byte_rf_dual
        require(byte_rf_dual.run(folder, replay=True) == got, "different dual-sense element")
    elif mode == "rf-negative":
        from . import byte_rf_negative
        require(byte_rf_negative.run(folder, replay=True) == got, "a lost independent read counterexample")
    elif mode == "rf-quote":
        from . import byte_rf_quote
        require(byte_rf_quote.run(folder, input_dir("source"), replay=True) == got,
                "different physical storage pairing")
    return status
