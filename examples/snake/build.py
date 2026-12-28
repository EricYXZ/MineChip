"""Build one reusable VexRiscv + direction input + 16x16 game controller."""

from __future__ import annotations

import argparse
from pathlib import Path

from examples.snake import cpu
from rededa import open_program, socket_proof, weave

HERE = Path(__file__).resolve().parent
BOARD = HERE / "board.sv"
TOP = cpu.TOP
EDGES = 96
CONTROLS = ("reset", "pause", "up", "right", "down", "left", "wrap", "seed")
PINS = [*CONTROLS, *open_program.DATA]


def sources(rtl_dir=None):
    if rtl_dir is None:
        return [*cpu.sources(), BOARD]
    folder = Path(rtl_dir).resolve(strict=True)
    units = [folder / path.name for path in (cpu.CPU, cpu.PROFILE, BOARD)]
    if any(p.is_symlink() or not p.is_file() or p.resolve().parent != folder for p in units):
        raise ValueError("provide board.sv, profile.sv and VexRiscv_snake.v as ordinary files")
    return units


def prove(out, rtl_dir=None):
    return open_program.certify(
        sources(rtl_dir), TOP, Path(out), address=cpu.ADDRESS_Q, defines=cpu.DEFINES
    )[1]


def play_test(path):
    # Power-on, init MMIO, one step, pause, eat the first fruit, turn down, restart.
    actions = [0] * 22 + [2] * 3 + [0] * 14 + [16] * 17 + [1] * 2 + [0] * 9
    path.write_bytes(
        (
            "drive\n"
            + "".join(
                f"{control:08b}"[::-1] + str(bit) + "\n" for control in actions for bit in (0, 1, 0)
            )
        ).encode("ascii")
    )


def build(
    out,
    *,
    proof=None,
    grid=None,
    seed=17,
    checkpoint=None,
    mapper="cut4d",
    baseline=False,
    bank_order="normal",
    phases=4,
    iters=410,
    edges=EDGES,
    rtl_dir=None,
):
    out = Path(out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("choose a new build directory")
    if proof is None:
        proof = out / "proof-work"
        prove(proof, rtl_dir)
    _, binding = open_program.stage(
        sources(rtl_dir), TOP, proof, out, address=cpu.ADDRESS_Q, defines=cpu.DEFINES
    )
    if binding["inputs"] != 40 or binding["outputs"] != 256:
        raise ValueError("incorrect panel")
    source, _ = socket_proof.factory(out, binding, source=cpu.PROGRAM)
    trace = out / "controller.csv"
    play_test(trace)
    opts = dict(
        mapper=mapper,
        topology="grid",
        schedule="balanced",
        clock_source="ring",
        cycle="capture",
        cts="buried" if baseline else "htree",
        lamp_panel="16x16",
        bank_order=bank_order,
        seed=seed,
        objective="quiet",
        repair="split",
        shrink_passes=0,
        iters=iters,
        effort="fast",
        escape=2,
        activity_edges=0 if baseline else edges,
        activity_wall_peak=0 if baseline else 5,
        wall_phases=1 if baseline else phases,
    )
    if checkpoint:
        opts["floorplan"] = str(Path(checkpoint).resolve())
    else:
        opts["grid"] = grid or (157, 158, 19)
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
        auto_edges=edges,
        auto_inputs="00000000",
        power_on=True,
        return_path="column" if baseline else "critical",
        trace=trace,
        timeout_ms=600000,
        world_name="MineChip  ·  贪吃蛇  16×16  |  VexRiscv",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--prove-only", action="store_true")
    p.add_argument("--proof", type=Path)
    p.add_argument(
        "--rtl-dir", type=Path, help="three edited hardware source units. Re-prove before routing"
    )
    p.add_argument("--grid", type=weave._grid)
    p.add_argument("--checkpoint", type=Path)
    p.add_argument("--seed", type=int, default=17)
    p.add_argument("--mapper", default="cut4d")
    p.add_argument("--baseline", action="store_true")
    p.add_argument("--bank-order", choices=("normal", "rtl", "snake", "vertical"), default="normal")
    p.add_argument("--phases", type=int, default=4)
    p.add_argument("--iters", type=int, default=410)
    p.add_argument("--edges", type=int, default=EDGES)
    args = vars(p.parse_args())
    if args.pop("prove_only"):
        result = prove(args["out"], args["rtl_dir"])
        print(result["status"], result["full_q"], result["projected_q"])
    else:
        result = build(**args)
        print(result["closure"]["status"], result["report"]["core"]["chunk_fit"])


if __name__ == "__main__":
    main()
