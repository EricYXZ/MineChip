"""Blind single-launch 31-word diagnostics, independent of any promotion protocol.

prepare freezes and replays the non-scoring physical quote and both pin tables.
observe accepts one immutable attempt per side. replay never launches Java.
The binary electrical counterexample is mandatory even if a single physical
ordering misses a hazard. No timing mode or promotion is available here.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import shutil

from tools.weave3_micro.meter import digest, require

from . import byte_lab_arm as arm, byte_lab_cold as chain, byte_lab_trace as delta
from . import byte_rf_observe_board as wires, byte_rf_observe_trace as trace
from . import byte_rf_quote as quote, byte_rf_study as study, cold, lab_io as io, meter

FORMAT = "minechip/native-file-observation-1"


def _files(folder):
    result = {}
    require(folder.is_dir() and not folder.is_symlink(), "missing or linked evidence directory")
    for p in sorted(folder.rglob("*")):
        require(
            not p.is_symlink() and not getattr(p, "is_junction", lambda: False)(),
            "linked evidence input",
        )
        if p.is_file():
            result[p.relative_to(folder).as_posix()] = digest(p)
        else:
            require(p.is_dir(), "unsupported evidence entry")
    require(result, "empty observation input")
    return result


def _copy(source, target):
    source = Path(source)
    require(not target.resolve().is_relative_to(source.resolve()), "nested observation output")
    files = _files(source)
    for name in files:
        dst = target / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        require(not dst.exists(), "refusing to replace a prior observation input")
        shutil.copyfile(source / name, dst)
    require(files == _files(target), "input changed during staging")


def _binding(root):
    folder = root / "inputs"
    pair = io.read(folder / "pair" / "result.json")
    candidate = folder / "candidate"
    native = io.read(candidate / "result.json")
    s = study.spec(native["specification"])
    phases = wires.workload(s, pair["selected_operations"])
    profiles = pair["profiles"]
    require(
        pair["format"] == "minechip/voltage-file-quote-1"
        and pair["status"] == "REJECT"
        and pair["admission"] == "DEFER"
        and pair["scored"] is False
        and pair["java"] is False
        and pair["schedule_half_gt"] == wires.HALF_GT
        and pair["original"] == digest(candidate / "result.json")
        and pair["voltage_proof"] == native["proof"]
        and native["status"] == "SCREENED"
        and native["proof"]["status"] == "PROVED"
        and pair["binary_proof"]["free_state_bits"] == native["proof"]["state_bits"] == s.state_bits
        and len(profiles) == 2
        and pair["physical_write_pulse_rt"] == 4,
        "not the independently proved symmetric 512 GT comparison",
    )
    for reverse, row in enumerate(profiles):
        b, v = row["binary"], row["extended_voltage"]
        require(
            b["reverse"] is bool(reverse)
            and b["status"] == "REJECT"
            and b["unsettled"] == 0
            and b["extra_driver_edges"] > 0
            and b["windows"] == 2 * s.state_bits
            and b["controls_sha256"] == io.sha(pair["selected_operations"]),
            "missing W3 counterexample, aperture or event order",
        )
        require(
            v["reverse"] is bool(reverse)
            and v["status"] == "SCREENED"
            and v["span_gt"] == wires.HALF_GT
            and v["windows"] * 4 == b["windows"]
            and v["controls_sha256"] == b["controls_sha256"]
            and v["operations"] == b["operations"] == len(pair["selected_operations"])
            and v["trace_sha256"] == row["voltage_trace_sha256"]
            and not (v["pending"] or v["errors"] or v["warnings"]),
            "voltage counterpart was unqualified or used a different schedule",
        )
    return s, pair, phases


def _setup(root, side, *, replay):
    spec, receipt, phases = _binding(root)
    board = wires.Board(side, spec, receipt)
    vectors = [p.pins for p in phases]
    current, bounds, air = cold._stage(board.fixture, vectors)
    config = trace.settings(board)
    probes = board.comparators + board.locks
    if side == "B":
        current, script, protocol = arm.arm(board, current, air)
    else:
        _, script = io.source(current, probes, air, observe=True)
        protocol = dict(format="minechip/locked-register-startup-1", gates=sorted(board.arm))
    placement, actual = io.source(current, probes, air, observe=True)
    require(
        actual == script
        and [line for line in script.splitlines() if line.startswith("observe ")]
        == ["observe " + p.drive for p in phases]
        and not any(line.startswith(("test ", "program ")) for line in script.splitlines())
        and len(phases) * (config["maxTicks"] + 1) < config["vectorSprintLimit"],
        "foreign actuator, expected output or incomplete GT trace",
    )
    contacts = dict(
        q=sorted(board.q.items()),
        guards=sorted(board.electrodes.items()),
        drivers=board.drivers,
        sockets=board.sockets,
        probes=probes,
    )
    header = dict(
        format=FORMAT,
        side=side,
        installation=protocol,
        config=config,
        base=io.BASE,
        game="Java 26.4",
        measured=False,
        scored=False,
        admission="DEFER",
        contacts=contacts,
        material=board.material,
        pins=board.inputs,
        lamps=board.outputs,
        phases=len(phases),
        frames=1 + len(phases) * wires.HALF_GT,
        transactions=len(receipt["selected_operations"]),
        controls_sha256=io.sha(receipt["selected_operations"]),
        vectors_sha256=io.sha(vectors),
        script_sha256=io.sha(script),
        placement_sha256=io.sha(placement),
        signature=io.identity(current),
    )
    io.freeze(root / f"binding-{side}.json", header, replay)
    return board, phases, current, bounds, air, config, script, protocol


def _manifest(root):
    return dict(
        format=FORMAT,
        base=io.BASE,
        game="Java 26.4",
        scored=False,
        admission="DEFER",
        inputs=_files(root / "inputs"),
        bindings={s: digest(root / f"binding-{s}.json") for s in "AB"},
    )


def prepare(root, pair=None, candidate=None, *, replay=False):
    root = Path(root)
    if not replay:
        root.mkdir(parents=True, exist_ok=False)
    try:
        base = root / "inputs"
        if not replay:
            _copy(pair, base / "pair")
            _copy(candidate, base / "candidate")
        quote.run(base / "pair", base / "candidate", replay=True)
        for side in "AB":
            _setup(root, side, replay=replay)
        a, b = (io.read(root / f"binding-{s}.json") for s in "AB")
        require(
            all(
                a[k] == b[k]
                for k in (
                    "controls_sha256",
                    "vectors_sha256",
                    "phases",
                    "transactions",
                    "frames",
                    "base",
                    "game",
                )
            )
            and {k: v for k, v in a["config"].items() if k != "levelTrace"}
            == {k: v for k, v in b["config"].items() if k != "levelTrace"},
            "asymmetric measurement inputs",
        )
        return io.freeze(root / "plan.json", _manifest(root), replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                root / "prepare-failed.json",
                dict(
                    kind=type(exc).__name__, reason=io.public(exc), scored=False, admission="DEFER"
                ),
                False,
            )
        raise


def _verify(raw, setup, tracker):
    board, phases, current, bounds, air, config, _, _ = setup
    launch = io.read(raw / "launch.json")
    required = {"level.dat"} | {f"r.{x // 32}.{z // 32}.mca" for x, z in cold.chunks(bounds)}
    require(
        launch["source"] is None
        and set(launch["saved"]) == required
        and all(re.fullmatch("[a-f0-9]{64}", h) for h in launch["saved"].values()),
        "missing material save or preloaded world",
    )
    sources = io.source(current, tracker.probes, air, observe=True)
    row = io.validate(
        raw,
        current,
        f"file_{board.side}_0",
        sources,
        config,
        len(cold.chunks(bounds)),
        reload=False,
    )
    snapshot = chain._image(board, phases, current, 0)
    obs = chain._measure(raw, current, config, row["chunks"], 0, air, snapshot, tracker)
    material, signals = cold._decode(io.read(raw / "anvil.json"), bounds)
    final, wanted = snapshot(len(phases) - 1)
    meter.check_image(material, final, "parked file")
    image_sha = cold.state_hash(material, signals)
    require(
        image_sha == launch["anvil_crosscheck"]
        and signals == {p: wanted[p] for p in board.comparators},
        "changed saved comparator or material",
    )
    if board.side == "B":
        sampled = {key: signals[p] for key, p in board.q.items()}
        scale = 4
    else:
        sampled = {key: int(bool(delta._value(material[p]) & 15)) for key, p in board.q.items()}
        scale = 1
    words = tuple(
        sum(sampled[r, j] << (scale * j) for j in range(board.width // scale))
        for r in range(board.depth)
    )
    require(words == phases[-1].words, "native per-register state differs from final memory")
    ok = (
        not obs["all_extra_edge_pairs"]
        and not obs["all_outside_capture_edges"]
        and obs["physical"]["status"] == "OBSERVED"
    )
    status = ("PASS" if row["clean"] else "INVALID") if ok else "REJECT"
    return dict(
        **row,
        **obs,
        status=status,
        saved=launch["saved"],
        image_sha256=image_sha,
        saved_blocks=len(material),
        saved_comparators=len(signals),
        words=words,
        pending_block_or_fluid_ticks=0,
    )


def observe(root, side, *, replay=False):
    root = Path(root)
    require(side in ("A", "B"), "unknown technology")
    io.freeze(root / "plan.json", _manifest(root), True)
    folder = root / side
    if not replay:
        folder.mkdir(exist_ok=False)
    raw, failed, result = folder / "raw", folder / "failed.json", folder / "result.json"
    tracker = None
    prev = None
    if replay:
        require(failed.is_file() != result.is_file(), "missing or ambiguous original outcome")
        if failed.is_file():
            prev = io.read(failed)
            require(
                prev["original"] == (_files(raw) if raw.is_dir() and any(raw.iterdir()) else {})
                and prev["plan_sha256"] == digest(root / "plan.json"),
                "changed original failure or configuration",
            )
    try:
        setup = _setup(root, side, replay=True)
        board, phases, current, bounds, _, config, script, protocol = setup
        if not replay:
            io.capture(raw, current, f"file_{side}_0", script, config, bounds=bounds)
        elif prev and (
            not (raw / "launch.json").is_file()
            or io.read(raw / "launch.json").get("launch_error") is not None
        ):
            return prev
        if side == "B":
            startup = arm.startup(raw, board, phases[0], protocol)
            io.freeze(folder / "startup.json", startup, replay)
        tracker = trace.Tracker(raw, board, phases)
        take = _verify(raw, setup, tracker)
        require(
            not prev and {p.name for p in folder.iterdir() if p.is_dir()} == {"raw"},
            "unreported launch or earlier failure",
        )
        return io.freeze(
            result,
            dict(
                format=FORMAT,
                side=side,
                status=take["status"],
                admission="DEFER",
                scored=False,
                mode="single blind install",
                plan_sha256=digest(root / "plan.json"),
                startup_sha256=digest(folder / "startup.json") if side == "B" else None,
                take=take,
            ),
            replay,
        )
    except Exception as exc:
        failure = dict(
            format=FORMAT,
            side=side,
            status="FAILED",
            scored=False,
            admission="DEFER",
            plan_sha256=digest(root / "plan.json"),
            reason=io.public(exc),
            kind=type(exc).__name__,
            progress=tracker.summary() if tracker else None,
            original=_files(raw) if raw.is_dir() and any(raw.iterdir()) else {},
        )
        if not replay:
            io.freeze(failed, failure, False)
        elif prev is not None:
            return io.freeze(failed, failure, True)
        raise


def replay(root):
    root = Path(root)
    plan = prepare(root, replay=True)
    require(
        {p.name for p in root.iterdir() if p.is_dir()} <= {"A", "B", "inputs"},
        "unknown trial or input directory",
    )
    results = {side: observe(root, side, replay=True) for side in "AB" if (root / side).exists()}
    ids = [r["take"]["take"] for r in results.values() if "take" in r]
    require(len(ids) == len(set(ids)), "reused launch identifier")
    return dict(
        format=FORMAT,
        admission="DEFER",
        scored=False,
        plan=plan,
        observations={s: r["status"] for s, r in results.items()},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    make = actions.add_parser("prepare")
    for name in ("root", "pair", "candidate"):
        make.add_argument(name, type=Path)
    take = actions.add_parser("observe")
    take.add_argument("root", type=Path)
    take.add_argument("side", choices=["A", "B"])
    actions.add_parser("replay").add_argument("root", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        result = prepare(args.root, args.pair, args.candidate)
        print(result["format"], result["bindings"], "DEFER", flush=True)
    elif args.action == "observe":
        result = observe(args.root, args.side)
        print(args.side, result["status"], result["take"]["physical"], flush=True)
    else:
        print(replay(args.root)["observations"], "DEFER", flush=True)


if __name__ == "__main__":
    main()
