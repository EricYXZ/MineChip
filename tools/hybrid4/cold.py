"""Initial installation and three cold Java saves, checked independently from throughput.

Only the board and its one-block halo are projected. No game files are required
for replay. Every stable state is reconstructed from the physical event stream.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from minechip.lab.new_world import DATA_VERSION
from rededa.export import anvil
from tools.weave3_micro.meter import digest, require, save

from . import lab_io as io, meter
from .meter import normal


def extent(points):
    axes = list(zip(*points, strict=True))
    return tuple(min(a) - 1 for a in axes), tuple(max(a) + 1 for a in axes)


def chunks(bounds):
    lo, hi = bounds
    return [
        (x, z)
        for z in range(lo[2] // 16, hi[2] // 16 + 1)
        for x in range(lo[0] // 16, hi[0] // 16 + 1)
    ]


def fingerprint(world, bounds):
    """Bind the pre-launch source of round n+1 to round n's immutable saved files."""
    regions = sorted({(x // 32, z // 32) for x, z in chunks(bounds)})
    with anvil._files(world) as open_file:
        files = {"level.dat": digest(world / "level.dat")}
        for rx, rz in regions:
            name = f"r.{rx}.{rz}.mca"
            with open_file(name) as stream:
                files[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return files


def _projection(world, bounds):
    """Retain packed section words, identities, live tile outputs and pending ticks.

    Read the exact board and its one-block air halo again using the standard
    scanner. The two paths must agree before a projected image is accepted.
    """
    lo, hi = bounds
    data = []
    with anvil._files(world) as open_file:
        for x, z in chunks(bounds):
            with open_file(f"r.{x // 32}.{z // 32}.mca") as fp:
                chunk = anvil._chunk(fp, fp.read(8192), x, z, open_file)
            record = dict(
                x=x, z=z, version=int(chunk["DataVersion"]), sections=[], entities=[], pending=[]
            )
            for section in chunk["sections"]:
                y = int(section["Y"])
                if not lo[1] // 16 <= y <= hi[1] // 16 or "block_states" not in section:
                    continue
                states = section["block_states"]
                palette = []
                for item in states["palette"]:
                    kind, fields = anvil._parse(anvil._palette_item(item))
                    palette.append({"id": kind, "properties": fields})
                record["sections"].append(
                    dict(
                        Y=y,
                        block_states=dict(
                            palette=palette, data=list(map(int, states.get("data", [])))
                        ),
                    )
                )
            for key in ("block_entities", "block_ticks", "fluid_ticks"):
                for obj in chunk.get(key, []):
                    p = [int(obj[k]) for k in "xyz"]
                    if not all(a <= b <= c for a, b, c in zip(lo, p, hi, strict=True)):
                        continue
                    if key == "block_entities":
                        record["entities"].append(
                            [p, str(obj["id"]), int(obj.get("OutputSignal", -1))]
                        )
                    else:
                        record["pending"].append(
                            [p, key, str(obj.get("i", "?")), int(obj.get("t", -1))]
                        )
            data.append(record)
    return data


def _decode(data, bounds):
    lo, hi = bounds
    result = anvil.Snapshot()
    for row, (x, z) in zip(data, chunks(bounds), strict=True):
        require(
            (row["x"], row["z"], row["version"]) == (x, z, DATA_VERSION),
            "wrong coordinates or Java data version in saved chunk",
        )
        levels = set()
        for section in row["sections"]:
            y = section["Y"]
            require(lo[1] // 16 <= y <= hi[1] // 16 and y not in levels, "invalid Anvil section")
            levels.add(y)
            anvil._section(result, section, 16 * x, 16 * y, 16 * z, lo, hi)
        for point, kind, signal in row["entities"]:
            p = tuple(point)
            require(
                kind.removeprefix("minecraft:") == "comparator"
                and p not in result.comparators
                and (p[0] // 16, p[2] // 16) == (x, z)
                and 0 <= signal <= 15,
                f"orphan, moving or duplicate block entity at {p}: {kind}",
            )
            result.comparators[p] = signal
        require(not row["pending"], f"pending block or fluid ticks at save: {row['pending'][:3]}")
    return {q: normal(raw) for q, raw in result.blocks.items()}, result.comparators


def state_hash(blocks, readers):
    value = [sorted(items.items()) for items in (blocks, readers)]
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def save_snapshot(world, bounds, path):
    saved = fingerprint(world, bounds)
    data = _projection(world, bounds)
    save(path / "anvil.json", data)
    snap = anvil._scan(world, *bounds, margin=0)
    return dict(
        saved=saved,
        anvil_crosscheck=state_hash(
            {q: normal(raw) for q, raw in snap.blocks.items()}, snap.comparators
        ),
    )


def _pins(board):
    """Probe every comparator and all locking output repeaters (and their physical side locks)."""
    comparators = sorted(
        p for p, raw in board.blocks.items() if anvil._parse(raw)[0] == "comparator"
    )
    locks = set()
    directions = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}
    for p, raw in board.blocks.items():
        kind, props = anvil._parse(raw)
        if kind != "repeater":
            continue
        dx, dz = directions[props.get("facing", "north")]
        for u, v in ((dz, dx), (-dz, -dx)):
            neighbor = (p[0] + u, p[1], p[2] + v)
            k, fields = anvil._parse(board.blocks.get(neighbor, "air"))
            if k in {"repeater", "comparator"} and directions[fields.get("facing", "north")] == (
                u,
                v,
            ):
                locks.add(p)
                if k == "repeater":
                    locks.add(neighbor)
    return comparators, sorted(locks)


def _stage(board, vectors):
    bounds = extent(board.blocks)
    low = bounds[0]
    cover = [(max(x * 16, low[0]), low[1], max(z * 16, low[2])) for x, z in chunks(bounds)]
    instance = replace(board, watches=sorted(board.blocks), vectors=list(vectors))
    instance.check(len(vectors) // instance.group)
    return instance, bounds, cover


def _check_stages(board, stages, capture):
    require(
        len(stages) == 4 and 0 <= capture < board.group,
        "initial install plus three reloads required",
    )
    drive = "0" * len(board.inputs)
    previous = (drive, "0" * len(board.outputs))
    parks = []
    for i, vectors in enumerate(stages):
        g = board.group
        require(len(vectors) >= 3 * g and len(vectors) % g == 0, "incomplete cold phases")
        require(all(tuple(v) == previous for v in vectors[:g]), "missing initial parking samples")
        require(
            all(tuple(v) == tuple(vectors[-1]) for v in vectors[-g:]) and vectors[-1][0] == drive,
            "missing all-low final parking samples",
        )
        current = previous[1]
        for n, (_, lamps) in enumerate(vectors):
            require(lamps == current or n % g == capture, "expected transition outside capture")
            current = lamps
        parks.append(current)
        previous = (drive, current)
    require(
        any("1" in p for p in parks[:-1]) and len(set(parks[:-1])) >= 2,
        "static cold parking cannot establish retention",
    )
    return parks


def _snapshot(board, vectors, image, image_at, stage_no, cmp_pins, locks):
    """Build a bounded stream of independent expected images, including RAM state."""
    wanted = set(cmp_pins)

    @lru_cache(maxsize=2)
    def phase(i):
        drive, held = vectors[i]
        if image_at is None:
            states, levels = image(board, drive, held)
        else:
            states, levels = image_at(stage_no, i, board, drive, held)
        require(
            states.keys() == board.blocks.keys()
            and levels.keys() == wanted
            and all(type(v) is int and 0 <= v <= 15 for v in levels.values()),
            "incomplete expected image or comparator strengths",
        )
        states = {q: normal(raw) for q, raw in states.items()}
        for points, expected, field in (
            (board.inputs, drive, "powered"),
            (board.outputs, held, "lit"),
        ):
            require(
                all(
                    anvil._parse(states[p])[1][field] == ("true" if bit == "1" else "false")
                    for p, bit in zip(points, expected, strict=True)
                ),
                "image disagrees with fixture pins",
            )
        signal = levels.copy()
        for p in locks:
            signal[p] = 15 if anvil._parse(states[p])[1]["powered"] == "true" else 0
        return states, signal

    return phase


def _verify(
    path, board, bounds, air, stage, previous, snapshot, cmp_pins, locks, config, capture,
    trace=None,
):
    launch = io.read(path / "launch.json")
    required = {"level.dat"} | {f"r.{x // 32}.{z // 32}.mca" for x, z in chunks(bounds)}
    require(
        launch["source"] == (previous["saved"] if previous else None),
        "cold load does not use the immediately preceding save",
    )
    require(
        set(launch["saved"]) == required
        and all(re.fullmatch("[a-f0-9]{64}", h) for h in launch["saved"].values()),
        "incomplete save fingerprint",
    )
    probes = cmp_pins + locks
    sources = io.source(board, probes, air, observe=trace is not None)
    tracker = None
    if trace is not None:
        from .bridge_trace import Tracker

        tracker = Tracker(path, board, trace, probes, config)
    row = io.validate(
        path, board, f"cold_{stage}", sources, config, len(chunks(bounds)), reload=bool(stage)
    )
    if previous:
        require(
            datetime.fromisoformat(previous["end_utc"]) < datetime.fromisoformat(row["start_utc"]),
            "overlapping cold JVMs",
        )
    observed = meter.audit(
        path,
        board,
        config,
        row["chunks"],
        capture,
        0,
        probes,
        reload=bool(stage),
        air=air,
        snapshot=snapshot,
        blind=trace is not None,
        tracker=tracker,
    )
    actual, levels = _decode(io.read(path / "anvil.json"), bounds)
    require(state_hash(actual, levels) == launch["anvil_crosscheck"], "Anvil crosscheck mismatch")
    final, signals = snapshot(len(board.vectors) - 1)
    meter.check_image(actual, final, "saved material")
    require(levels == {p: signals[p] for p in cmp_pins}, "saved comparator signal mismatch")
    initial, signals = snapshot(0)
    start = state_hash(initial, {p: signals[p] for p in cmp_pins})
    if previous:
        require(previous["final_image_sha256"] == start, "changed state or strength across reload")
    status = "PASS" if row["clean"] else "INVALID"
    return dict(
        **row,
        **observed,
        status=status,
        stage=stage,
        reload=bool(stage),
        saved=launch["saved"],
        initial_image_sha256=start,
        final_image_sha256=state_hash(actual, levels),
        initial=board.vectors[0][1],
        parked=board.vectors[-1][1],
        saved_blocks=len(actual),
        saved_comparators=len(levels),
        comparator_checks=len(cmp_pins) * len(board.vectors),
        lock_checks=len(locks) * len(board.vectors),
        saved_levels=sorted(set(levels.values())),
        pending_block_or_fluid_ticks=0,
    )


def cold(
    folder, board, image, stages, *, capture=1, image_at=None, replay=False, limit=io.DEFAULT_LIMIT,
    trace=None,
):
    """Verify a chain of four isolated launches, with all five parking boundaries bound.

    Each stage starts and ends with a full transaction of unchanged, all-low
    lever inputs. Pass image(board, drive, held) or a timeline-aware
    image_at(stage, index, board, drive, held). Both return a complete block
    state map and a map of all comparator coordinates to 0..15 strengths.
    """
    folder = Path(folder)
    stages = [list(map(tuple, s)) for s in stages]
    parks = _check_stages(board, stages, capture)
    cmp_pins, locks = _pins(board)
    require(cmp_pins or locks, "storage or signal probes required")
    config = io.settings(board, True, limit)
    if trace is not None:
        require(capture == 3 and board.group == 5, "expected a synchronous bridge")
        config["levelTrace"] = trace.settings(board, cmp_pins, locks, "cold")
    if replay and "stagingSettleSeconds" not in io.read(folder / "header.json")["config"]:
        require(io.read(folder / "result.json")["status"] == "INVALID",
                "a release cannot omit the registered staging delay")
        del config["stagingSettleSeconds"]
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    header = dict(
        format="minechip/hybrid-cold-1",
        base=io.BASE,
        game="Java 26.4",
        board=io.identity(board),
        capture=capture,
        config=config,
        parking=parks,
        vectors_sha256=io.sha(stages),
        probes_sha256=io.sha(cmp_pins + locks),
    )
    if trace is not None:
        header["trace_sha256"] = io.sha(trace.identity())
        header["trace_manifest"] = trace.manifest()
    io.freeze(folder / "header.json", header, replay)
    rows, world = [], None
    for n, vectors in enumerate(stages):
        current, bounds, air = _stage(board, vectors)
        expected = _snapshot(board, vectors, image, image_at, n, cmp_pins, locks)
        path = folder / f"stage{n}"
        try:
            if not replay:
                script = io.source(current, cmp_pins + locks, air, observe=trace is not None)[1]
                world = io.capture(
                    path, current, f"cold_{n}", script, config, world=world, bounds=bounds
                )
            record = _verify(
                path,
                current,
                bounds,
                air,
                n,
                rows[-1] if rows else None,
                expected,
                cmp_pins,
                locks,
                config,
                capture,
                trace,
            )
            require(record["take"] not in {r["take"] for r in rows}, "duplicated cold launch")
        except Exception as exc:
            if not replay:
                save(
                    folder / "failed.json",
                    dict(
                        stage=n,
                        kind=type(exc).__name__,
                        reason=io.public(exc),
                        hashes=io.hashes(path) if path.exists() else {},
                    ),
                )
            raise
        rows.append(record)
        print(
            f"{record['take']} | {record['status']} | {record['commands_placed']} placements | "
            f"{record['comparator_checks']} comparator samples",
            flush=True,
        )
        if record["status"] != "PASS":
            break
    require(
        {f.name for f in folder.iterdir() if f.is_dir()} == {f"stage{i}" for i in range(len(rows))},
        "unreported or missing cold attempt",
    )
    status = "CLOSED" if len(rows) == 4 and all(r["status"] == "PASS" for r in rows) else "INVALID"
    result = dict(
        status=status,
        base=io.BASE,
        game="Java 26.4",
        rounds=rows,
        loads=len(rows) - 1,
        header_sha256=digest(folder / "header.json"),
    )
    return io.freeze(folder / "result.json", result, replay)
