"""One non-scoring blind cold read/write trial, isolated from four-launch releases."""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require

from . import byte_lab_board as boards, byte_lab_cold as chain, byte_lab_trace as trace
from . import byte_lab_vectors as v, cold, lab_io as io


def workload():
    # Preserve the full original initial fill, including the known W3
    # negative control at operation six. All rows and all masks are exercised.
    commands = v.operations()[: v.DEPTH]
    commands.extend((0, 7 - r, r, 0) for r in range(v.DEPTH))
    for x in range(16):
        data = sum(((x + 3 * j) % 16) << (4 * j) for j in range(v.LANES))
        commands.append((data, x % 8, x % 8, x))
    for r in range(v.DEPTH):
        data = sum(((7 * r + j + 2) % 16) << (4 * j) for j in range(v.LANES))
        commands.append((data, r, (r + 1) % 8, 15))
    commands.extend((0, 7 - r, r, 0) for r in range(v.DEPTH))
    active = v.apply(commands)
    rows = [v.park((0,) * v.DEPTH), *active, v.park(active[-1].words), v.park(active[-1].words)]
    require(
        len(rows) == 99
        and all(set(c) == {"0", "1"} for c in zip(*(p.lamps for p in rows), strict=True))
        and all({p.data >> (4 * j) & 15 for p in rows} == set(range(16)) for j in range(v.LANES))
        and {p.mask for p in rows} == set(range(16))
        and {p.wa for p in rows if p.rising and p.mask} == set(range(8)),
        "insufficient one-launch observation",
    )
    return rows


def _setup(folder, side, source, replay):
    if not replay:
        source = Path(source)
        require(side in {"A", "B"}, "missing technology")
        for k in ("selection.json", f"board-{side}.json"):
            require(
                (source / k).is_file() and not (source / k).is_symlink(), "unbound material input"
            )
            shutil.copyfile(source / k, folder / k)
    else:
        side = io.read(folder / "header.json")["side"]
    require(side in {"A", "B"}, "unrecognized observer")
    selection = io.read(folder / "selection.json")
    board = boards.Board(side)
    require(
        selection["base"] == io.BASE
        and selection["game"] == "Java 26.4"
        and selection["protocol"] == "asynchronous_direct"
        and selection["boards"][side] == digest(folder / f"board-{side}.json")
        and selection["roles"]["operations_sha256"] == io.sha(v.operations())
        and selection["screen"]["aligned"]["receipt"]["status"] == "DEFER"
        and selection["screen"]["rejected"]["receipt"]["status"] == "REJECT",
        "observation needs the original signed pair and rejected first DAC",
    )
    io.freeze(
        folder / f"board-{side}.json",
        dict(
            contacts=boards.identity(board),
            voxels=[[*p, raw] for p, raw in sorted(board.blocks.items())],
        ),
        True,
    )
    phases = workload()
    vectors = [p.pins for p in phases]
    current, bounds, air = cold._stage(board.fixture, vectors)
    config = trace.settings(board)
    probes = board.comparators + board.locks
    script = io.source(current, probes, air, observe=True)[1]
    require(
        [line for line in script.splitlines() if line.startswith("observe ")]
        == ["observe " + p.drive for p in phases]
        and not any(line.startswith(("test ", "program ")) for line in script.splitlines()),
        "injected expectation or additional actuator",
    )
    header = dict(
        format="minechip/byte-observation-1",
        side=side,
        base=io.BASE,
        game="Java 26.4",
        selection_sha256=digest(folder / "selection.json"),
        config=config,
        scored=False,
        independent_operations=(len(phases) - 3) // 2,
        phases=len(phases),
        pins=board.inputs,
        material_sha256=board.core_hash,
        probes_sha256=io.sha(probes),
        workload_sha256=io.sha(vectors),
        drive_script_sha256=io.sha(script),
    )
    io.freeze(folder / "header.json", header, replay)
    return board, phases, current, bounds, air, config, script


def run(folder, *, source=None, side=None, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    raw = folder / "raw"
    tracker = None
    if replay and (folder / "failed.json").is_file():
        require(not (folder / "result.json").exists(), "failure was replaced with a success")
        failure = io.read(folder / "failed.json")
        require(
            failure["original"] == (io.hashes(raw) if raw.is_dir() else {}),
            "changed original failed capture",
        )
        if not (folder / "header.json").is_file():
            return dict(
                status="FAILED", side="unprepared", scored=False, admission="DEFER", failure=failure
            )
        side = io.read(folder / "header.json")["side"]
        _setup(folder, side, None, True)
        if (
            not raw.is_dir()
            or not (raw / "launch.json").exists()
            or (io.read(raw / "launch.json").get("launch_error") is not None)
        ):
            return dict(
                status="FAILED", side=side, scored=False, admission="DEFER", failure=failure
            )
    try:
        board, phases, current, bounds, air, config, script = _setup(folder, side, source, replay)
        if not replay:
            io.capture(raw, current, f"byte_{board.side}_0", script, config, bounds=bounds)
        tracker = trace.Tracker(raw, board, phases)
        take = chain._verify(raw, board, current, phases, 0, bounds, air, config, None, tracker)
        require(
            not (folder / "failed.json").is_file(), "previously failing data unexpectedly passed"
        )
        require(
            {p.name for p in folder.iterdir() if p.is_dir()} == {"raw"},
            "unreported observation or extra launch",
        )
        return io.freeze(
            folder / "result.json",
            dict(
                format="minechip/byte-observation-1",
                status=take["status"],
                scored=False,
                admission="DEFER",
                side=board.side,
                header_sha256=digest(folder / "header.json"),
                take=take,
            ),
            replay,
        )
    except Exception as exc:
        if replay and (folder / "failed.json").is_file():
            require(
                failure["kind"] == type(exc).__name__
                and failure["reason"] == io.public(exc)
                and io.sha(failure["progress"]) == io.sha(tracker.summary() if tracker else None),
                "failed observation no longer reproduces its original reason",
            )
            return dict(
                status="FAILED", side=side, scored=False, admission="DEFER", failure=failure
            )
        if not replay:
            io.freeze(
                folder / "failed.json",
                dict(
                    reason=io.public(exc),
                    kind=type(exc).__name__,
                    original=io.hashes(raw) if raw.is_dir() else {},
                    progress=tracker.summary() if tracker is not None else None,
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    collect = commands.add_parser("run")
    collect.add_argument("folder", type=Path)
    collect.add_argument("source", type=Path)
    collect.add_argument("side", choices=["A", "B"])
    commands.add_parser("replay").add_argument("folder", type=Path)
    args = parser.parse_args()
    record = run(
        args.folder,
        source=getattr(args, "source", None),
        side=getattr(args, "side", None),
        replay=args.action == "replay",
    )
    if "take" in record:
        print(
            record["side"],
            record["status"],
            record["take"]["all_extra_edge_pairs"],
            record["take"]["physical"],
            flush=True,
        )
    else:
        print(record["side"], record["status"], record["failure"]["reason"], flush=True)


if __name__ == "__main__":
    main()
