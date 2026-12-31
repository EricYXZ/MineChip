"""Integrated search and independent boundary checks for clustered logic."""

from __future__ import annotations

from copy import copy
from dataclasses import replace
from math import ceil, sqrt
from types import SimpleNamespace

from ..pnr import chunk_fit, compact_route, die_shape, near_bank, near_place, weave3
from ..verify import lvs
from . import storage_cut


def infer(files, top, *, prefer_socket=False, **kwargs):
    """Try the signed storage cut before conventional hierarchical inference.

    Reject unsupported port shapes without losing the original graph. A
    standalone memory is better handled by the exhaustive array compiler.
    """
    from ..frontend import rtl
    from ..pnr import near_rom

    try:
        g = rtl.read_design(files, top, frontend="native", **kwargs)
    except ValueError:
        # Dedicated array / macro frontends can accept constructs that
        # ordinary logic elaboration cannot flatten (e.g. $readmemh).
        return None, None
    if not g.clock or not g.state_bits or not any("][" in k for k in g.state_bits):
        return g, None
    opened = near_rom.open_design(g, files, top, **kwargs) or g
    try:
        cut = storage_cut.split(opened, toggle_count=None)
    except storage_cut.Unsupported:
        # A table used by the independent write deck cannot be cut across
        # both regions. Keep the closed array mapping available to explicit
        # clustered callers. Automatic placement may instead retain the
        # socket and put the register strips on the common compute grid.
        if opened is g or prefer_socket:
            return g, None
        try:
            cut = storage_cut.split(g, toggle_count=None)
        except storage_cut.Unsupported:
            return g, None
        opened = g
    # A full clock forest and an independent write deck are economical
    # only when enough compute state remains to populate multiple rows.
    if (not cut.main.state_bits or len(cut.main.state_bits) < 2 * max(b.width for b in cut.banks)
            or not cut.ingress.inputs or not cut.main.clock):
        return g, None
    return g, opened


def defaults(options, g):
    """Use the measured process budget only for optional accelerated links."""
    effort = ceil(sqrt(len(g.nodes)))
    policy = "wallclock" if options.objective == "balanced" else options.objective
    peak = options.max_peak_per_gt
    if policy == "wallclock" and peak is None:
        # Allow at most four simultaneous device updates per state bit,
        # rounded up to a whole section of 256 updates.
        peak = 256 * ceil(len(g.state_bits) / 64)
    return replace(options, mapper="compact", schedule="clustered", topology="grid",
                   panel_deck=False, cts="htree", clock_source="ring", cycle="capture",
                   objective=policy, max_peak_per_gt=peak, iters=max(options.iters, 6 * effort))


def grids(options, plan):
    if options.grid:
        yield tuple(options.grid), None
        return
    for frame in weave3.frames(plan):
        yield frame.grid, frame


