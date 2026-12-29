"""Integrated search and independent boundary checks for clustered logic."""

from __future__ import annotations

from copy import copy
from types import SimpleNamespace

from ..pnr import chunk_fit, clustered, compact_route, die_shape, near_bank, near_place
from ..verify import lvs
from . import storage_cut


def grids(options):
    if options.grid:
        return [tuple(options.grid)]
    # Pitch two, front console 18 blocks. Include points either side of
    # both X and Z ticket steps. The final search recounts occupied cells
    # for all 256 XZ translations, including the play deck.
    candidates = [(157, 151, 28), (160, 150, 28), (161, 151, 30), (166, 159, 28)]
    return sorted(candidates, key=lambda grid: (chunk_fit.steps(grid), -grid[0] * grid[1]))


def search(g, pdk, options, rows, replay, return_path, wall_budget):
    from . import optimize

    if (options.mapper not in ("auto", "compact") or options.lamp_panel not in (None,"4x6")
            or options.io != "pads" or options.cts not in ("auto", "htree")):
        raise ValueError("clustered memory requires a compact clock grid and physical pads")
    distributed = options.lamp_panel is None
    if replay and replay.get("distributed_io", False) != distributed:
        raise ValueError("distributed die ports differ from the routing checkpoint")
    rail_allowed = (options.objective == "wallclock"
                    and type(options.max_peak_per_gt) is int and options.max_peak_per_gt > 0)
    if replay and replay["fast_trunk"] and not rail_allowed:
        raise ValueError("internal rail links need wallclock and a positive peak cap")
    partition = storage_cut.split(
        g, toggles=not replay or bool(replay.get("toggles")),
        toggle_count=max(1, len(replay.get("toggles", ()))) if replay else 1,
    )
    if replay and list(partition.toggles) != replay.get("toggles", []):
        raise ValueError("copper excitation does not match the source")
    c = storage_cut.map_partition(
        partition, pdk["fanin"], cover=replay.get("cluster_cover", "compact") if replay else "shared",
    )
    plan = clustered.schedule(c)
    policy = "critical" if return_path == "auto" else return_path
    best = None
    for grid in grids(options):
        base = dict(
            mapper="compact", schedule="clustered", topology="grid", grid=grid,
            seed=options.seed, padding=options.padding, vertical_policy=policy,
            gates=len(c.gates) + len(c.ingress.gates), clusters=c.cluster_report,
            ingress_gates=len(c.ingress.gates), compute_gates=len(c.gates),
        )
        try:
            print(f"clustered | grid {grid} | {len(c.state)} compute Q | {len(c.read_pins)} read pins",
                  flush=True)
            placed = near_place.route(
                plan, grid, seed=options.seed, iters=options.iters, padding=options.padding,
                escape=options.escape or 3, replay=replay, distributed=distributed,
            )
        except (ValueError, TimeoutError, OSError) as exc:
            rows.append(dict(base, rejected=str(exc)))
            continue
        base.update(
            final_grid=placed.grid, shelf_clearance=placed.clearance,
            compute_steps=compact_route._steps(placed),
            ingress_steps=compact_route._steps(placed.ingress),
            negotiation_overflow=placed.collisions, ingress_depth=placed.ingress.plan.depth,
            distribution=placed.plan.distribution,
        )
        modes = [replay["fast_trunk"]] if replay else [False, True] if rail_allowed else [False]
        for fast in modes:
            place = copy(placed)
            place.fast_trunk = fast
            place.ticket_objective = bool(not replay or replay.get("ticket_objective"))
            selected_policy = policy if fast else "column"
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
            except (ValueError, TimeoutError, OSError) as exc:
                row["rejected"] = str(exc)
                print(f"clustered | rail={fast} rejected | {exc}", flush=True)
    optimize.pareto(rows)
    if best is None:
        raise ValueError("no legal clustered plan: " + "; ".join(r["rejected"] for r in rows))
    best[0]["selected"] = True
    return best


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
    owned = {n for n, r in extractor.reg.items() if "master" not in r}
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
