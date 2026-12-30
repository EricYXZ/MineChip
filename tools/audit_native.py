"""Run the native acceptance projects, allowing only the C++ router.

This is an experiment on trusted repository inputs, not a sandbox. It checks
the Python import and subprocess paths, starts no game, and writes only into
a fresh workspace. Optionally compare the new layout to a closed release.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
FORBIDDEN = {"pysat", "pyslang", "z3", "pyosys"}


def required(test, reason):
    if not test:
        raise ValueError(reason)


def watch(events, portable=None):
    def examine(event, args):
        if event == "import":
            name = str(args[0]).partition(".")[0]
            required(name not in FORBIDDEN, "comparison module imported: " + name)
        if event in ("os.system", "os.exec", "os.spawn", "os.posix_spawn"):
            raise ValueError("unexpected process helper: " + event)
        if event != "subprocess.Popen":
            return
        command = args[1]
        if isinstance(command, str) and os.name == "nt":
            # CPython reports the joined CreateProcess command line on Windows.
            command = [arg.strip('"') for arg in shlex.split(command, posix=False)]
        required(isinstance(command, (tuple, list)), "unstructured process invocation")
        argv = list(map(str, command))
        if Path(argv[0]).name.lower() == "wsl.exe":
            required(argv[1:4] == ["-d", "Ubuntu", "--"], "unexpected subsystem")
            argv = argv[4:]
            if argv[:3] == ["nice", "-n", "9"]:
                argv = argv[3:]
        tool = Path(argv[0]).name.removesuffix(".exe")
        if portable and tool in portable:
            path, digest = portable[tool]
            required(
                len(argv) == 1
                and Path(argv[0]).is_absolute()
                and Path(argv[0]) == path
                and (args[0] is None or Path(args[0]) == path)
                and not path.is_symlink()
                and sha(path) == digest,
                "unexpected portable router or altered binary",
            )
            events[tool] += 1
        elif tool in ("clang++", "g++"):
            required(
                len(argv) == 6
                and argv[1:3] == ["-O3", "-std=c++17"]
                and argv[3] == "-o"
                and Path(argv[5]).name == "compact.cpp"
                and Path(argv[5]).parent == Path(argv[4]).parent
                and re.fullmatch(r"router-[a-zA-Z0-9_]+", Path(argv[5]).parent.as_posix())
                and re.fullmatch(r"compact-[0-9a-f]{20}(\.exe)?", Path(argv[4]).name),
                "unexpected compilation command",
            )
            required(
                (Path(args[2]) / argv[5]).read_bytes()
                == (ROOT / "src/rededa/native" / "compact.cpp").read_bytes(),
                "router source differs",
            )
            events["compiler"] += 1
        else:
            required(
                len(argv) == 1 and re.fullmatch(r"compact-[0-9a-f]{20}", tool),
                "unexpected subprocess " + tool,
            )
            events[tool.split("-")[0]] += 1

    return examine


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def check(folder, designs):
    from rededa import closure

    report = read(folder / "report.json")
    frozen = read(folder / "closure.json")
    proof = read(folder / "formal/equivalence.json")
    recipe = read(folder / "recipe.json")
    required(
        frozen["status"] == "LAYOUT_PROVED"
        and proof["status"] == "PROVED"
        and frozen["drc"] == frozen["lvs"] == "PASS"
        and recipe["frontend"] == "native"
        and recipe["proof_engine"] == proof["proof_engine"] == "redproof-native",
        f"unexpected proof or route at {folder.name}",
    )
    required(not (folder / "formal/proof.smt2").exists(), "SMT evidence present")
    required(
        closure.gate(folder)["physical_graph_sha256"] == proof["physical_graph_sha256"],
        "different graph after re-extraction",
    )
    designs[folder.name] = dict(
        top=recipe["top"],
        status=frozen["status"],
        engine=proof["proof_engine"],
        bits=proof["checked_bits"],
        blocks=report["blocks"],
        period_gt=frozen["timing"].get("oscillator_gt"),
        rtl_sha256=proof["rtl_sha256"],
        physical_sha256=frozen["physical_graph_sha256"],
        placement_sha256=sha(folder / "place.mcfunction"),
    )


def compare_release(board, release, extra=()):
    closed = read(release / "closure.json")
    required(closed["status"] == "CLOSED", "expected a game-qualified reference")
    names = (
        "physical.json",
        "place.mcfunction",
        "osc.json",
        "states.json",
        "vectors.json",
        "netlist.json",
        "pin-map.json",
        "layout.json",
        "route.json",
        *extra,
    )
    required(sha(release / (closed["top"] + ".zip")) == closed["archive_sha256"], "world changed")
    for name in names:
        required(sha(board / name) == sha(release / name), "rebuild differs in " + name)
    return dict(status="PASS", files=len(names), archive_sha256=closed["archive_sha256"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--release", type=Path, help="compare final geometry with this closed board"
    )
    parser.add_argument("--only", choices=["logic", "pdk", "board", "vex", "flash", "snake"])
    args = parser.parse_args()
    required(
        not args.release or args.only in (None, "board", "vex", "flash", "snake"), "--release requires a board test"
    )
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    required(not any(out.iterdir()), "choose an empty workspace")
    os.environ.update(MINECHIP_WORKSPACE=str(out), OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
    calls = Counter()
    required(not FORBIDDEN.intersection(sys.modules), "comparison module loaded before audit")
    portable = {}
    sys.addaudithook(watch(calls, portable))
    if os.environ.get("MINECHIP_PORTABLE_ROUTERS"):
        from rededa.toolchain import bundled_helper

        for name in ("compact",):
            path = bundled_helper(name)
            required(path is not None, "missing native router")
            portable[name] = path, sha(path)
    from minechip import cli, technology
    from minechip.paths import ROOT as workspace
    from rededa import studio

    required(workspace == out, "workspace initialized before the audit")
    designs = {}
    receipt = dict(format="minechip/native-audit-1", designs=designs)
    if args.only in (None, "pdk"):
        base = ["--out", str(out / "pdk")]
        required(technology.main(base) == 0, "PDK generation failed")
        required(
            technology.main([*base, "--check", "--reprove", "--proof-engine", "redproof-native"])
            == 0,
            "PDK reproof failed",
        )
        receipt["pdk"] = dict(
            status="PASS",
            memory=len(read(out / "pdk/memory-pdk/library.json")["masters"]),
            cells=len(read(out / "pdk/pdk/cells/book.json")["cells"]),
        )
    if args.only in (None, "logic"):
        cases = [
            ("full_adder", []),
            ("clocked/bcd_counter", ["--clock-source", "ring"]),
            ("memory/rom/hex_font16", []),
            ("memory/sram/odd_sram", []),
            ("macros/rtl/digit_history", ["--auto-edges", "96"]),
            ("processor/behavioral_cpu", ["--cycles", "188", "--auto-edges", "186"]),
        ]
        for name, extra in cases:
            source = EXAMPLES / (name + ".sv")
            target = out / source.stem
            cmd = [
                str(source),
                "--offline",
                "--effort",
                "fast",
                "--mapper",
                "factor",
                "--out",
                str(target),
                *extra,
            ]
            required(cli.main(cmd) in (None, 0), "failed to build " + name)
            check(target, designs)
        command = studio.project_args("full_adder", studio.options({}))
        required(command[command.index("--frontend") + 1] == "native", "wrong studio frontend")
        receipt["studio_frontend"] = "native"
    if args.only in (None, "board"):
        from examples.falling import build, well8

        baseline = out / "well8-base"
        board = out / "well8"
        build.build(baseline, wide=True, baseline=True)
        check(baseline, designs)
        build.build(board, wide=True, checkpoint=baseline / "route.json")
        check(board, designs)
        for mode, patches in [("boot", None), ("programmed", well8.PATCHED)]:
            trace = out / mode
            summary = well8.generate(trace, patches=patches)
            receipt[mode] = dict(
                edges=summary["rising_edges"], trace_sha256=sha(trace / "simulation.log")
            )
        if args.release:
            receipt["match"] = compare_release(board, args.release)
    if args.only == "vex":
        from examples.vexriscv import chip, replay

        proof = out / "vex-phase"
        baseline = out / "vex8-base"
        board = out / "vex8"
        receipt["phase"] = chip.prove(proof)
        chip.build(baseline, baseline=True, proof=proof)
        check(baseline, designs)
        chip.build(board, checkpoint=baseline / "route.json", proof=proof)
        check(board, designs)
        actual = replay.audit(board)
        required(actual["status"] == "PASS" and actual["mode"] == "layout", "RTL comparison failed")
        receipt["board"] = dict(
            state_bits=actual["state_bits"],
            lamps=actual["lamps"],
            top=actual["top"],
        )
        if args.release:
            receipt["match"] = compare_release(
                board,
                args.release,
                (
                    "phase/binding.json",
                    "phase/cover.json",
                    "phase/state-map.json",
                    "phase/projected.sv",
                    "phase/original/redproof.trace",
                    "phase/projection/redproof.trace",
                ),
            )
    if args.only == "snake":
        from examples.snake import build as chip, machine
        from minechip import flash
        from rededa import delivery

        proof, board = out / "snake-proof", out / "snake"
        print("Regenerating original and projected proofs", flush=True)
        receipt["phase"] = chip.prove(proof)
        required(machine.encoded() == machine.MACHINE.read_bytes(), "desktop netlist differs")
        print("Synthesizing and routing fresh 16x16 circuit", flush=True)
        chip.build(board, proof=proof)
        check(board, designs)
        frozen = read(board / "closure.json")
        socket = frozen["program_rom"]["socket"]
        required(
            frozen["lamp_panel"]["size"] == [16, 16]
            and frozen["program_rom"]["read_bits"] == 2048
            and frozen["program_rom"]["used_data_bits"] == list(range(32))
            and socket["status"] == "PROVED"
            and socket["checked_bits"] == 872
            and socket["free_instruction_bits"] == 32
            and socket["cpu_sha256"] == receipt["phase"]["projected_sha256"],
            "missing 16x16 hardware, 64x32 ROM or free-instruction proof",
        )
        sheet = delivery.audit(board)
        receipt["hardware"] = dict(
            cpu_sha256=socket["cpu_sha256"],
            socket=socket,
            files=sheet["files"],
            lamp_panel=frozen["lamp_panel"]["size"],
            stable_state_q=receipt["phase"]["projected_q"],
            routers={k: digest for k, (_, digest) in portable.items()},
        )
        if args.release:
            receipt["match"] = compare_release(board, args.release, (
                "phase/binding.json", "phase/projected.sv", "phase/state-map.json",
                "program-rom.json", "firmware/program.hex", "firmware/program.bin",
                "exports/vex_snake.litematic", "exports/vex_snake.nbt",
                "exports/vex_snake-structures.zip",
            ))
        print("Re-burning cached.S without routing or resynthesis", flush=True)
        changed = out / "cached"
        before = dict(calls)
        flash.burn(board, EXAMPLES / "snake/cached.S", changed)
        update = receipt["reflash"] = flash.verify_burn(board, changed)
        required(
            before == dict(calls)
            and update["changed_bits"] == 345 and update["mask_torches"] == 435
            and update["cpu_sha256"] == socket["cpu_sha256"]
            and update["program_sha256"] == read(EXAMPLES / "snake/evidence/firmware.json")["program_sha256"],
            "unexpected routing or incorrect physical ROM burn",
        )
    if args.only == "flash":
        from examples.vexrom import flash_chip as chip
        from minechip import flash
        from rededa import delivery

        proof, board = out / "socket-proof", out / "flash8"
        receipt["phase"] = chip.prove(proof)
        chip.build(board, proof=proof)
        check(board, designs)
        sheet = delivery.audit(board)
        closed = read(board / "closure.json")
        required(closed["program_rom"]["socket"]["status"] == "PROVED", "unproved bus")
        required(closed["program_rom"]["used_data_bits"] == list(range(32)), "unused ROM wire")
        receipt["hardware"] = dict(
            cpu_sha256=receipt["phase"]["projected_sha256"],
            socket=closed["program_rom"]["socket"],
            timing=closed["program_rom"]["all_masks_timing"],
            files=sheet["files"],
        )
        if args.release:
            receipt["match"] = compare_release(board, args.release, (
                "phase/binding.json", "phase/projected.sv", "phase/state-map.json",
                "program-rom.json", "firmware/program.hex", "firmware/program.bin",
                "exports/vex_flash8.litematic", "exports/vex_flash8.nbt",
                "exports/vex_flash8-structures.zip",
            ))
        changed = out / "paired"
        flash.burn(board, ROOT / "examples/vexrom/paired.S", changed)
        receipt["reflash"] = flash.verify_burn(board, changed)
        required(receipt["reflash"]["cpu_sha256"] == receipt["hardware"]["cpu_sha256"]
                 and receipt["reflash"]["changed_bits"] == 229, "incorrect physical reflash")
    required(not FORBIDDEN.intersection(sys.modules), "comparison module was loaded")
    receipt.update(status="PASS", subprocesses=dict(calls))
    (out / "native-audit.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf8")
    print("PASS |", out / "native-audit.json", flush=True)


if __name__ == "__main__":
    main()
