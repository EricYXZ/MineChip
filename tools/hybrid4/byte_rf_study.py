"""Offline topology and physical feasibility for single-copy voltage storage.

No CPU, compile mode or physical profile is selected by module spelling.
The original layout is consulted only after anonymous access discovery.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import gzip
import json
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require

from . import banked_voltage_clock as clock
from . import byte_rf_gt, byte_rf_lvs, byte_rf_ports as ports, byte_rf_proof, byte_rf_tiles as tiles
from . import domain_search_graph as graph, domain_search_verify as verify, lab_io as io


def _snapshot(project, target):
    for name in ("formal/gold.json", "formal/equivalence.json", "report.json"):
        source = project / name
        require(source.is_file() and not source.is_symlink(), "missing reference artifact")
        out = target / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, out)
        require(digest(source) == digest(out), "incomplete reference copy")
    if (project / "layout.json.gz").exists():
        shutil.copyfile(project / "layout.json.gz", target / "layout.json.gz")
    elif (project / "layout.json").exists():
        with (
            (project / "layout.json").open("rb") as raw,
            (target / "layout.json.gz").open("xb") as stream,
        ):
            with gzip.GzipFile(
                filename="", mode="wb", mtime=0, compresslevel=3, fileobj=stream
            ) as out:
                shutil.copyfileobj(raw, out)


def _inventory(folder):
    items = sorted(folder.rglob("*"))
    require(not any(p.is_symlink() for p in items), "redirected storage evidence")
    return {p.relative_to(folder).as_posix(): digest(p) for p in items if p.is_file()}


def _physical(project, ref, families):
    """Post-selection attribution based on complete independently recovered Q sets."""
    roles = {}
    if not (project / "layout.json.gz").is_file():
        return roles
    with gzip.open(project / "layout.json.gz", "rt", encoding="utf8") as f:
        data = json.load(f)
    for deck, bank in data.get("near_banks", {}).items():
        if "rows" not in bank:
            continue
        prior = {ref.state[k] for k in bank["names"].values()}
        found = [i for i, s in enumerate(families) if prior == {q for row in s.rows for q in row}]
        if not found:
            continue
        require(len(found) == 1 and found[0] not in roles, "overlapping physical array matches")
        positions = [tuple(entry["pos"]) for entry in data["cells"] if entry.get("deck") == deck]
        blocks = [row for row in data["blocks"] if row[-2].startswith(bank["tag_prefix"])]
        require(
            len(positions) == len(set(positions)) == len(prior) and len(blocks) == bank["blocks"],
            "signed physical storage or row count changed",
        )
        physical = {tuple(row[:3]) for row in blocks}
        require(
            len(physical) == len(blocks) and set(positions) <= physical, "absent physical Q contact"
        )
        roles[found[0]] = dict(
            blocks=len(physical),
            state_contacts=len(prior),
            requested_rows=len(bank["rows"]),
            width=bank["width"],
            write_groups=bank["groups"],
            clock_delay_rt=bank["clock_delay_rt"],
            q_sites_sha256=io.sha(sorted(positions)),
            by_role=dict(Counter(row[-1] for row in blocks)),
        )
    return roles


def spec(data):
    return ports.Specification(
        data["width"],
        data["write_bits"],
        tuple(data["write_codes"]),
        tuple(data["read_bits"]),
        tuple(tuple(xs) for xs in data["read_codes"]),
        data["groups"],
    )


def screen(specification, target, *, replay=False, proof=False, gt=False, half_gt=350, pitch=6):
    folder = Path(target)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        board = tiles.build(specification, pitch=pitch)
        e = byte_rf_lvs.Bank(board)
        seed = e.inventory()
        clocked = tiles.attach(board)
        circuit = clock.validate(clocked, [e])
        sweep = clock.sweep(clocked, circuit)
        raw = tiles.footprint(board)
        issued = tiles.footprint(clocked)
        io.freeze(
            folder / "geometry.json",
            dict(
                blocks=sorted(clocked.blocks.items()),
                inputs=clocked.inputs,
                outputs=clocked.outputs,
                retained=sorted(e.sample.items()),
                rows=sorted(board.rows.items()),
                pulse=clocked.pulse,
            ),
            replay,
        )
        io.freeze(
            folder / "electrical.json",
            dict(
                network=sorted(e.eq.items()),
                boundaries=sorted(e.cuts.items()),
                masks=sorted(e.masks.items()),
                lvs=seed,
            ),
            replay,
        )
        result = dict(
            format="minechip/rf-scan-1",
            scored=False,
            java=False,
            status="SCREENED",
            admission="DEFER",
            technology="continuous voltage",
            specification=asdict(specification),
            raw=raw,
            clocked=issued,
            core_without_test_levers=len(clocked.blocks) - len(clocked.inputs),
            electrical=seed,
            strobe=sweep,
            trace_half_gt=half_gt if gt else None,
        )
        if proof:
            result["proof"] = byte_rf_proof.certify(e, folder / "proof", replay=replay)
        if gt:
            reports = [
                byte_rf_gt.sweep(
                    e,
                    clocked,
                    folder / f"events-{i}.bin.gz",
                    reverse=bool(i),
                    replay=replay,
                    span=half_gt,
                )
                for i in (0, 1)
            ]
            result["traces"] = reports
            if any(r["status"] == "REJECT" for r in reports):
                result["status"] = "REJECT"
        result["hashes"] = {k: h for k, h in _inventory(folder).items() if k != "result.json"}
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(reason=io.public(exc), files=_inventory(folder)),
                False,
            )
        raise


def run(folder, *, project=None, replay=False, proof=False, gt=False, half_gt=350, pitch=6):
    folder = Path(folder)
    inputs = folder / "inputs"
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        if not replay:
            _snapshot(Path(project), inputs)
        else:
            header = io.read(folder / "header.json")
            proof, gt, half_gt = header["proof"], header["gt"], header["half_gt"]
            require(
                header["format"] in {"minechip/rf-candidates-1", "minechip/rf-candidates-2"},
                "unknown physical design profile",
            )
            pitch = 8 if header["format"] == "minechip/rf-candidates-1" else header["pitch"]
        require(
            type(gt) is bool and type(proof) is bool and type(half_gt) is int and half_gt >= 8,
            "invalid register screening limits",
        )
        require(type(pitch) is int and pitch in (6, 8), "unknown physical row pitch")
        profile = (
            dict(format="minechip/rf-candidates-1")
            if replay and header["format"] == "minechip/rf-candidates-1"
            else dict(format="minechip/rf-candidates-2", pitch=pitch)
        )
        io.freeze(
            folder / "header.json",
            dict(**profile, proof=proof, gt=gt, half_gt=half_gt, files=_inventory(inputs)),
            replay,
        )
        g, ref, identity = graph.load(inputs)
        discovery = ports.classify(g)
        renamed = verify.rename(ref, g)
        io.freeze(folder / "ports.json", discovery, replay)
        families = [s for s in graph.storage(g) if s.depth > 1]
        original = _physical(inputs, ref, families)
        reports = []
        for i, report in enumerate(discovery["candidates"]):
            row = dict(
                id=i,
                port_count=report["independent_read_ports"],
                decision=report["decision"],
                post_selection_reference=original.get(i),
                issues=report["issues"],
            )
            if report["eligible"]:
                cfg = spec(report["specification"])
                row["conditional_planarity"] = ports.planar_bound(cfg)
                if (
                    cfg.decision() == "mirror_1r1w"
                    and cfg.depth <= 32
                    and cfg.lanes <= 8
                    and cfg.write_bits <= 5
                    and cfg.read_bits[0] <= 5
                ):
                    dest = folder / f"array-{i:03d}"
                    active = screen(
                        cfg, dest, replay=replay, proof=proof, gt=gt, half_gt=half_gt, pitch=pitch
                    )
                    row["result"] = digest(dest / "result.json")
                    row["status"] = active["status"]
                    row["physical"] = active["clocked"]
                    if i in original:
                        before = original[i]
                        require(
                            before["state_contacts"] == cfg.state_bits
                            and before["width"] == cfg.width,
                            "unequal Q count or width",
                        )
                        row["comparison"] = dict(
                            only_physical_blocks=True,
                            extra_write_mask_logic_excluded=before["write_groups"] != cfg.groups,
                            x_origin_blocks=before["blocks"],
                            analog_blocks_without_test_levers=active["core_without_test_levers"],
                            uncharged_routing_margin=before["blocks"]
                            - active["core_without_test_levers"],
                            prior_state_contacts=cfg.state_bits,
                            actual_retention_loops=cfg.rings,
                        )
            reports.append(row)
        return io.freeze(
            folder / "result.json",
            dict(
                status="DEFER",
                scored=False,
                java=False,
                reference=identity,
                renaming=renamed,
                ports_sha256=digest(folder / "ports.json"),
                header_sha256=digest(folder / "header.json"),
                arrays=reports,
            ),
            replay,
        )
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(reason=io.public(exc), files=_inventory(folder)),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "replay"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--proof", action="store_true")
    parser.add_argument("--gt", action="store_true")
    parser.add_argument("--half-gt", type=int, default=350)
    parser.add_argument("--pitch", type=int, choices=(6, 8), default=6)
    args = parser.parse_args()
    if (args.project is not None) != (args.action == "run"):
        parser.error("only a fresh screen takes --project")
    record = run(
        args.folder,
        project=args.project,
        replay=args.action == "replay",
        proof=args.proof,
        gt=args.gt,
        half_gt=args.half_gt,
        pitch=args.pitch,
    )
    print(
        record["status"],
        [(r["id"], r["port_count"], r["decision"], r.get("comparison")) for r in record["arrays"]],
    )


if __name__ == "__main__":
    main()
