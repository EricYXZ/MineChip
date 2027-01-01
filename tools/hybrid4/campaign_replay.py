"""Offline protocol router. Every admission is derived from original observations."""

from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import re

from tools.weave3_micro.meter import digest, require
from . import diagnostic_replay, lab_io as io


def _directory(root, record):
    from .chip_lab_board import safe
    path = safe(root, record["path"])
    require(path.is_dir(), "missing trial")
    return path


def replay(root, record):
    """The requested protocol type is fixed before any reader is invoked."""
    from . import chip_lab, chip_lab_release, chip_lab_board as boards

    path = _directory(root, record)
    mode = record["protocol"]
    if mode in diagnostic_replay.NAMES:
        status = diagnostic_replay.replay(root, record, path)
        output = diagnostic_replay.NAMES[mode]
    elif mode == "repository-gates":
        from . import gate_receipt
        evidence = gate_receipt.verify(path)
        require(evidence["commit"] == io.read(root / "manifest.json")["commit"],
                "gate source differs from the packaged revision")
        status, output = evidence["status"], "result.json"
    elif mode == "components":
        from .stage1_replay import replay as verify
        result = verify(path)
        require(result == io.read(path / "stage1.json"), "different component admissions")
        status = "PASS" if result["qualified"] == 6 else "FAIL"
        output = "stage1.json"
    elif mode == "failed":
        result = chip_lab_release.verify_failure(path)
        status = result["status"]
        output = "failed.json"
    elif mode == "release":
        result = chip_lab.release(None, path, replay=True)
        status = result["status"]
        output = "result.json"
    elif mode == "family-meter":
        from . import family_meter
        result = family_meter.run(path, release_a=boards.safe(root, record["release_a"]),
                                  release_b=boards.safe(root, record["release_b"]), replay=True)
        status = result["status"]
        output = "result.json"
    elif mode in ("reference", "packaging"):
        result = chip_lab.run(path, replay=True)
        require((result["mode"] == "packaging") == (mode == "packaging"),
                "changed comparison family")
        status = result["status"]
        output = "result.json"
    elif mode == "ablation":
        from . import chip_ablation
        result = chip_ablation.run(path, replay=True)
        status = result["status"]
        output = "ablation-result.json"
    elif mode == "public-match":
        from . import public_match
        result = public_match.bind(path, replay=True,
                                   **{k: boards.safe(root, record[k])
                                      for k in ("cold", "rename", "bare", "package")})
        status = result["status"]
        output = "result.json"
    elif mode == "postroute":
        from . import postroute_trial
        result = postroute_trial.bind(path, replay=True,
                                      **{k: boards.safe(root, record[k])
                                         for k in ("source", "variant", "parent")})
        status = result["status"]
        output = "result.json"
    elif mode == "mask-history":
        from . import mask_history
        result = mask_history.run(path, boards.safe(root, record["source"]), replay=True)
        status = result["status"]
        output = "result.json"
    elif mode == "history":
        from . import history_index
        result = history_index.check(path)
        status = result["status"]
        output = "result.json"
    elif mode == "wiring-floor":
        from . import wiring_floor
        result = wiring_floor.run(path, boards.safe(root, record["source"]), replay=True)
        status = result["status"]
        output = "result.json"
    elif mode == "rejected-outlet":
        from . import outlet_reject
        result = outlet_reject.run(path, boards.safe(root, record["source"]), replay=True)
        require(result["status"] == "REJECT" and not result["scored"]
                and not result["package_signed"], "unsubstantiated package release")
        status = result["status"]
        output = "result.json"
    elif mode == "rejected-socket":
        from . import rejected_socket
        result = rejected_socket.run(path, boards.safe(root, record["source"]), replay=True)
        status = result["status"]
        output = "result.json"
    elif mode == "domain-study":
        from . import domain_search
        result = domain_search.run(path, replay=True)
        require(result["status"] == "DEFER" and result["scored"] is False,
                "domain projections cannot replace Java observations")
        status = result["status"]
        output = "result.json"
    elif mode in ("voltage-q", "voltage-samples"):
        if mode == "voltage-q":
            from . import voltage_q_evidence
            result = voltage_q_evidence.run(path, replay=True)
        else:
            from . import voltage_monitor_archive
            result = voltage_monitor_archive.run(path, replay=True)
            require(result["every_gt"] is False, "sampled phases cannot certify intermediate GT")
        require(result["admission"] == "DEFER" and result["scored"] is False,
                "unsupported voltage-state admission")
        status = result["status"]
        output = "result.json"
    elif mode == "observation-interop":
        from . import voltage_monitor_chain
        output = "interop.json"
        result = voltage_monitor_chain.interop(path / "synthetic")
        require(io.sha(result) == io.sha(io.read(path / output)) and result["scored"] is False,
                "not the recorded synthetic Java observation")
        status = result["status"]
    elif mode == "mesh-cut":
        from . import mesh_cut_screen
        result = mesh_cut_screen.replay(path)
        status = result["status"]
        output = "receipt.json"
    elif mode == "mesh-pair":
        from . import paired_mesh
        result = paired_mesh.run(path, boards.safe(root, record["source"]), replay=True)
        status = result["status"]
        output = "result.json"
    elif mode == "capture":
        from . import address_capture_study, address_capture_sweep
        result = address_capture_study.replay(path, expected_sha256=record["inventory"])
        require(result["status"] == "REPLAYED" and result["negative"] == "COUNTEREXAMPLE"
                and result["report_sha256"] == record["sha256"], "incomplete address negative control")
        for reverse, key in enumerate(("forward", "reverse")):
            trace = boards.safe(root, record[key])
            sweep = address_capture_sweep.replay(path, trace)
            require(io.read(trace)["reverse"] is bool(reverse) and sweep["ordered_pairs"] == 1024
                    and sweep["extra_edges"] == 0 and sweep["evidence_sha256"] == digest(trace),
                    "incomplete or mismatched address stress sweep")
        status = result["verdict"]
        output = "summary.json"
    elif mode == "byte-control":
        from . import banked_evidence
        params = {k: boards.safe(root, record[k]) for k in ("proof", "exposure", "mask", "control")}
        result = banked_evidence.run(path, **params, replay=True)
        require(result["qualified"] is False and result["java"] is False,
                "local byte controls have no Java admission")
        status = result["status"]
        output = "result.json"
    elif mode in ("short-study", "short-installation", "short-wave"):
        from . import evidence_kit, short_bank_replay
        output = evidence_kit.RECEIPTS[mode]
        result = short_bank_replay.replay(path / output)
        require(result["status"] == "REPLAYED" and result["kind"] == mode.removeprefix("short-")
                and result["report_sha256"] == record["sha256"],
                "mismatched experimental array evidence")
        status = result["verdict"]
    elif mode == "pad-study":
        from . import pad_alternatives_replay
        result = pad_alternatives_replay.verify(path, expected=record["sha256"])
        require(result["status"] == "PASS" and result["designs"] > 0, "invalid package study")
        status = "REPLAYED"
        output = "index.json"
    elif mode == "screen":
        from . import mesh_witness
        result = mesh_witness.check(path, boards.safe(root, record["entry"]))
        status = result["status"]
        output = "screen.json"
    elif mode == "guard":
        from . import bank_guard_study
        result = bank_guard_study.replay(path)
        status = result["status"]
        output = "summary.json"
    elif mode == "address":
        from . import chip_address
        result = chip_address.run(path, replay=True)
        status = result["status"]
        output = "result.json"
    elif mode == "blind":
        from . import chip_blind
        result = chip_blind.run(path, replay=True)
        status = result["status"]
        output = "result.json"
    elif mode == "identity":
        from . import chip_identity
        value = record["entry"]
        entry = [boards.safe(root, k) for k in value] if isinstance(value, list) else boards.safe(root, value)
        parent = boards.safe(root, record["original"])
        selected = io.read(path / "selection.json")
        result = chip_identity.run(entry, parent, path, seed=selected["seed"],
                                   hash_seed=selected["hash_seed"], replay=True)
        status = result["status"]
        output = "identity.json"
    elif mode == "cold":
        from . import chip_cold
        selection = io.read(path / "selection.json")
        chip_cold.compile_case(path, selection["design"]["index"],
                               hash_seed=selection["hash_seed"], replay=True,
                               attempts=selection["attempts"])
        status = "PASS"
        output = "compile.json"
    elif mode == "pins":
        from . import pad_guide
        pad_guide.make(path)
        status = "PASS"
        output = "contacts.json"
    elif mode == "views":
        from . import chip_views
        result = chip_views.render(path)
        status = "PASS"
        output = "views.json"
    else:
        raise ValueError(f"unsupported offline protocol {mode!r}")
    require(status == record["status"] and digest(path / output) == record["sha256"],
            f"unexpected verdict or changed receipt in {path.name}")
    print(f"{mode} | {record['path']} | {status}", flush=True)
    return status


