"""Recheck the signed PicoRV32 pair, real ABBA captures and blind ROM exchange.

The performance limits apply to this benchmark only. A passing clock replay
does not imply physical acceptance. Keep runs with failed targets in the report.
"""

from __future__ import annotations

import argparse
import json
from math import prod
from pathlib import Path

from examples.picorv32.compare_compact import read, require, sha, sustained
from examples.picorv32.verify_flash import verify as verify_flash


def board(path):
    seal = read(path / "closure.json")
    game = read(path / "report.json")["game"]
    fab = read(path / "fab_status.json")
    signed = read(path / "signoff.json")
    require(seal["status"] == "CLOSED" and seal["loads"] == len(game["runs"]) >= 2
            and game["game"] == "Java 26.4" and game["world_graph_match"]
            and game["status"] == fab["status"] == "PASS"
            and game["blocks_checked"] == seal["blocks"], "incomplete Java qualification")
    require(sha(path / (seal["top"] + ".zip")) == seal["archive_sha256"]
            and sha(path / "signoff.json") == seal["signoff_sha256"], "changed release")
    for key in ("blocks", "size", "volume", "die_shape", "formal", "physical_graph_sha256"):
        require(signed[key] == seal[key], f"changed signed field {key}")
    for name in ("layout.json", "route.json", "physical.json", "osc.json",
                 "formal/equivalence.json", "firmware/socket/binding.json"):
        require(sha(path / name) == signed["bindings"][name], f"changed evidence {name}")
    proof = read(path / "formal/equivalence.json")
    socket = read(path / "firmware/socket/binding.json")
    require(proof["status"] == socket["status"] == "PROVED"
            and proof["proof_engine"] == "redproof-native"
            and proof["physical_graph_sha256"] == seal["physical_graph_sha256"]
            and proof["checked_bits"] == 1803 and socket["free_instruction_bits"] == 32
            and socket["checked_bits"] == 1809, "incomplete RedProof coverage")
    require(seal["volume"] == prod(seal["size"])
            and seal["drc"] == seal["lvs"] == seal["timing"]["status"] == "PASS",
            "invalid physical verification")
    ops = proof["physical_ops"]
    require(sum(ops.values()) == proof["physical_nodes"], "physical node count mismatch")
    shape = seal["die_shape"]
    result = {k: seal[k] for k in ("status", "size", "volume", "blocks", "dust", "loads",
              "samples_per_load", "archive_sha256", "snapshot_sha256", "physical_graph_sha256")}
    result.update(chunks=fab["chunks"], period_gt=seal["clock"]["period_gt"],
                  balance=shape["section_balance"], protrusion=shape["protrusion_ratio"],
                  ops=ops, buffer_inverter_ratio=(ops["NOT"] + ops["BUF"]) / sum(ops.values()),
                  checked_bits=proof["checked_bits"], socket_bits=socket["checked_bits"])
    return result


def limits(candidate):
    """Only numeric requirements whose thresholds are specified in the brief."""
    return {
        "chunks": candidate["chunks"] <= 240,
        "blocks": candidate["blocks"] <= 550_000,
        "volume": candidate["volume"] <= 12_000_000,
        "hz": candidate["sustained"]["hz"] >= 4.5,
        "balance": candidate["balance"] >= 0.85,
        "protrusion": candidate["protrusion"] == 0,
        "dust": candidate["dust"] == 0,
    }


def audit(before, after, abba, burn, views):
    stats = {"A": board(before), "B": board(after)}
    common = sustained([before, after], abba, stats)
    require(common["edges_per_take"] == 240, "expected four 240-edge takes")
    flash = read(burn / "flash.json")
    require(flash["source_sha256"] == stats["B"]["archive_sha256"], "different source world")
    stores = verify_flash(burn)
    images = read(views / "die-pair.json")
    for row, seal in zip(images["boards"], stats.values(), strict=True):
        require(all(row[k] == seal[k] for k in ("snapshot_sha256", "size", "blocks")),
                "render does not cover the signed die")
    for view in ("oblique", "plan", "elevation"):
        require(sha(views / f"die-{view}.png") == images["views"][view]["sha256"],
                "changed comparison image")
    checks = limits(stats["B"])
    return dict(format="minechip/weave3-benchmark-1", common=common, boards=stats,
                blind_stores=stores, views=images, numeric_targets=checks,
                failed_targets=[k for k, passed in checks.items() if not passed])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "abba", "burn", "views"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    evidence = audit(args.before, args.after, args.abba, args.burn, args.views)
    args.out.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf8")
    failed = evidence["failed_targets"]
    if failed:
        parser.exit(1, "FAIL | " + ", ".join(failed) + "\n")
    print("Numeric thresholds met. Review routing geometry and relative reductions separately.")


if __name__ == "__main__":
    main()
