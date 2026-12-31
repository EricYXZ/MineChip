"""Immutable controller for the matched Java byte-write experiment.

prepare runs offline, cold runs one complete installation/reload attempt,
measure requires both four-process releases, and replay does not start Java.
The direct asynchronous control is never silently replaced on a failed gate.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path
import shutil

from tools.weave3_micro.meter import digest, require
from tools.weave3_micro.model import check_pair

from . import banked_evidence, banked_voltage_check
from . import (
    byte_lab_board as boards,
    byte_lab_cold,
    byte_lab_meter,
    byte_lab_vectors as v,
    lab_io as io,
)

FORMAT = "minechip/byte-lab-1"
SCREEN = {
    "rejected": (
        "byte-array-32-01",
        "byte-wave-04",
        "byte-mask-04",
        "bit-control-04",
        "byte-result-04",
    ),
    "aligned": (
        "byte-array-32-02",
        "byte-wave-05",
        "byte-mask-05",
        "bit-control-05",
        "byte-result-05",
    ),
}
COLD_ATTEMPTS = 4
TIMING_ATTEMPTS = 12
FOLDERS = ("proof", "exposure", "mask", "control", "combined")


def _inventory(path):
    files = sorted(path.rglob("*"))
    require(not any(p.is_symlink() for p in files), "redirected byte evidence")
    return {p.relative_to(path).as_posix(): digest(p) for p in files if p.is_file()}


def _screen(root, label, *, deep):
    directories = [root / label / name for name in FOLDERS]
    proof, exposure, mask, control, combined = directories
    joined = banked_evidence.inspect(proof, exposure, mask, control)
    require(io.read(combined / "result.json") == joined, "altered combined static trial")
    result = io.read(exposure / "result.json")
    require(
        result["operations"] == io.sha(v.operations())
        and io.read(exposure / "cases.json") == [list(x) for x in v.operations()],
        "pre-screen workload no longer matches the proposed transaction stream",
    )
    if deep:
        banked_evidence.run(combined, proof, exposure, mask, control, replay=True)
    audit = io.read(mask / "result.json")
    if label == "rejected":
        require(
            not joined["aligned"]
            and joined["status"] == "REJECT"
            and all(
                r["excess"].get("din", 0) > 0 and "din" in r["first"] for r in audit["exposures"]
            ),
            "missing first unbalanced DAC counterexample",
        )
    else:
        require(
            joined["aligned"]
            and joined["status"] == "DEFER"
            and all(r["valid"] and not r["excess"] for r in joined["exposures"]),
            "candidate still has unresolved static transitions",
        )
    return dict(
        receipt=joined,
        clocked_sha256=result["clocked"]["layout"],
        first=[r["first"] for r in audit["exposures"]],
        binary_excess=[r["excess_edges"] for r in io.read(control / "result.json")["exposures"]],
    )


def _copy(source, target):
    for label, names in SCREEN.items():
        for key, name in zip(FOLDERS, names, strict=True):
            origin = source / name
            require(
                origin.is_dir() and not origin.is_symlink(), "absent or redirected source packet"
            )
            dest = target / label / key
            files = _inventory(origin)
            require(
                files and all(k.endswith((".json", ".trace", ".bin.gz")) for k in files),
                "unexpected file in electrical evidence directory",
            )
            shutil.copytree(origin, dest, copy_function=shutil.copyfile)
            require(_inventory(dest) == files, "changed source while freezing byte exposure")


def _path_identity(board):
    return dict(
        contacts=boards.identity(board),
        voxels=[[*p, raw] for p, raw in sorted(board.blocks.items())],
    )


def _plan(folder, *, source=None, replay=False, deep=False, verify_proofs=True):
    inputs = folder / "inputs"
    if not replay:
        _copy(Path(source), inputs)
    contrast = {k: _screen(inputs, k, deep=deep) for k in SCREEN}
    a, b = pair = [boards.Board(k) for k in "AB"]
    signed = contrast["aligned"]
    require(
        signed["clocked_sha256"] == b.core_hash
        and signed["receipt"]["blocks"] + v.WIDTH == len(b.blocks)
        and signed["receipt"]["binary_blocks"] + v.WIDTH == len(a.blocks),
        "Java material is not the screened master and the symmetric display load",
    )
    if verify_proofs:
        if not deep:
            banked_voltage_check.certify(b.raw, inputs / "aligned/proof", replay=True)
        boards.prove_binary(a, folder / "binary-proof", replay=replay)
    stages, measured = v.cold(), v.timed()
    from dataclasses import replace

    fixtures = [replace(board.fixture, vectors=[p.pins for p in measured]) for board in pair]
    check_pair(fixtures, len(measured))
    for board in pair:
        if not replay:
            boards.verify_images(board, [phase for s in stages for phase in (s[0], s[2], s[-1])])
        io.freeze(folder / f"board-{board.side}.json", _path_identity(board), replay)
    when = (
        io.read(folder / "selection.json")["selected_utc"]
        if replay
        else datetime.now(timezone.utc).isoformat()
    )
    selection = dict(
        format=FORMAT,
        base=io.BASE,
        game="Java 26.4",
        selected_utc=when,
        protocol="asynchronous_direct",
        roles=v.inventory(stages, measured),
        screen=contrast,
        boards={b.side: digest(folder / f"board-{b.side}.json") for b in pair},
        timed_probes=len(a.probes),
        source_hashes=_inventory(inputs),
        binary_hashes=_inventory(folder / "binary-proof"),
        max_jitter="1/10",
        cold_attempts_per_side=COLD_ATTEMPTS,
        timing_attempts_per_order=TIMING_ATTEMPTS,
        temperature="quiet-host",
        timed_group_in_phases=1,
        phases_per_operation=2,
    )
    io.freeze(folder / "selection.json", selection, replay)
    return pair, stages, measured


def prepare(folder, source, *, deep=False):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=False)
    try:
        _plan(folder, source=source, deep=deep)
    except Exception as exc:
        io.freeze(
            folder / "preparation-failed.json",
            dict(kind=type(exc).__name__, reason=io.public(exc), files=_inventory(folder)),
            False,
        )
        raise
    return io.read(folder / "selection.json")


def _attempts(folder, side):
    paths = sorted(folder.glob(f"cold-{side}-*"))
    require(
        len(paths) <= COLD_ATTEMPTS
        and all(
            p.is_dir() and not p.is_symlink() and p.name == f"cold-{side}-{i:03d}"
            for i, p in enumerate(paths, 1)
        ),
        "missing or renumbered cold attempt",
    )
    return paths


def _receipt(path, *, verify_failed=False):
    if (path / "failed.json").is_file():
        failed = io.read(path / "failed.json")
        require(
            not (path / "result.json").exists() and 0 <= failed["stage"] < 4,
            "failure cannot be replaced with a success",
        )
        if verify_failed:
            stage = path / f"stage{failed['stage']}"
            require(
                failed["captured"] == (io.hashes(stage) if stage.is_dir() else {}),
                "altered failed launch",
            )
            for i, row in enumerate(failed["completed"]):
                require(io.hashes(path / f"stage{i}") == row["hashes"], "altered pre-failure round")
        return dict(id=path.name, status="FAILED", receipt=digest(path / "failed.json"))
    require((path / "result.json").is_file(), "unfinished cold attempt requires its own diagnosis")
    result = io.read(path / "result.json")
    require(result["status"] in {"REJECT", "CLOSED", "INVALID"}, "unknown cold verdict")
    return dict(id=path.name, status=result["status"], receipt=digest(path / "result.json"))


def cold_attempt(folder, side):
    folder = Path(folder)
    require(
        side in ("A", "B")
        and not (folder / "timing").exists()
        and not (folder / "result.json").exists(),
        "cannot change a scored or closed experiment",
    )
    pair, stages, _ = _plan(folder, replay=True, verify_proofs=False)
    prior = _attempts(folder, side)
    require(
        len(prior) < COLD_ATTEMPTS
        and all(_receipt(p)["status"] in {"FAILED", "INVALID"} for p in prior),
        "attempt limit or final electrical verdict reached",
    )
    path = folder / f"cold-{side}-{len(prior) + 1:03d}"
    return byte_lab_cold.run(
        path, pair["AB".index(side)], stages, digest(folder / "selection.json"), replay=False
    )


def _releases(folder, pair, stages, *, replay):
    selected = digest(folder / "selection.json")
    start = datetime.fromisoformat(io.read(folder / "selection.json")["selected_utc"])
    require(start.tzinfo is not None, "missing selection timestamp")
    history = {}
    chronology = []
    for board in pair:
        rows = []
        for path in _attempts(folder, board.side):
            require(
                not rows or rows[-1]["status"] in {"FAILED", "INVALID"},
                "selected a later attempt after an electrical verdict",
            )
            item = _receipt(path, verify_failed=True)
            if item["status"] == "FAILED":
                previous = io.read(path / "failed.json")
                runs = previous["completed"]
            else:
                report = (
                    byte_lab_cold.run(path, board, stages, selected, replay=True)
                    if replay
                    else io.read(path / "result.json")
                )
                require(
                    report["selection_sha256"] == selected
                    and report["header_sha256"] == digest(path / "header.json")
                    and io.read(path / "header.json")["side"] == board.side,
                    "unbound cold evidence",
                )
                runs = report["rounds"]
                require(
                    report["status"] != "CLOSED"
                    or (
                        len(runs) == 4
                        and report["loads"] == 3
                        and all(
                            r["status"] == "PASS"
                            and r["clean"]
                            and r["physical"]["status"] == "OBSERVED"
                            for r in runs
                        )
                    ),
                    "incomplete cold acceptance",
                )
                item["last_electrical_audit"] = runs[-1]["physical"]
                item["last_lamp_extra_pairs"] = runs[-1]["all_extra_edge_pairs"]
            for n, run in enumerate(runs):
                require(
                    run["hashes"] == io.hashes(path / f"stage{n}"), "changed original cold take"
                )
                chronology.append(
                    (
                        datetime.fromisoformat(run["start_utc"]),
                        datetime.fromisoformat(run["end_utc"]),
                        run["take"],
                    )
                )
            rows.append(item)
        history[board.side] = rows
    require(len(set(k for _, _, k in chronology)) == len(chronology), "reused a cold JVM")
    for begin, end, _ in sorted(chronology):
        require(start < begin < end, "cold collection before selection or overlapping trials")
        start = end
    return history, start


def verdict(history):
    last = [rows[-1]["status"] if rows else "PENDING" for rows in history.values()]
    require(set(history) == {"A", "B"}, "blind control required")
    if "REJECT" in last:
        return "REJECT"
    return "READY" if last == ["CLOSED", "CLOSED"] else "DEFER"


def audit(folder, *, measure=False, deep=False):
    folder = Path(folder)
    pair, stages, phases = _plan(folder, replay=True, deep=deep)
    history, latest = _releases(folder, pair, stages, replay=True)
    outcome = verdict(history)
    selection = digest(folder / "selection.json")
    result = dict(
        format=FORMAT,
        selection_sha256=selection,
        game="Java 26.4",
        base=io.BASE,
        admissions=history,
        status=outcome,
        scored=False,
        interface="asynchronous_direct",
    )
    if measure or (folder / "timing").exists():
        require(outcome == "READY", "both direct masters must independently close without hazards")
        timing = byte_lab_meter.measure(
            folder / "timing", pair, phases, replay=not measure, attempts=TIMING_ATTEMPTS
        )
        require(latest < datetime.fromisoformat(timing["first_utc"]), "timing predates closure")
        result.update(
            status=timing["status"],
            scored=True,
            timing=timing,
            timing_sha256=digest(folder / "timing/result.json"),
        )
    if measure:
        return io.freeze(folder / "result.json", result, False)
    if (folder / "result.json").exists():
        return io.freeze(folder / "result.json", result, True)
    require(not result["scored"], "unsealed timing exposure")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="action", required=True)
    prep = cmds.add_parser("prepare")
    prep.add_argument("folder", type=Path)
    prep.add_argument("--source", type=Path, default=Path("build/weave4-hybrid/stage2-lvs"))
    prep.add_argument("--deep", action="store_true")
    runner = cmds.add_parser("cold")
    runner.add_argument("folder", type=Path)
    runner.add_argument("side", choices=["A", "B"])
    cmds.add_parser("measure").add_argument("folder", type=Path)
    replay = cmds.add_parser("replay")
    replay.add_argument("folder", type=Path)
    replay.add_argument("--deep", action="store_true")
    args = parser.parse_args()
    if args.action == "prepare":
        receipt = prepare(args.folder, args.source, deep=args.deep)
        print(receipt["protocol"], receipt["roles"])
    elif args.action == "cold":
        print(cold_attempt(args.folder, args.side)["status"])
    else:
        outcome = audit(
            args.folder, measure=args.action == "measure", deep=getattr(args, "deep", False)
        )
        print(outcome["status"], outcome.get("timing", {}).get("metrics"))


if __name__ == "__main__":
    main()
