"""Offline checks that distinguish physical screens from timed qualifications."""

from __future__ import annotations

from tools.weave3_micro.meter import digest, require
from . import lab_io as io


NAMES = {
    "address-transfer": "transfer.json",
    "address-install": "summary.json",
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
    "byte-release": "result.json",
    "rf-topology": "result.json",
    "rf-dual": "result.json",
    "rf-negative": "result.json",
    "rf-quote": "result.json",
}


def grade(mode, row):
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
    if mode == "byte-interrupted":
        require("original" in row and "reason" in row, "missing original launch failure")
        return "FAILED"
    if mode == "byte-observe":
        require(row["format"] == "minechip/byte-observation-1" and row["scored"] is False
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
    if mode == "address-transfer":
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
