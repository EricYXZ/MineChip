"""Compile and optionally qualify PicoRV32. Never install into the user's saves."""

from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

from rededa import weave

from .firmware import HERE, TOP, load, programming, sources, write_trace
from .simulate import run

AUTO_EDGES = 62
GRID = (284, 274, 32)
COMPACT_GRID = (218, 214, 32)
CLUSTERED_GRID = (166, 159, 28)
PROOF_TIMEOUT_MS = 1200000
PHYSICAL = dict(
    topology="grid",
    mapper="parity",
    schedule="banked",
    objective="quiet",
    lamp_panel="4x6",
    clock_source="ring",
    cts="htree",
    cycle="capture",
    seed=17,
    iters=549,
    effort="fast",
    activity_edges=64,
)
COMPACT = dict(
    PHYSICAL,
    mapper="compact",
    schedule="compact",
    objective="wallclock",
    escape=3,
    iters=2865,
)
CLUSTERED = dict(
    {k: v for k, v in COMPACT.items() if k != "lamp_panel"},
    schedule="clustered",
    iters=1190,
    base=104,
    activity_edges=0,
    max_peak_per_gt=7268,
)


def manual():
    # Program four real instructions and hold off the first memory handshake.
    return programming(load(HERE / "ram.S")) + [4] * 2 + [12] * 2 + [4] * 22


def project(*, compact=False, clustered=False):
    """Portable workbench sources, settings and complete manual pin sequence."""
    profile = CLUSTERED if clustered else COMPACT if compact else PHYSICAL
    options = {f"--{k.replace('_', '-')}": str(v) for k, v in profile.items()}
    if clustered:
        options["--bare"] = "true"
    options.update(
        {
            "--macro": "logic",
            "--case-style": "parallel",
            "--return-path": "critical",
            "--grid": "x".join(map(str, CLUSTERED_GRID if clustered else COMPACT_GRID if compact else GRID)),
            "--power-on": "true",
            "--auto-edges": str(AUTO_EDGES),
            "--timeout-ms": str(PROOF_TIMEOUT_MS),
        }
    )
    files = [dict(name=f.name, text=f.read_text(encoding="utf8"), directory=".") for f in sources()]
    csv = "inputs\n" + "".join(f"{pins:08b}"[::-1] + "\n" for pins in manual())
    bundle = dict(files={}, traceName="switches.csv", trace=base64.b64encode(csv.encode()).decode())
    return (
        json.dumps(
            dict(
                format="minechip/rtl-project-1",
                top=TOP,
                active=2,
                sources=files,
                options=options,
                includes=[],
                trace="",
                bundle=bundle,
            ),
            indent=2,
        )
        + "\n"
    )


def verify_firmware():
    for pins, expected in (
        ([0] * AUTO_EDGES, [(13, 0xA5), (22, 0x5A), (61, 0xFF)]),
        (manual(), [(48, 0x321), (60, 0x322)]),
    ):
        rows = run(pins)
        writes = [(r.cycle, r.data) for r in rows if r.event == "store" and r.address == 0x200]
        if writes != expected or any(r.trap for r in rows):
            raise ValueError(f"unexpected test firmware behavior: {writes}")


def stacked_route():
    """Select the archived dual-grid route without changing historical presets."""
    import hashlib

    path = HERE / "evidence" / "stacked"
    route = path / "route.json"
    signed = json.loads((path / "signoff.json").read_bytes())
    digest = hashlib.sha256(route.read_bytes()).hexdigest()
    if digest != signed["bindings"]["route.json"]:
        raise ValueError("stacked floorplan differs from its signed coordinates")
    return route


def build(out, *, floorplan=None, world=False, runs=2, compact=False, clustered=False):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("choose an empty output directory")
    verify_firmware()
    trace = out / "switches.csv"
    write_trace(trace, manual())
    physical = dict(CLUSTERED if clustered else COMPACT if compact else PHYSICAL, repair="split")
    if floorplan:
        # A build's route.json already contains the activity-optimized
        # contacts. A second trim pass would change the recorded geometry.
        physical["floorplan"] = str(Path(floorplan).resolve())
        physical["activity_edges"] = 0
    else:
        physical["grid"] = CLUSTERED_GRID if clustered else COMPACT_GRID if compact else GRID
    return weave.build(
        sources(),
        top=TOP,
        out=out,
        macro="logic",
        frontend="native",
        proof_engine="redproof-native",
        case_style="parallel",
        adder="auto",
        physical=physical,
        display=not clustered,
        trace=trace,
        auto_edges=AUTO_EDGES,
        power_on=True,
        return_path="auto" if clustered and floorplan else "critical",
        timeout_ms=PROOF_TIMEOUT_MS,
        offline=not world,
        install=False,
        runs=runs,
        world_name="MineChip  ·  PicoRV32  |  32 位红石处理器",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--out", type=Path)
    target.add_argument(
        "--write-project", action="store_true", help="refresh the portable RTL project"
    )
    parser.add_argument("--floorplan", type=Path, help="replay a matching MineChip route.json")
    version = parser.add_mutually_exclusive_group()
    version.add_argument(
        "--compact",
        action="store_true",
        help="use the compact mapper, wordlines and tiered H-trees",
    )
    version.add_argument(
        "--clustered", action="store_true",
        help="extract near-memory decks and optimize the registered logic by cluster",
    )
    version.add_argument(
        "--stacked", action="store_true",
        help="rebuild the nine-layer write deck and copper control die from the signed route",
    )
    parser.add_argument("--world", action="store_true", help="run isolated Java 26.4 acceptance")
    parser.add_argument("--runs", type=int, default=2, choices=range(1, 21))
    options = vars(parser.parse_args())
    if options.pop("stacked"):
        if options["floorplan"] or options["write_project"]:
            parser.error("--stacked selects a published floorplan and requires --out")
        options.update(clustered=True, floorplan=stacked_route())
    if options.pop("write_project"):
        suffix = "_clustered" if options["clustered"] else "_compact" if options["compact"] else ""
        name = f"pico_board{suffix}.minechip"
        (HERE / name).write_bytes(project(compact=options["compact"], clustered=options["clustered"]).encode("utf8"))
    else:
        result = build(**options)
        print(result["closure"]["status"], result["directory"])
