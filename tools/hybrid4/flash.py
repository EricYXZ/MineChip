"""Blind M2 ROM programming, cold storage verification and signed read-only comparison.

Example call pattern for a signed pair::

    cold(path_a, port_a, old_words, new_words)
    cold(path_b, port_b, old_words, new_words)
    run(timing, (port_a, port_b), (path_a, path_b))

For offline verification invoke run(..., replay=True). That re-audits both
complete cold releases, plus every scored and discarded timing launch. No
client, network, saved world or compiler invocation is needed to replay.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import flash_records as records, lab, lab_io as io
from .flash_protocol import (
    PROGRAM_FORMAT,
    PROGRAM_SEEDS,
    Port,
    addresses,
    chains,
    contract,
    program,
    programs,
    workload,
)

__all__ = ["Port", "cold", "run", "verify_release", "verify_failure", "programs"]


def _proof(port):
    # Require the exact contact order and geometry again at each launch.
    return Port(
        port.fixture, port.cells, port.bits, port.image, port.probes, port.samples
    ).identity()


def _failed(folder, exc):
    files = {
        p.relative_to(folder).as_posix(): digest(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p != folder / "failed.json"
    }
    io.freeze(
        folder / "failed.json",
        dict(status="FAILED", kind=type(exc).__name__, reason=io.public(exc), files=files),
        False,
    )


def verify_failure(folder):
    """Audit the evidence inventory of a stopped run. It has no positive qualification status."""
    folder = Path(folder)
    saved = io.read(folder / "failed.json")
    actual = {
        p.relative_to(folder).as_posix(): digest(p)
        for p in sorted(folder.rglob("*"))
        if p.is_file() and p != folder / "failed.json"
    }
    require(
        saved["status"] == "FAILED" and saved["files"] == actual and actual,
        "altered failed ROM attempt",
    )
    return saved


def _levels(port, words):
    return [sorted({value >> pos & 15 for value in words}) for pos in range(0, port.width, 4)]


def _take(folder, port, trial, mode, tag, prior, *, warmup=0, replay=False, limit=io.DEFAULT_LIMIT):
    setup = contract(port, trial, mode, limit)
    board, bounds, _, _, sources, config = setup
    if not replay:
        records.capture(folder, port, board, tag, sources[1], config, bounds, prior)
    row = records.verify(folder, port, trial, tag, setup, prior, warmup)
    require(
        row["mode"] == mode and row["commands_placed"] == (len(board.blocks) if not prior else 0),
        "wrong ROM launch role",
    )
    return row


def _utc(text):
    dt = datetime.fromisoformat(text)
    require(dt.tzinfo is not None, "unbound ROM observation time")
    return dt


def cold(folder, port, first, second, *, replay=False, limit=io.DEFAULT_LIMIT):
    """Install once, program and hot-reflash in the same JVM, then verify three cold loads.

    Both payloads are sequences of sixteen unsigned words of the socket width.
    New output folders are required for retries. A failed chain is never spliced.
    """
    folder = Path(folder)
    identity = _proof(port)
    first, second = program(first, port.width), program(second, port.width)
    stages = chains(port.width, first, second)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    frozen = (
        io.read(folder / "header.json")["selected_utc"]
        if replay
        else datetime.now(timezone.utc).isoformat()
    )
    header = dict(
        format="minechip/rom-reflash-1",
        base=io.BASE,
        game="Java 26.4",
        board=identity,
        first=first,
        second=second,
        program_format=PROGRAM_FORMAT if (first, second) == programs(port.width) else "explicit",
        program_seeds=PROGRAM_SEEDS if (first, second) == programs(port.width) else None,
        selected_utc=frozen,
        limit=limit,
        control_sha256=io.sha([[d for d, _ in s.vectors] for s in stages]),
        parked=[s.held for s in stages],
        zero_reinstallation=True,
        role=["program", "verify", "verify", "verify"],
        loads=3,
    )
    io.freeze(folder / "header.json", header, replay)
    prior = None
    rows = []
    after = _utc(frozen)
    for n, trial in enumerate(stages):
        path = folder / f"stage{n}"
        try:
            row = _take(
                path,
                port,
                trial,
                "program" if n == 0 else "verify",
                f"rom_cold_{n}",
                prior,
                replay=replay,
                limit=limit,
            )
            require(
                after < _utc(row["start_utc"]) and row["take"] not in {s["take"] for s in rows},
                "overlapping, reordered or duplicated ROM launches",
            )
            require(
                row["saved_program_sha256"] == io.sha(second)
                and len(row["programmed"]) == (2 if n == 0 else 0),
                "failed in-place update",
            )
            if prior:
                require(
                    row["inventory_sha256"] == prior["inventory_sha256"],
                    "inventory changed during cold reload",
                )
            row.update(
                stage=n,
                reload=bool(n),
                status="PASS" if row["clean"] else "INVALID",
                reads=len(trial.addresses),
                distinct_addresses=len(set(trial.addresses)),
            )
            require(row["distinct_addresses"] == 16, "missed ROM word")
        except Exception as exc:
            if not replay:
                _failed(folder, exc)
            raise
        rows.append(row)
        print(
            f"{row['take']} | {row['status']} | {row['commands_placed']} placed | "
            f"{len(row['programmed'])} programming actions | {row['cell_reads']} storage reads",
            flush=True,
        )
        if not row["clean"]:
            break
        prior = row
        after = _utc(row["end_utc"])
    require(
        {p.name for p in folder.iterdir() if p.is_dir()} == {f"stage{n}" for n in range(len(rows))},
        "unreported cold ROM attempt",
    )
    closed = len(rows) == 4 and all(row["status"] == "PASS" for row in rows)
    result = dict(
        base=io.BASE,
        game="Java 26.4",
        status="CLOSED" if closed else "INVALID",
        header_sha256=digest(folder / "header.json"),
        rounds=rows,
        loads=len(rows) - 1,
        first_utc=rows[0]["start_utc"],
        last_utc=rows[-1]["end_utc"],
        first_sha256=io.sha(first),
        second_sha256=io.sha(second),
        changed_bits=sum((a ^ b).bit_count() for a, b in zip(first, second, strict=True)),
        changed_cells=sum(
            x != y for x, y in zip(port.encode(first), port.encode(second), strict=True)
        ),
        levels_per_nibble=_levels(port, second),
        readback_verified=closed,
    )
    return io.freeze(folder / "result.json", result, replay)


def verify_release(folder, port):
    folder = Path(folder)
    header = io.read(folder / "header.json")
    return cold(folder, port, header["first"], header["second"], limit=header["limit"], replay=True)


def _release(folder, port):
    record = verify_release(folder, port)
    require(
        record["status"] == "CLOSED"
        and record["loads"] == 3
        and record["readback_verified"]
        and record["changed_bits"] > 0
        and all(levels == list(range(16)) for levels in record["levels_per_nibble"]),
        "timed qualification needs all strengths, a real update and three cold loads",
    )
    return record, tuple(io.read(Path(folder) / "header.json")["second"])


def _group(path, order, pair, plans, prior, warmup, replay, limit):
    rows = []
    for i, label in enumerate(order):
        folder = path / f"{i}{label}"
        row = _take(
            folder,
            pair[label],
            plans[label],
            "read",
            f"rom_{path.name}_{i}{label}",
            prior[label],
            warmup=warmup,
            replay=replay,
            limit=limit,
        )
        require(
            not row["programmed"]
            and row["inventory_sha256"] == prior[label]["inventory_sha256"]
            and row["saved_program_sha256"] == prior[label]["saved_program_sha256"],
            "read trial altered storage",
        )
        row.update(board=label)
        rows.append(row)
        print(
            f"{row['take']} | {row['hz']:.6f} Hz {row['gt_per_s']:.2f} GT/s "
            f"{row['calls_per_cycle']:.2f} calls/read | clean={row['clean']}",
            flush=True,
        )
    require(
        {p.name for p in path.iterdir() if p.is_dir()} == {f"{i}{k}" for i, k in enumerate(order)},
        "unreported timed JVM",
    )
    summary = lab.group(order, rows)
    summary["id"] = path.name
    print(
        f"{path.name} valid={summary['valid']} jitter={summary['jitter']} gates={summary['gates']}",
        flush=True,
    )
    return io.freeze(path / "result.json", summary, replay)


def run(
    folder,
    pair,
    releases,
    *,
    scored=512,
    warmup=16,
    replay=False,
    attempts=12,
    limit=io.DEFAULT_LIMIT,
):
    """Time address and capture only. Every JVM clones its unchanged signed release.

    Pass (binary, strength) ports and the two corresponding cold folder paths.
    Both the literal program and the expected outputs are absent from test.txt
    and lab.json in every measured take.
    """
    require(type(attempts) is int and 1 <= attempts <= 999, "invalid retry budget")
    pair = dict(zip("AB", lab._pairs(pair), strict=True))
    folders = dict(zip("AB", map(Path, lab._pairs(releases)), strict=True))
    a, b = pair.values()
    require(
        a.bits == 1 and b.bits == 4 and a.width == b.width and len(a.probes) == len(b.probes),
        "wrong baseline, width or instrumentation",
    )
    tracks = {k: port.fixture.details.get("read_tracks") for k, port in pair.items()}
    require(
        all(type(n) is int and n > 0 for n in tracks.values()),
        "missing physically verified read track count",
    )
    results = {k: _release(folders[k], pair[k]) for k in "AB"}
    ra, rb = (results[k][0] for k in "AB")
    require(
        ra["first_sha256"] == rb["first_sha256"]
        and ra["second_sha256"] == rb["second_sha256"]
        and results["A"][1] == results["B"][1],
        "unequal ROMs",
    )
    first, second = programs(a.width)
    require(
        ra["first_sha256"] == io.sha(first) and ra["second_sha256"] == io.sha(second),
        "official timing must use the two independently seeded signed programs",
    )
    require(
        _utc(ra["last_utc"]) < _utc(rb["first_utc"])
        or _utc(rb["last_utc"]) < _utc(ra["first_utc"]),
        "overlapping releases",
    )
    prior = {k: results[k][0]["rounds"][-1] for k in "AB"}
    require(prior["A"]["parked"] == prior["B"]["parked"], "inequivalent initial lamp state")
    sequence = addresses(scored, warmup)
    plans = {k: workload(pair[k].width, results[k][1], prior[k]["parked"], sequence) for k in "AB"}
    require(plans["A"].vectors == plans["B"].vectors, "unequal read stimulus")
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    frozen = (
        io.read(folder / "header.json")["selected_utc"]
        if replay
        else datetime.now(timezone.utc).isoformat()
    )
    require(
        max(_utc(ra["last_utc"]), _utc(rb["last_utc"])) < _utc(frozen),
        "timing before cold releases",
    )
    header = dict(
        format="minechip/rom-pure-read-1",
        base=io.BASE,
        game="Java 26.4",
        mode="read",
        selected_utc=frozen,
        orders=list(lab.ORDERS),
        cycles=scored,
        warmup=warmup,
        limit=limit,
        max_jitter="1/10",
        controls_sha256=io.sha([d for d, _ in plans["A"].vectors]),
        programs=[ra["first_sha256"], ra["second_sha256"]],
        program_format=PROGRAM_FORMAT,
        program_seeds=PROGRAM_SEEDS,
        address_edges_per_pair=scored // 256,
        releases={k: digest(folders[k] / "result.json") for k in "AB"},
        boards={k: _proof(pair[k]) for k in "AB"},
    )
    header = io.freeze(folder / "header.json", header, replay)
    groups = []
    for order in lab.ORDERS:
        for j in range(1, attempts + 1):
            path = folder / f"{order}-{j:03d}"
            if not replay:
                path.mkdir()
            try:
                item = _group(path, order, pair, plans, prior, warmup, replay, limit)
            except Exception as exc:
                if not replay:
                    _failed(path, exc)
                raise
            groups.append(item)
            if item["valid"]:
                break
        else:
            raise ValueError(f"no clean {order} within the declared retry budget")
    require(
        {p.name for p in folder.iterdir() if p.is_dir()} == {g["id"] for g in groups},
        "unreported or missing read group",
    )
    result = lab.aggregate(header, groups)
    require(_utc(frozen) < _utc(result["first_utc"]), "overlap with cold trials")
    launches = [r["take"] for row in (ra, rb) for r in row["rounds"]]
    launches.extend(r["take"] for g in groups for r in g["runs"])
    require(len(launches) == len(set(launches)), "reused installation or read JVM")
    result.update(
        header_sha256=digest(folder / "header.json"),
        tracks=tracks,
        configuration_writes=0,
        distinct_address_edges=256,
    )
    result["gates"].update(
        fewer_tracks=result["tracks"]["B"] < result["tracks"]["A"],
        gain_above_observed_jitter=result["hz_gain"]
        > max(item["worst_jitter"] for item in result["metrics"].values()),
    )
    result["micro_pass"] = all(result["gates"].values())
    return io.freeze(folder / "result.json", result, replay)
