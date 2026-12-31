"""One isolated, immutable physical screen for distributed dual-deck logic.

This tool never exports a signed die or qualifies a board. It stops after
actual placement, physical clock extraction and independent mask readback.
All costs from this screen are static. Only the public CLI can promote a
chosen algorithm to a signed board, followed by separate Java trials.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from time import monotonic
from unittest.mock import patch

from minechip.paths import PROCESS
from rededa.frontend.source_set import resolve
from rededa.pnr import clustered, hex_program, near_place, weave3
from rededa.synth import hybrid_domains, near_flow, optimize, weave
from tools.weave3_micro.meter import digest, require
from . import array_margin, lab_io as io, mesh_recover, priority_study, rank_study, read_tap_study
from . import shaft_study, slack_study, trunk_study


def design(files, top):
    original, g = near_flow.infer(files, top, prefer_socket=True, adder="auto", case_style="parallel",
                                  parameters={}, include_dirs=(), defines=())
    require(g is not None and hybrid_domains.partition(g)["mode"] == "mixed",
            "no selected mixed readout with a separate write deck")
    g.program_rom.update(hex=True, balanced=True)
    return original, g


def _frame(plan, *, grid):
    from collections import Counter

    if grid is None:
        yield weave3.floorplan(plan)
    else:
        nx, nz, nc = grid
        groups = weave3._groups(plan.c)
        sizes = Counter(groups.get(n, 0) for row in plan.rows for n in row)
        # The fixed router accepts a count of complete construction chunks.
        # Never round inward and accidentally drop a partial far-edge band.
        width, depth = 16*((2*nx+15)//16), 16*((2*nz+18+15)//16)
        yield weave3.Frame(width, depth, tuple(grid), weave3._partition(nx, nz, sizes), 0, 18)


def _receiver(chip, g):
    """Exercise the real physical isolation rules, including both reference extremes."""
    from rededa.pnr import program_rom

    info = chip.program_rom
    shape = program_rom.Shape.pins(info)
    installed = tuple(g.program_rom["words"])
    require(hex_program.decode(chip.blocks, info) == installed, "unreadable parked voltage table")
    prototype = chip.blocks.copy()
    for word in (0, (1 << shape.width) - 1):
        contents = (word,) * shape.depth
        for point, raw in hex_program.edits(info, contents):
            if raw == "air":
                prototype.pop(point, None)
            else:
                prototype[point] = raw
        require(hex_program.decode(prototype, info) == contents, "unreadable extreme voltage table")
    return dict(words=shape.depth, bits=shape.width, images=3, controls=shape.address_bits)


def _snapshot(chip, physical, folder, top):
    """Save a diagnostic voxel model for independent setup and readout analysis."""
    from rededa.export import dump

    folder.mkdir(exist_ok=False)
    fields = ("inputs", "outputs", "registers", "clock", "stages", "events", "cells", "vias",
              "low", "high", "size", "program_rom", "pads", "oscillator", "near_banks",
              "bank_clock", "ingress_stages", "distributed_io", "clock_link", "ticket_objective",
              "initial_state", "idle_state")
    layout = {name: getattr(chip, name) for name in fields if getattr(chip, name, None) is not None}
    layout.update(top=top, format="weave/3", clusters=chip.plan.c.cluster_report,
                  blocks=[[*p, state, chip.tags[p], chip.classes[p]] for p, state in chip.blocks.items()])
    dump(folder / "layout.json", layout)
    dump(folder / "report.json", dict(purpose="unqualified-routing-diagnostic",
                                      cts=physical.stats["cts"], blocks=len(chip.blocks)))
    return {name: digest(folder / name) for name in ("layout.json", "report.json")}


def run(files, top, folder, *, grid=None, selection=None, max_extra=4, separation=6, lift=.75,
        column=None, four_sided=False, edge=False, tight=False, lead=-30, bank_lift=0, protect=0,
        taps=None, permute=False, folded=False, repairs=None, cap=96, shelves=None, pressure=1.0,
        critical=0, cached=None, interleave=False, south=False, north=None, copper=None,
        snapshot=False, price_clock=False, lane_weight=None):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    require(not grid or len(grid) == 3 and min(grid) >= 1, "invalid trial grid")
    settings = dict(grid=grid, selection=selection, max_extra=max_extra, separation=separation,
                    lift=lift, column=column, four_sided=four_sided, edge=edge, tight=tight,
                    lead=lead, bank_lift=bank_lift, protect=protect, taps=taps, permute=permute,
                    folded=folded, repairs=repairs, cap=cap, shelves=shelves, pressure=pressure,
                    critical=critical, cached=cached, interleave=interleave, south=south,
                    north=north, copper=copper, snapshot=snapshot, price_clock=price_clock,
                    lane_weight=lane_weight)
    require(shelves is None or selection is None, "only one capture policy can be active")
    require(not south or (interleave and taps is None),
            "fixed south collection cannot use interior taps")
    require(cached is None or (repairs is not None and cached == Path(cached).name and
            cached.startswith("screen-") and (folder.parent / cached / "mesh").is_dir()),
            "expected a sibling physical screen for diagnostic reuse")
    row = dict(format="minechip/hybrid-screen-1", settings=settings,
               inputs=[digest(f) for f in files], pdk=digest(PROCESS))
    io.freeze(folder / "settings.json", row, False)
    start = monotonic()
    attempts = []
    try:
        original, g = design(files, top)
        if folded:
            g.program_rom["folded"] = True
        row.update(nodes=len(original.nodes), states=len(original.state_bits))
        tech = weave.load_process(PROCESS)
        opts = near_flow.defaults(optimize.Options(), g)
        with ExitStack() as stack:
            if north is not None or copper is not None:
                row["control_placement"] = stack.enter_context(
                    array_margin.trial(north=north, copper=copper))
            if interleave:
                from . import short_bank_route
                require(not (edge or tight), "choose one lattice for an interleaved bank")
                row["interleaved_bank"] = stack.enter_context(
                    short_bank_route.enable(taps="south" if south else "auto"))
            stack.enter_context(trunk_study.position(lead=lead, lift=bank_lift))
            stack.enter_context(read_tap_study.apply(spread=taps, order=permute))
            if repairs is not None:
                prior = folder.parent / cached / "mesh" if cached is not None else None
                stack.enter_context(mesh_recover.trial(folder / "mesh", repairs=repairs, cap=cap,
                                                       previous_mesh=prior))
            if critical:
                stack.enter_context(slack_study.trial(critical))
            if lane_weight is not None:
                from . import lane_study
                row["lane_moves"] = stack.enter_context(lane_study.optimize(write=lane_weight))
            if protect:
                stack.enter_context(priority_study.reserve(protect))
            stack.enter_context(patch.object(weave3, "frames", partial(_frame, grid=grid)))
            if selection is not None or shelves is not None:
                policy = partial(rank_study.schedule, max_extra=max_extra,
                                 separation=separation, selection=selection, lift=lift,
                                 shelves=shelves, pressure=pressure)
                stack.enter_context(patch.object(clustered, "schedule", policy))
            if column is not None:
                stack.enter_context(shaft_study.aperture(column, four_sided=four_sided))
            if price_clock:
                row["clock_options"] = stack.enter_context(shaft_study.price_clock())
            if edge or tight:
                places = partial(rank_study.register_grid, clearance=not tight, east=True)
                stack.enter_context(patch.object(near_place, "sites", places))
            detail, chip, physical = optimize.search(
                g, tech, opts, attempts, workdir=folder / "abcmap", return_path="auto")
        if interleave:
            require(row["interleaved_bank"]["installed"], "interleaving was not actually instantiated")
        if snapshot:
            row["diagnostic_model"] = _snapshot(chip, physical, folder / "model", top)
        row.update(cost={k: detail[k] for k in (
            "grid", "compute_steps", "ingress_steps", "period_gt", "size", "volume", "blocks",
            "stages", "delay_rt", "wallgrid", "socket_timing", "address_phase", "chunk_fit",
            "die_shape", "wall_timing",
        )}, clock={k: physical.stats["cts"].get(k)
                   for k in ("insertion_rt", "min_half_rt", "skew_rt", "feedback_rt", "readout_rt")},
                   mask=_receiver(chip, g), materials=physical.stats["materials"])
        row["status"] = "SCREENED"
    except (ValueError, TimeoutError, OSError) as exc:
        row.update(status="REJECT", reason=str(exc))
    except BaseException as exc:
        row.update(status="ERROR", reason=type(exc).__name__ + " " + str(exc))
        raise
    finally:
        io.freeze(folder / "candidates.json", attempts, False)
        row.update(seconds=round(monotonic()-start, 3), candidates=digest(folder / "candidates.json"))
        io.freeze(folder / "screen.json", row, False)
        print(row, flush=True)
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--grid", nargs=3, type=int)
    parser.add_argument("--selection", type=int)
    parser.add_argument("--shelves", type=int, nargs="+")
    parser.add_argument("--pressure", type=float, default=1.0)
    parser.add_argument("--critical", type=float, default=0)
    parser.add_argument("--cached")
    parser.add_argument("--interleave", action="store_true")
    parser.add_argument("--south", action="store_true")
    parser.add_argument("--north", type=int)
    parser.add_argument("--copper", type=int)
    parser.add_argument("--snapshot", action="store_true")
    parser.add_argument("--price-clock", action="store_true")
    parser.add_argument("--lane-weight", type=float)
    parser.add_argument("--max-extra", type=int, default=4)
    parser.add_argument("--separation", type=int, default=6)
    parser.add_argument("--lift", type=float, default=.75)
    parser.add_argument("--column", type=int)
    parser.add_argument("--four-sided", action="store_true")
    parser.add_argument("--edge", action="store_true")
    parser.add_argument("--tight", action="store_true")
    parser.add_argument("--lead", type=int, default=-30)
    parser.add_argument("--bank-lift", type=int, default=0)
    parser.add_argument("--protect", type=int, default=0)
    parser.add_argument("--taps", type=int)
    parser.add_argument("--permute", action="store_true")
    parser.add_argument("--folded", action="store_true")
    parser.add_argument("--repairs", type=int)
    parser.add_argument("--cap", type=int, default=96)
    args = vars(parser.parse_args(argv))
    files, top = resolve([args.pop("entry").resolve()])
    trial = run(files, top, **args)
    return 0 if trial["status"] == "SCREENED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
