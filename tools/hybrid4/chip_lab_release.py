"""The production release command plus an independent, portable Java receipt."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import re

from minechip.paths import ROOT
from rededa import weave
from rededa.export import runtime
from tools.quiet_host import QuietHost, clean_record
from tools.weave3_micro.meter import digest, require, save

from . import chip_lab_board as boards, chip_lab_raw as raw, lab_io as io

_LAB = re.compile(r"(fab|placed|reloaded|osc|cold|retention|retained)_[0-9a-f]{10}(?:_retry)?")


def failed(folder, exc):
    require(not (folder / "failed.json").exists(), "existing failure record")
    save(
        folder / "failed.json",
        dict(
            status="FAILED",
            kind=type(exc).__name__,
            reason=io.public(exc),
            files=boards.inventory(folder),
        ),
    )


def verify_failure(folder):
    folder = Path(folder)
    saved = io.read(folder / "failed.json")
    files = boards.inventory(folder)
    del files["failed.json"]
    require(
        saved["status"] == "FAILED"
        and saved["files"] == files
        and not (folder / "result.json").exists(),
        "altered failure inventory or conflicting success",
    )
    return saved


def _collect(folder, before):
    root = ROOT / "build/lab"
    names = sorted(
        p.name
        for p in root.iterdir()
        if p.is_dir() and _LAB.fullmatch(p.name) and p.name not in before
    )
    receipts = {}
    for name in names:
        receipts[name] = raw.collect(root / name, folder / "raw" / name)
    save(folder / "launches.json", receipts)


def _publish(project, folder):
    require(runtime.load()["version"] == "26.4", "wrong Java runtime")
    if (ROOT / "build/lab").exists():
        before = {p.name for p in (ROOT / "build/lab").iterdir()}
    else:
        before = set()
    host = QuietHost()
    try:
        with host:
            weave.release(project, install=False, runs=2)
    finally:
        save(folder / "host.json", host.record)
        _collect(folder, before)
    boards.copy_board(project, folder / "board")
    seal = io.read(project / "closure.json")
    require(
        digest(project / (seal["top"] + ".zip")) == seal["archive_sha256"],
        "changed release archive",
    )


def _links(board, role, key):
    """Bind the project-level files to the original, independently loaded JVM."""
    if role == "fab":
        return board, dict(
            zip(("readback.txt", "initial.csv"), ("readback.txt", "initial.csv"), strict=True)
        )
    if role == "osc":
        names = [
            "osc.json",
            "clock-hold.csv",
            "run-trace.csv",
            "clock-skew.csv",
            "bank-pulses.csv",
            "gated-windows.csv",
            "program-rom.json",
            "rom-reads.csv",
        ]
        return board, {
            **{k: k for k in names if (board / k).exists()},
            "activity.csv": "osc-activity.csv",
        }
    target = board
    if role == "cold":
        target = board / "cold" / key
        role = "retained"
    elif role == "retained":
        target = board / "retention" / key
    names = {"samples.csv": role + ".csv"}
    if role == "retained":
        names["readback.txt"] = "retained_readback.txt"
    for k in (
        "initial.csv",
        "events.csv",
        "activity.csv",
        "timing.csv",
        "states.csv",
        "status.json",
    ):
        names[k] = role + "_" + k
    return target, names


def check_launches(board, folder):
    """Sealed project summaries alone cannot establish the number of launches."""
    game = io.read(board / "report.json")["game"]
    key = game["lab"]
    require(re.fullmatch("[a-f0-9]{10}", key), "invalid production lab key")
    require(
        game["runs"] == list(boards.MANUAL)
        and bool(game.get("autonomous")) == (board / "osc.json").is_file()
        and bool(game.get("retention")) == (board / "memory.json").is_file()
        and bool(game.get("cold_reload")) == (board / "cold-program.json").is_file(),
        "missing or extraneous qualification protocol",
    )
    roles = ["fab", *(["osc"] if (board / "osc.json").exists() else []), *boards.MANUAL]
    if game.get("cold_reload"):
        roles.append("cold")
    if game.get("retention"):
        roles.append("retained")
    submitted = io.read(folder / "launches.json")
    require(
        set(submitted)
        == {f"{role}_{key}" for role in roles}
        == {p.name for p in (folder / "raw").iterdir()},
        "missing, retried or surplus Java launch",
    )
    rows = []
    for role in roles:
        take = f"{role}_{key}"
        path = folder / "raw" / take
        project, names = _links(board, role, key)
        status = raw.check_raw(path, submitted[take], board, role=role, program=project)
        for original, target in names.items():
            require(
                digest(path / original) == digest(project / target), f"changed {role} {original}"
            )
        if role in ("fab", "osc"):
            target = "fab_status.json" if role == "fab" else "osc-status.json"
            require(status == io.read(board / target), f"changed {role} status")
        rows.append(
            dict(
                role=role,
                take=take,
                pid=int((path / "pid.txt").read_text(encoding="utf-8-sig")),
                commands=status["commands_placed"],
                reload=status["reload"],
                receipt_sha256=io.sha(submitted[take]),
            )
        )
    return rows


def release(project, folder, *, replay=False):
    """Qualify an offline LAYOUT_PROVED project. Replay with project=None.

    A failed or noisy attempt keeps its own directory and cannot be overwritten.
    Production closure verifies the signed save before any clocks are operated.
    The independent reads use fresh copies of that same pre-test image.
    """
    folder = Path(folder)
    if not replay:
        project = Path(project)
        require(
            io.read(project / "closure.json")["status"] == "LAYOUT_PROVED",
            "need a fresh offline project, never republish a tested board",
        )
        folder.mkdir(parents=True, exist_ok=False)
        header = dict(
            format=boards.RECEIPT,
            base=io.BASE,
            game="Java 26.4",
            selected_utc=datetime.now(timezone.utc).isoformat(),
            loads=2,
            install=False,
            signoff_sha256=digest(project / "signoff.json"),
            layout_sha256=digest(project / "layout.json"),
        )
        io.freeze(folder / "header.json", header, False)
    try:
        if not replay:
            _publish(project, folder)
        header = io.read(folder / "header.json")
        version = header["format"]
        require(
            version == boards.RECEIPT or (replay and version == boards.LEGACY_RECEIPT),
            "unsupported production receipt version",
        )
        host = io.read(folder / "host.json")
        require(
            raw.utc(header["selected_utc"]) < raw.utc(host["start_utc"]) < raw.utc(host["end_utc"]),
            "unordered production witness",
        )
        with boards.materialize(folder / "board") as board:
            receipt = boards.certificate(board, receipt_format=version)
            require(
                header
                == dict(
                    format=version,
                    base=io.BASE,
                    game="Java 26.4",
                    selected_utc=header["selected_utc"],
                    loads=2,
                    install=False,
                    signoff_sha256=receipt["signoff_sha256"],
                    layout_sha256=receipt["layout_sha256"],
                ),
                "publication changed the selected board",
            )
            runs = check_launches(board, folder)
        clean = clean_record(host)
        result = dict(
            status="CLOSED" if clean else "INVALID",
            clean=clean,
            board=receipt,
            launches=runs,
            end_utc=host["end_utc"],
            header_sha256=digest(folder / "header.json"),
            board_files_sha256=io.sha(boards.inventory(folder / "board")),
            host_sha256=digest(folder / "host.json"),
            launches_sha256=digest(folder / "launches.json"),
        )
        return io.freeze(folder / "result.json", result, replay)
    except Exception as exc:
        if not replay:
            failed(folder, exc)
        raise
