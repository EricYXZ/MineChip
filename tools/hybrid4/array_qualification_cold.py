"""Four independent processes with physical state continuity on both native technologies."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re

from tools.weave3_micro.meter import digest, require

from . import array_qualification_file as file, async_decode_lab as retimed
from . import byte_lab_cold as chain, byte_lab_trace as trace, byte_rf_observe_trace as native
from . import cold, lab_io as io, meter


def reader(path, board, view, phases):
    tracker = (file.ColdTracker if board.depth == 31 else trace.Tracker)(path, board, phases)
    return retimed.Branches(tracker, view) if board.side == "A" else tracker


def _verify(path, board, phases, current, bounds, air, cfg, previous, stage, tracker):
    launch = io.read(path / "launch.json")
    required = {"level.dat"} | {f"r.{x // 32}.{z // 32}.mca" for x, z in cold.chunks(bounds)}
    require(
        launch["source"] == (previous["saved"] if previous else None)
        and set(launch["saved"]) == required
        and all(re.fullmatch("[a-f0-9]{64}", h) for h in launch["saved"].values()),
        "missing block save or cold reload of a different world",
    )
    sources = io.source(current, tracker.probes, air, observe=True)
    row = io.validate(
        path,
        current,
        f"qualification_{board.side}_{stage}",
        sources,
        cfg,
        len(cold.chunks(bounds)),
        reload=bool(stage),
    )
    if previous:
        require(
            previous["take"] != row["take"]
            and datetime.fromisoformat(previous["end_utc"])
            < datetime.fromisoformat(row["start_utc"])
            and previous["commands_placed"] >= 0
            and row["commands_placed"] == 0,
            "reused, overlapping or reinstalled game world",
        )
    snapshot = chain._image(board, phases, current, stage)
    observed = chain._measure(path, current, cfg, row["chunks"], stage, air, snapshot, tracker)
    material, signals = cold._decode(io.read(path / "anvil.json"), bounds)
    last = cold.state_hash(material, signals)
    require(last == launch["anvil_crosscheck"], "Anvil material or comparator projection changed")
    final, wanted = snapshot(len(phases) - 1)
    meter.check_image(material, final, "saved array projection")
    require(signals == {p: wanted[p] for p in board.comparators}, "saved amplitude mismatch")
    initial, levels = snapshot(0)
    first = cold.state_hash(initial, {p: levels[p] for p in board.comparators})
    if previous:
        require(
            previous["final_image_sha256"] == first and tuple(previous["words"]) == phases[0].words,
            "changed retained Q or comparator mask at cold load",
        )
    if board.side == "B":
        sampled = {key: signals[p] for key, p in board.q.items()}
        step = 4
    else:
        sampled = {key: int(bool(trace._value(material[p]) & 15)) for key, p in board.q.items()}
        step = 1
    words = tuple(
        sum(sampled[r, j] << (j * step) for j in range(board.width // step))
        for r in range(board.depth)
    )
    require(
        words == phases[-1].words and len(sampled) * step == board.width * board.depth,
        "invalid parked Q or omitted physical storage",
    )
    clean = not observed["all_extra_edge_pairs"] and not observed["all_outside_capture_edges"]
    ok = clean and observed["physical"]["status"] == "OBSERVED"
    status = ("PASS" if row["clean"] else "INVALID") if ok else "REJECT"
    return dict(
        **row,
        **observed,
        status=status,
        stage=stage,
        reload=bool(stage),
        saved=launch["saved"],
        initial_image_sha256=first,
        final_image_sha256=last,
        saved_blocks=len(material),
        saved_comparators=len(signals),
        pending_block_or_fluid_ticks=0,
        words=words,
        zero_extra_lamp_edges=clean,
    )


def header(board, stages, selection):
    cfg = (native if board.depth == 31 else trace).settings(board)
    probes = board.comparators + board.locks
    require(
        len(stages) == 4
        and all(stages[i][-1] == stages[i + 1][0] for i in range(3))
        and all(not any(map(int, s[0].drive + s[-1].drive)) and s[-2] == s[-1] for s in stages)
        and len({s[-1].words for s in stages}) == 4
        and all(len(s) * (1 + cfg["maxTicks"]) <= cfg["vectorSprintLimit"] for s in stages),
        "invalid save sequence, park or trace capacity",
    )
    if board.depth == 31:
        require(
            all(s[0].lamps == s[-1].lamps == "0" * board.width for s in stages),
            "unassigned address zero was given a physical word",
        )
    else:
        cold._check_stages(board.fixture, [[p.pins for p in s] for s in stages], 0)
    return dict(
        format="minechip/qualified-array-cold-1",
        game="Java 26.4",
        base=io.BASE,
        side=board.side,
        depth=board.depth,
        board=io.identity(board.fixture),
        config=cfg,
        blind=True,
        scored=False,
        selection_sha256=selection,
        probes_sha256=io.sha(probes),
        monitors=len(probes),
        schedule_sha256=io.sha([[p.pins for p in s] for s in stages]),
        parked_words=[s[-1].words for s in stages],
        lifecycle="install, stop, reload, stop, reload, stop, reload, stop",
        witness="every GT plus all ordered block changes and settled Anvil image",
    )


def run(folder, board, view, stages, selection, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(exist_ok=False)
    h = io.freeze(folder / "header.json", header(board, stages, selection), replay)
    runs = []
    world = None
    for n, phases in enumerate(stages):
        current, bounds, air = cold._stage(board.fixture, [p.pins for p in phases])
        path, tracker = folder / f"stage{n}", None
        try:
            if not replay:
                probes = board.comparators + board.locks
                script = io.source(current, probes, air, observe=True)[1]
                require(
                    [s for s in script.splitlines() if s.startswith("observe ")]
                    == ["observe " + p.drive for p in phases]
                    and not any(s.startswith(("test ", "program ")) for s in script.splitlines()),
                    "injected answer or hidden write channel",
                )
                world = io.capture(
                    path,
                    current,
                    f"qualification_{board.side}_{n}",
                    script,
                    h["config"],
                    world=world,
                    bounds=bounds,
                )
            tracker = reader(path, board, view, phases)
            row = _verify(
                path,
                board,
                phases,
                current,
                bounds,
                air,
                h["config"],
                runs[-1] if runs else None,
                n,
                tracker,
            )
        except Exception as exc:
            if not replay:
                io.freeze(
                    folder / "failed.json",
                    dict(
                        stage=n,
                        status="FAILED",
                        selection_sha256=selection,
                        scored=False,
                        kind=type(exc).__name__,
                        reason=io.public(exc),
                        completed=runs,
                        captured=io.hashes(path) if path.is_dir() else {},
                        progress=tracker.summary() if tracker else None,
                    ),
                    False,
                )
            raise
        runs.append(row)
        print(
            board.side,
            n,
            row["status"],
            row["physical"]["frames"],
            row["physical"]["windows"],
            row["physical"]["extra"],
            flush=True,
        )
        if row["status"] != "PASS":
            break
    require(
        len({r["take"] for r in runs}) == len(runs)
        and {p.name for p in folder.iterdir() if p.is_dir()}
        == {f"stage{i}" for i in range(len(runs))},
        "missing or reused process in the cold chain",
    )
    status = (
        "CLOSED"
        if len(runs) == 4 and all(r["status"] == "PASS" for r in runs)
        else runs[-1]["status"]
    )
    require(status in ("CLOSED", "INVALID", "REJECT"), "incomplete cold release")
    return io.freeze(
        folder / "result.json",
        dict(
            format=h["format"],
            status=status,
            scored=False,
            side=board.side,
            selection_sha256=selection,
            header_sha256=digest(folder / "header.json"),
            loads=len(runs) - 1,
            rounds=runs,
        ),
        replay,
    )
