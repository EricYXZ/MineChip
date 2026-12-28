"""Assemble a 64-word RV32I image and place a physical VexRiscv + ROM board.

The original upstream CPU, the explicit two-state target, and the specialized
structural RTL have separate identities. The world runs only the projected
physical CPU, with real Wishbone writes and no frame generator in the client.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from rededa import program_cut, weave
from examples.falling.build import programming_trace
from examples.falling.well8 import PATCHED

from .source import ADDRESS_Q, DEFINES, TOP, open_sources, sources, words
from .assembler import SOURCE, assemble

EDGES = 94


def prove(out):
    return program_cut.certify(sources(), open_sources(), TOP, out, words=words(),
                               address=ADDRESS_Q, defines=DEFINES)[1]


def build(out, *, proof=None, baseline=False, checkpoint=None, grid=None, seed=17, wall_phases=4):
    """Compile a new verified project without touching any Minecraft saves."""
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("choose an empty instruction ROM project directory")
    if grid and checkpoint:
        raise ValueError("supply a starting grid or a completed route, not both")
    if not proof:
        proof = out / "proof-work"
        prove(proof)
    source, binding = program_cut.stage(sources(), open_sources(), TOP, proof, out,
                                       words=words(), address=ADDRESS_Q, defines=DEFINES)
    text = SOURCE.read_bytes()
    image = assemble(text.decode("utf-8-sig"))
    if (out / "phase/program.hex").read_bytes() != image.hex().encode("ascii"):
        raise ValueError("assembly image differs from physical program")
    (out / "phase/well.S").write_bytes(text)
    (out / "phase/well.lst").write_bytes(image.listing().encode("utf-8"))
    if binding["inputs"] != 8 or binding["outputs"] != 128:
        raise ValueError("the board must keep all 8 switches and 128 output lamps")
    trace = out / "program_pins.csv"
    programming_trace(trace, patches=PATCHED, run_edges=11)
    opts = dict(
        mapper="cut4d",
        topology="grid",
        schedule="balanced",
        clock_source="ring",
        cycle="capture",
        cts="buried" if baseline else "htree",
        lamp_panel="8x16",
        seed=seed,
        objective="quiet",
        repair="split",
        shrink_passes=0,
        iters=250,
        effort="normal",
        activity_edges=0 if baseline else EDGES,
        activity_wall_peak=0 if baseline else 4,
        wall_phases=1 if baseline else wall_phases,
    )
    if checkpoint:
        opts["floorplan"] = str(Path(checkpoint).resolve())
    else:
        opts["grid"] = grid or (96, 96, 18)
    return weave.build(
        source,
        top=TOP,
        out=out,
        offline=True,
        macro="logic",
        case_style="parallel",
        frontend="native",
        proof_engine="redproof-native",
        physical=opts,
        auto_edges=EDGES,
        power_on=True,
        return_path="column" if baseline else "critical",
        trace=trace,
        timeout_ms=600000,
        world_name="MineChip  ·  余烬井  8×16  |  VexRiscv + ROM",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--prove-only", action="store_true", help="derive a reusable proof directory"
    )
    parser.add_argument("--proof", type=Path, help="replay a prior proof against the pinned source")
    parser.add_argument(
        "--baseline", action="store_true", help="column returns and separate clock trunks"
    )
    parser.add_argument("--checkpoint", type=Path, help="freeze the data routing for an A/B test")
    parser.add_argument("--grid", type=weave._grid)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--wall-phases", type=int, choices=range(1, 5), default=4)
    args = vars(parser.parse_args())
    if args.pop("prove_only"):
        if any(args[k] for k in ("proof", "baseline", "checkpoint", "grid")):
            parser.error("--prove-only requires a new proof directory and no layout options")
        print(prove(args["out"]))
    else:
        result = build(**args)
        print(result["closure"]["status"], result["report"]["cts"])
        print(result["report"]["core"]["chunk_fit"])


if __name__ == "__main__":
    main()