def refine(pack, progress=None, *, folded=False, ingress_passes=0, ingress_seed=17, ready=False):
    """Rebalance actual routed cones and lower the clock clearance in phases."""
    from ..pnr import cluster_timing as timing, die_refine

    stages = []

    if getattr(pack, "sparse", False):
        # A move of either endpoint changes the entire reserved corridor.
        # The 3-D router owns those moves, including the clock obstructions.
        pack.validate()
        timing_report = dict(stage="folded_mesh" if hasattr(pack, "mesh") else "direct_columns",
                             compute_steps=compact_route._steps(pack),
                             ingress_steps=compact_route._steps(pack.ingress),
                             projected_rt=timing.Paths(pack).worst(), **pack.plan.folding)
        if progress:
            progress(timing_report)
        if folded and not getattr(pack, "fold_ingress", False):
            pack = near_place.fold_ingress(pack, seed=ingress_seed)
        return pack, [timing_report]

    def log(name, p, **details):
        row = dict(stage=name, vertical_reserve=getattr(p, "vertical_reserve", 0),
                   compute_steps=compact_route._steps(p), ingress_steps=compact_route._steps(p.ingress),
                   projected_rt=timing.Paths(p).worst(),
                   blocked_caps=len(die_refine.cap_conflicts(p)), **details)
        stages.append(row)
        if progress:
            progress(row)

    if getattr(pack, "jogs", None):
        # The linear shift solver cannot move a routed two-axis branch.
        # Keep its committed contacts and still optimize the write deck.
        p = pack
        log("maze", p, branches=len(pack.jogs))
    elif ready:
        p = pack
        log("refined", p)
    else:
        p = timing.reserve_vertical(pack, 8)
        log("seed", p)
        p = die_refine.reserve_caps(p)
        log("shelf_clearance", p)
        effort = max(4, ceil(len(p.plan.c.gates) ** (1 / 3)))
        for name, rounds, wire_only in (("timing", effort, False),
                                        ("wire", 8 * effort, True),
                                        ("retime", max(2, effort // 2), False)):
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


def route(plan, grid, *, seed, iters, padding=1, escape=3, replay=None,
          progress=None, output_rows=None, distributed=True, panel=None):
    """Allocate a contiguous output face wherever Q and D have independent contacts."""
    from ..pnr import output_face

    permutation = None
    if not replay and distributed:
        c = plan.c
        count, columns = len(c.outputs), grid[2]
        choices = [output_rows] if output_rows else [
            r for r in range(1, min(len(c.state) // columns, count) + 1)
            if count % r == 0 and count // r <= columns
        ]
        for rows in choices:
            try:
                permutation = output_face.permutation(c, grid, rows)
                break
            except ValueError:
                if output_rows:
                    raise
    pack = near_place.route(plan, grid, seed=seed, iters=iters, padding=padding,
                            escape=escape, replay=replay, distributed=distributed,
                            progress=progress, permutation=permutation, panel=panel)
    return pack


def search(g, pdk, options, rows, replay, return_path, wall_budget, *, workdir=None):
    from . import optimize
    from ..pnr import checkpoint
    from ..export import dump

    def save(stage, pack):
        if workdir is None or replay:
            return
        location = workdir.parent / "routing"
        location.mkdir(parents=True, exist_ok=True)
        record = checkpoint.encode(pack, "compact", "clustered", options.padding)
        record["return_path"] = policy
        dump(location / f"{stage}-{pack.grid[0]}x{pack.grid[1]}.json", record)

    if options.mapper not in ("auto", "compact") or options.cts not in ("auto", "htree"):
        raise ValueError("mixed storage requires a matched clock tree")
    distributed = options.lamp_panel is None
    if replay and replay.get("distributed_io", False) != distributed:
        raise ValueError("distributed die ports differ from the routing checkpoint")
    rail_allowed = (options.objective == "wallclock"
                    and type(options.max_peak_per_gt) is int and options.max_peak_per_gt > 0)
    if replay and replay["fast_trunk"] and not rail_allowed:
        raise ValueError("internal rail links need wallclock and a positive peak cap")
    partition = storage_cut.split(
        g, toggles=not replay or bool(replay.get("toggles")),
        toggle_count=max(1, len(replay.get("toggles", ()))) if replay else None,
    )
    if replay and list(partition.toggles) != replay.get("toggles", []):
        raise ValueError("copper excitation does not match the source")
    c = storage_cut.map_partition(
        partition, pdk["fanin"], cover=replay.get("cluster_cover", "compact") if replay else "native",
        write_gating=distributed and (not options.grid or options.grid[2] >= 8),
        register_pitch=replay.get("register_pitch", 8) if replay else (6 if distributed else 8),
    )
    plan = weave3.schedule(c)
    # Each register or bank access must have its own physical sink.
    # Keep the congestion target proportional to circuit fan-in.
    c.field_target = max(1.0, min(8.0, pdk["fanin"] * .8))
    policy = "critical" if return_path == "auto" else return_path
    best = None
    for grid, frame in grids(options, plan):
        base = dict(
            mapper="compact", schedule="clustered", topology="grid", grid=grid,
            seed=options.seed, padding=options.padding, vertical_policy=policy,
            gates=len(c.gates) + len(c.ingress.gates), clusters=c.cluster_report,
            ingress_gates=len(c.ingress.gates), compute_gates=len(c.gates),
        )
        try:
            print(f"clustered | grid {grid} | {len(c.state)} compute Q | {len(c.read_pins)} read pins",
                  flush=True)
            if frame:
                base["frame"] = frame.record()
            elif replay and "frame" in replay:
                base["frame"] = replay["frame"]
            placed = route(
                plan, grid, seed=options.seed, iters=options.iters, padding=options.padding,
                escape=options.escape or 3, replay=replay, distributed=distributed,
                panel=options.lamp_panel,
                progress=lambda phase, p: print(f"{phase} | {p.collisions} overlaps", flush=True),
            )
            if distributed:
                placed.clock_policy = dict(cycle=options.cycle, objective=options.objective,
                                           max_peak_per_gt=options.max_peak_per_gt)
            if frame:
                base["frame"] = frame.record(placed)
            if not replay:
                placed.stacked = placed.ticket_objective = True
                # Horizontal rail links lost the matched sustained-load trial.
                # Historical archives retain their actual material contract.
                placed.fast_trunk = False
                save("seed", placed)
                placed, base["refinement"] = refine(
                    placed, progress=lambda r: print(r["stage"], r["projected_rt"], "RT", flush=True))
                if not getattr(placed, "fold_ingress", False):
                    try:
                        placed = near_place.fold_ingress(placed, seed=options.seed)
                    except (ValueError, TimeoutError) as exc:
                        base["fold_rejected"] = str(exc)
                save("refined", placed)
        except (ValueError, TimeoutError, OSError) as exc:
            print(f"frame {grid} rejected | {exc}", flush=True)
            rows.append(dict(base, rejected=str(exc)))
            continue
        base.update(
            final_grid=placed.grid, shelf_clearance=placed.clearance,
            compute_steps=compact_route._steps(placed),
            ingress_steps=compact_route._steps(placed.ingress),
            negotiation_overflow=placed.collisions, ingress_depth=placed.ingress.plan.depth,
            distribution=placed.plan.distribution,
        )
        modes = [replay["fast_trunk"]] if replay else [False]
        for fast in modes:
            place = copy(placed)
            place.fast_trunk = fast
            place.ticket_objective = bool(not replay or replay.get("ticket_objective"))
            selected_policy = policy
            row = dict(base, fast_trunk=fast, vertical_policy=selected_policy,
                       outline_chunks=chunk_fit.steps(placed.grid))
            rows.append(row)
            try:
                chip, physical = optimize._evaluate(
                    place, pdk, options, False, grid, True, row, selected_policy, wall_budget
                )
                if distributed:
                    row["die_shape"] = die_shape.from_chip(chip)
                    row["shape_penalty"] = die_shape.penalty(row["die_shape"])
                    if getattr(placed, "stacked", False):
                        row["stacked"] = True
                print(f"clustered | rail={fast} | {row['blocks']} blocks | "
                      f"{row['chunk_fit']['after']} chunks | {row['period_gt']} GT | "
                      f"score {row['score']}", flush=True)
                if best is None or die_shape.rank(row, options.objective) < die_shape.rank(
                        best[0], options.objective):
                    best = row, chip, physical
                del chip, physical
                if options.effort != "high":
                    break
            except (ValueError, TimeoutError, OSError) as exc:
                row["rejected"] = str(exc)
                print(f"clustered | rail={fast} rejected | {exc}", flush=True)
        if best and options.effort != "high":
            break
    optimize.pareto(rows)
    if best is None:
        raise ValueError("no legal clustered plan: " + "; ".join(r["rejected"] for r in rows))
    best[0]["selected"] = True
    return best


def export_route(files, out, *, top=None, report=None):
    """Export the winning route of an ordinary verified build without overwriting evidence."""
    from pathlib import Path
    import json
    import shutil

    from .weave import build

    out = Path(out)
    report = Path(report) if report is not None else None
    for path in (out, report):
        if path is not None and path.exists():
            raise ValueError(f"choose a new output path, {path} already exists")
    if report is not None and out.resolve() == report.resolve():
        raise ValueError("report and routing checkpoint need separate paths")
    project = build(files, top=top)
    directory = project["directory"]
    route = directory / "route.json"
    if not route.is_file():
        raise ValueError("the selected physical primitive has no external routing checkpoint")
    out.parent.mkdir(parents=True, exist_ok=True)
    with route.open("rb") as source, out.open("xb") as target:
        shutil.copyfileobj(source, target)
    core = project["report"]["core"]
    if report is not None:
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open("x", encoding="utf8", newline="\n") as target:
            json.dump(core, target, indent=2)
            target.write("\n")
    return core


def interface(chip, physical):
    """Preserve original Q ordering while publishing both routed subgraphs."""
    g = physical.graph
    c = chip.plan.c
    state = {k: g["state"][k] for k in chip.registers}
    endpoints = {k: g["next"][k] for k in chip.registers}
    inputs = {k: g["inputs"][k] for k in c.inputs}
    outputs = {k: g["outputs"][k] for k in c.outputs}
    bundle = dict(
        format="minechip/clustered-1", clock=c.clock, inputs=inputs, outputs=outputs,
        state=state, next=endpoints, compute=c.as_dict(), ingress=c.ingress.as_dict(),
        near_banks=chip.near_banks,
    )
    return SimpleNamespace(**bundle, as_dict=lambda: bundle)


def boundaries(out, layout, *, extractor=None, masters=None, timeout_ms=600000):
    """Rebind actual translated contacts before accepting a cell certificate."""
    if extractor is None:
        raise ValueError("boundary proofs require a fresh voxel extraction")
    rows = {}
    seen = set()
    for i, (name, desc) in enumerate(layout["near_banks"].items()):
        folder = out / "banks" / str(i)
        if masters is not None:
            item = near_bank.prove(
                masters[name], folder, extractor=extractor, offset=desc["offset"],
                names=desc["names"], timeout_ms=timeout_ms,
            )
        else:
            item = near_bank.replay(folder, extractor=extractor, timeout_ms=timeout_ms)
        binding = item["binding"]
        names = set(desc["names"].values())
        if (binding["names"] != desc["names"] or tuple(binding["offset"]) != tuple(desc["offset"])
                or item["blocks"] != desc["blocks"] or item["status"] != "PROVED"
                or len(names) != item["state_bits"] or names & seen):
            raise ValueError(f"invalid placed memory proof for {name}")
        seen.update(names)
        rows[name] = {k: item[k] for k in (
            "status", "checked_bits", "state_bits", "blocks", "graph_sha256", "evidence_sha256"
        )}
    owned = {n for n, r in extractor.reg.items() if "master" not in r and "column_height" not in r}
    if not rows or seen != owned:
        raise ValueError("incomplete mixed storage coverage")
    return rows


def prove(out, chip, physical, timeout_ms):
    extractor = lvs.Extractor(vars(chip), chip.blocks)
    fresh = extractor.extract()
    if fresh.graph != physical.graph:
        raise ValueError("physical memory graph changed before boundary proof")
    del fresh
    return boundaries(out, vars(chip), extractor=extractor, masters=chip.bank_masters,
                      timeout_ms=timeout_ms)
