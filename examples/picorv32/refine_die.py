"""Rebuild the stacked PicoRV32 routing checkpoint from its RTL or a seed route.

Only the two placement grids are published. The timing estimates in the
optional report are for routing decisions. Block extraction, RedProof and
the Java trials run separately on the emitted board.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from rededa.pnr import checkpoint, clustered, compact_route, die_refine, near_place, near_rom
from rededa.pnr import cluster_timing as timing
from rededa.synth import storage_cut

from . import compute_seed, firmware, simulate


def _replay(raw):
    if not (
        raw["schedule"] == "clustered"
        and raw.get("fast_trunk")
        and raw.get("compact_decks")
        and raw.get("distributed_io")
    ):
        raise ValueError("expected a compact, distributed bare die with a rail clock")
    graph = near_rom.open_design(simulate.graph(), firmware.sources(), firmware.TOP, adder="auto")
    toggles = raw.get("toggles", [])
    part = storage_cut.split(graph, toggles=bool(toggles), toggle_count=max(1, len(toggles)))
    if list(part.toggles) != toggles:
        raise ValueError("seed copper excitation differs from the RTL")
    circuit = storage_cut.map_partition(part, cover=raw.get("cluster_cover", "compact"))
    plan = clustered.schedule(circuit)
    pack = near_place.route(plan, raw["grid"], padding=raw["padding"], replay=raw)
    pack.stacked = pack.ticket_objective = True
    return pack


def _record(pack):
    raw = checkpoint.encode(pack, "compact", "clustered", 1)
    raw["return_path"] = "critical"
    return raw


def _json(raw):
    return json.dumps(raw, separators=(",", ":")).encode("utf8")


def _sha(raw):
    return hashlib.sha256(_json(raw)).hexdigest()


def refine(pack, progress=None, *, folded=False, ingress_passes=0, ingress_seed=17, ready=False):
    """Lower the vertical routing reserve as the two routing grids converge."""
    stages = []

    def log(name, p, **details):
        row = dict(
            stage=name,
            vertical_reserve=getattr(p, "vertical_reserve", 0),
            compute_steps=compact_route._steps(p),
            ingress_steps=compact_route._steps(p.ingress),
            projected_rt=timing.Paths(p).worst(),
            blocked_caps=len(die_refine.cap_conflicts(p)),
            **details,
        )
        stages.append(row)
        if progress:
            progress(row)

    if ready:
        p = pack
        log("refined", p)
    else:
        p = timing.reserve_vertical(pack, 8)
        log("seed", p)
        p = die_refine.reserve_caps(p)
        log("shelf_clearance", p)
        for name, rounds, wire_only in (
            ("timing", 43, False),
            ("wire", 620, True),
            ("retime", 26, False),
        ):
            p = timing.improve(p, rounds=rounds, wire_only=wire_only)
            log(name, p, rounds=rounds, accepted=p.cluster_timing["accepted"])
        p = die_refine.optimize(p, passes=2)
        log("outline", p, passes=2)
        p = die_refine.reserve_caps(timing.reserve_vertical(p, 4))
        log("reserve_caps", p)
        p = timing.repair_caps(timing.reserve_vertical(p, 0))
        log("repair_caps", p, repair=p.cap_repair)
    if folded:
        p = near_place.fold_ingress(p, seed=ingress_seed)
        log("fold_ingress", p, seed=ingress_seed)
    for i in range(ingress_passes):
        p = die_refine.optimize_ingress(p)
        log("ingress_cut", p, iteration=i + 1)
    return p, stages


def _destination(path):
    if path.exists():
        raise ValueError(f"choose a new output path, {path} already exists")


def run(
    out, *, seed_route=None, report=None, progress=None, refined_route=None,
    fold_ingress=False, ingress_passes=0, ingress_seed=17,
):
    _destination(out)
    if report is not None:
        _destination(report)
        if out.resolve() == report.resolve():
            raise ValueError("report and routing checkpoint need separate paths")
    if not 0 <= ingress_passes <= 8:
        raise ValueError("expected 0..8 ingress passes")
    if refined_route is not None:
        if seed_route is not None or not (fold_ingress or ingress_passes):
            raise ValueError("a refined route needs a separate ingress step")
        raw = checkpoint.settings(refined_route)
        if not raw.get("stacked"):
            raise ValueError("expected a stacked refined route")
    elif seed_route is None:
        raw = checkpoint.encode(compute_seed.routed(), "compact", "clustered", 1)
    else:
        raw = checkpoint.settings(seed_route)
    # Normalize explicitly through both fingerprint checks. A fresh route
    # and a previously exported route must have the same frozen contacts.
    pack = _replay(raw)
    result, stages = refine(
        pack, progress, folded=fold_ingress, ingress_passes=ingress_passes,
        ingress_seed=ingress_seed, ready=refined_route is not None,
    )
    route = _record(result)
    if _json(_record(_replay(route))) != _json(route):
        raise ValueError("published coordinates changed on independent checkpoint replay")
    data = dict(
        format="minechip/stacked-refinement-1",
        seed_sha256=_sha(raw),
        route_sha256=_sha(route),
        grid=route["grid"],
        cover=route.get("cluster_cover", "compact"),
        copper=len(route["toggles"]),
        compute_depth=result.plan.depth,
        ingress_depth=result.ingress.plan.depth,
        ingress_drop=near_place.ingress_drop(result),
        clock_root_offset=near_place.bank_floor(result) - 4,
        stages=stages,
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as stream:
        stream.write(_json(route))
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open("x", encoding="utf8", newline="\n") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--seed-route", type=Path, help="reuse a compute_seed checkpoint")
    sources.add_argument("--refined-route", type=Path, help="start at a completed stacked route")
    parser.add_argument("--fold-ingress", action="store_true", help="remove the final two relay planes")
    parser.add_argument("--ingress-passes", type=int, default=0, help="extra lower-grid cuts, 0..8")
    parser.add_argument("--ingress-seed", type=int, default=17, help="seed for folded bank outputs")
    parser.add_argument("--out", type=Path, required=True, help="new routing checkpoint")
    parser.add_argument("--report", type=Path, help="new stage report")
    args = parser.parse_args(argv)

    def progress(row):
        print(
            f"{row['stage']} | {row['compute_steps']} + {row['ingress_steps']} steps | "
            f"{row['projected_rt']} projected RT | {row['blocked_caps']} blocked caps",
            flush=True,
        )

    try:
        data = run(**vars(args), progress=progress)
    except (OSError, ValueError, TimeoutError) as exc:
        parser.error(str(exc))
    print(f"Routing SHA-256 {data['route_sha256']}")


if __name__ == "__main__":
    main()