def _board_cases(trials, bindings):
    """Recheck the whole attempt chain of each bound release or family meter.

    The winning attempt is a link dependency. Earlier discarded attempts
    live beside it in the same trial ledger, under sequential filenames.
    An unrelated board may use the same local numbering.
    """
    members = {v for k, v in bindings.items() if k != "role"}
    require(members <= trials.keys(), "unverified trial dependency")
    paths = {}
    for name, row in trials.items():
        path = PurePosixPath(row["path"])
        require(path not in paths, "multiple trial names for one receipt")
        paths[path] = name
    for name in sorted(members):
        mode = trials[name]["protocol"]
        if mode not in ("release", "family-meter"):
            continue
        path = PurePosixPath(trials[name]["path"])
        pattern = r"(meter)-(\d{2})" if mode == "family-meter" else r"(bare|packaged|release)-(\d{3})"
        match = re.fullmatch(pattern, path.name)
        if match is None:
            continue
        prefix, number = match.groups()
        require(int(number) > 0, "invalid opening attempt")
        for i in range(1, int(number)):
            before = path.with_name(f"{prefix}-{i:0{len(number)}d}")
            require(before in paths, f"missing earlier trial at {before}")
            old = trials[paths[before]]
            alternatives = {("failed", "FAILED")} if mode == "family-meter" else {
                ("release", "INVALID"), ("failed", "FAILED")}
            require((old["protocol"], old["status"]) in alternatives,
                    "cannot hide an earlier completed trial")
            members.add(paths[before])
    return members


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--case", action="append")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    plan = io.read(root / "trials.json")
    require(plan["format"] == "minechip/portable-trials-1" and plan["base"] == io.BASE,
            "wrong trial ledger")
    links = plan.get("links", {})
    require(links.keys().isdisjoint(plan["trials"]), "ambiguous logical board name")
    selected = set(args.case or [*plan["trials"], *links])
    require(selected and selected <= (plan["trials"].keys() | links.keys()),
            "empty or unknown trial selection")
    for name in links.keys() & selected:
        selected.update(_board_cases(plan["trials"], links[name]["bindings"]))
    for name, row in plan["trials"].items():
        if name in selected:
            replay(root, row)
    for name, link in links.items():
        if name in selected:
            from . import joint_receipt
            result = joint_receipt.check(root, plan["trials"], link["bindings"])
            require(result == link["report"], "logical board outcome changed")
            print("Board", name, result["status"], flush=True)
    print("All requested receipts reproduced, including the recorded rejections.", flush=True)


if __name__ == "__main__":
    main()
