"""Java cold-chain collector. It uses existing levelTrace and vanilla lever drives.

In contrast to the timing experiment these four launches are blind and
instrumented. Retain diagnostics even for a board whose raw lamp or diode
hazards prevent release. Invalid hosts cannot promote an electrical failure.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import re

from tools.weave3_micro.meter import _csv, digest, require

from . import byte_lab_trace as trace, byte_lab_vectors as v
from . import cold, lab_io as io, meter


def _image(board, phases, current, n):
    def image_at(stage, i, fixture, drive, lamps):
        require(stage == n and phases[i].pins == (drive, lamps), "different image sample")
        return board.image(phases[i])

    return cold._snapshot(
        current, current.vectors, None, image_at, n, board.comparators, board.locks
    )


def _measure(path, current, config, chunks, stage, air, snapshot, tracker):
    """Compose the original audit steps, retaining counts before edge rejection."""
    require(
        config["levelTrace"]["mode"] == "cold"
        and not tracker.standalone
        and current.group == 1
        and "romProbe" not in config,
        "unmatched cold profile",
    )
    (initial,) = _csv(path / "initial.csv")
    stop = len(current.vectors)
    timing, activity, gt, calls = meter._timing(path, current, config, 0, stop, initial)
    edges, changes = meter._events(
        path,
        current,
        timing,
        initial,
        0,
        0,
        stop,
        chunks,
        tracker.probes,
        None,
        reload=bool(stage),
        air=air,
        snapshot=snapshot,
        blind=True,
        tracker=tracker,
    )
    counters = meter.counters(path, timing, activity, chunks, 0, stop, changes)
    require(sum(calls) == counters["neighbor_calls"], "mismatched phase counters")
    require(
        int(timing[0]["changes"]) == int(timing[-1]["changes"]) == 0,
        "non-quiescent startup or parking",
    )
    observed = tracker.result(counters["neighbor_calls"])
    meter.image_readback(path, current, snapshot(stop - 1)[0])
    return dict(
        **edges,
        **counters,
        physical=observed,
        ticks=sum(gt),
        phases=len(timing),
        quiet_gt=min(int(r["quiet_gt"]) for r in timing),
        startup_quiet_gt=int(initial["quiet_gt"]),
        probes=len(tracker.probes),
    )


def _verify(path, board, current, phases, stage, bounds, air, config, previous, tracker):
    launch = io.read(path / "launch.json")
    required = {"level.dat"} | {f"r.{x // 32}.{z // 32}.mca" for x, z in cold.chunks(bounds)}
    require(
        launch["source"] == (previous["saved"] if previous else None)
        and set(launch["saved"]) == required
        and all(re.fullmatch("[a-f0-9]{64}", h) for h in launch["saved"].values()),
        "missing or unmatched preceding save",
    )
    sources = io.source(current, tracker.probes, air, observe=True)
    row = io.validate(
        path,
        current,
        f"byte_{board.side}_{stage}",
        sources,
        config,
        len(cold.chunks(bounds)),
        reload=bool(stage),
    )
    if previous:
        require(
            datetime.fromisoformat(previous["end_utc"]) < datetime.fromisoformat(row["start_utc"])
            and previous["take"] != row["take"],
            "overlapping or reused launch",
        )
    snapshot = _image(board, phases, current, stage)
    observed = _measure(path, current, config, row["chunks"], stage, air, snapshot, tracker)
    material, signals = cold._decode(io.read(path / "anvil.json"), bounds)
    digest_final = cold.state_hash(material, signals)
    require(digest_final == launch["anvil_crosscheck"], "saved material crosscheck mismatch")
    final, wanted = snapshot(len(phases) - 1)
    meter.check_image(material, final, "saved material")
    require(signals == {p: wanted[p] for p in board.comparators}, "saved amplitude mismatch")
    startup, initial = snapshot(0)
    first = cold.state_hash(startup, {p: initial[p] for p in board.comparators})
    if previous:
        require(
            previous["final_image_sha256"] == first, "changed Q or material across cold restart"
        )
    if board.side == "B":
        sampled = {key: signals[p] for key, p in board.q.items()}
        words = tuple(sum(sampled[r, j] << (j * 4) for j in range(v.LANES)) for r in range(v.DEPTH))
    else:
        sampled = {key: (trace._value(material[p]) & 15 != 0) for key, p in board.q.items()}
        words = tuple(sum(sampled[r, j] << j for j in range(v.WIDTH)) for r in range(v.DEPTH))
    require(words == phases[-1].words, "parked Q word projection differs from memory protocol")
    no_edges = not observed["all_extra_edge_pairs"] and not observed["all_outside_capture_edges"]
    physical = no_edges and observed["physical"]["status"] == "OBSERVED"
    status = ("PASS" if row["clean"] else "INVALID") if physical else "REJECT"
    return dict(
        **row,
        **observed,
        stage=stage,
        status=status,
        reload=bool(stage),
        saved=launch["saved"],
        initial_image_sha256=first,
        final_image_sha256=digest_final,
        saved_blocks=len(material),
        saved_comparators=len(signals),
        words=words,
        pending_block_or_fluid_ticks=0,
        zero_extra_lamp_edges=no_edges,
    )


def run(folder, board, stages, selection_sha256, *, replay):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    config = trace.settings(board)
    probes = board.comparators + board.locks
    vectors = [[row.pins for row in stage] for stage in stages]
    parks = cold._check_stages(board.fixture, vectors, 0)
    require(len(stages) == 4 and len(set(parks)) == 4, "insufficient distinct parking states")
    require(
        all(len(s) * (config["maxTicks"] + 1) <= config["vectorSprintLimit"] for s in stages),
        "cold raw trace limit below the worst-case phase budget",
    )
    header = dict(
        format="minechip/byte-cold-1",
        game="Java 26.4",
        base=io.BASE,
        side=board.side,
        board=io.identity(board.fixture),
        selection_sha256=selection_sha256,
        config=config,
        probes_sha256=io.sha(probes),
        vectors_sha256=io.sha(vectors),
        parked_outputs=parks,
        blind=True,
        frequency="per GT and settled phase",
        minimum_voltage_endpoints=784 if board.side == "B" else 0,
    )
    io.freeze(folder / "header.json", header, replay)
    runs = []
    world = None
    for stage, phases in enumerate(stages):
        current, bounds, air = cold._stage(board.fixture, vectors[stage])
        path = folder / f"stage{stage}"
        tracker = None
        try:
            if not replay:
                script = io.source(current, probes, air, observe=True)[1]
                world = io.capture(
                    path,
                    current,
                    f"byte_{board.side}_{stage}",
                    script,
                    config,
                    world=world,
                    bounds=bounds,
                )
            tracker = trace.Tracker(path, board, phases)
            row = _verify(
                path,
                board,
                current,
                phases,
                stage,
                bounds,
                air,
                config,
                runs[-1] if runs else None,
                tracker,
            )
        except Exception as exc:
            if not replay:
                io.freeze(
                    folder / "failed.json",
                    dict(
                        stage=stage,
                        reason=io.public(exc),
                        kind=type(exc).__name__,
                        captured=io.hashes(path) if path.is_dir() else {},
                        completed=runs,
                        progress=tracker.summary() if tracker is not None else None,
                    ),
                    False,
                )
            raise
        runs.append(row)
        print(
            board.side,
            stage,
            row["status"],
            "lamp extras",
            row["all_extra_edge_pairs"],
            "terminal excess",
            row["physical"]["extra"],
            flush=True,
        )
        if row["status"] != "PASS":
            break
    require(
        {p.name for p in folder.iterdir() if p.is_dir()} == {f"stage{n}" for n in range(len(runs))}
        and len({r["take"] for r in runs}) == len(runs),
        "missing or reused cold launch",
    )
    status = (
        "CLOSED"
        if len(runs) == 4 and all(r["status"] == "PASS" for r in runs)
        else runs[-1]["status"]
    )
    require(status in ("CLOSED", "REJECT", "INVALID"), "incomplete cold sequence")
    result = dict(
        format=header["format"],
        game=header["game"],
        base=header["base"],
        status=status,
        header_sha256=digest(folder / "header.json"),
        selection_sha256=selection_sha256,
        rounds=runs,
        loads=len(runs) - 1,
    )
    return io.freeze(folder / "result.json", result, replay)
