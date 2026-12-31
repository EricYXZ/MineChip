"""One non-retrying Java 26.4 launch, and its portable, content-bound observations."""

from __future__ import annotations

from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
import uuid

from minechip.paths import ROOT
from rededa.export import runtime
from rededa.verify import qualify
from tools.quiet_host import QuietHost, clean_record
from tools.weave3_micro import meter
from tools.weave3_micro.meter import digest, require, save

DEFAULT_LIMIT = 4_000_000
BASE = "0b6a9e002b8a0dbf20a0032a17056f906cd8bf35"
STANDARD = (
    "lab.json",
    "test.txt",
    "status.json",
    "initial.csv",
    "samples.csv",
    "states.csv",
    "timing.csv",
    "activity.csv",
    "events.csv",
    "wallclock.csv",
    "readback.txt",
    "pid.txt",
    "place.mcfunction",
    "inspect.mcfunction",
)
ALIASES = {"place.mcfunction": "placement.txt", "inspect.mcfunction": "inspection.txt"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def freeze(path, value, replay):
    value = json.loads(json.dumps(value, allow_nan=False))
    if replay:
        require(read(path) == value, f"changed {path.name}")
    else:
        require(not path.exists(), f"refusing to replace {path.name}")
        save(path, value)
    return value


def hashes(path):
    return {p.name: digest(p) for p in sorted(path.iterdir()) if p.is_file()}


def sha(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf8")
    ).hexdigest()


def public(error):
    summary = str(error).splitlines()[0] if str(error) else type(error).__name__
    return re.sub(r"(?i)(?:[a-z]:[\\/]|/(?:tmp|home|mnt|users)/).*", "<local>", summary)[:512]


def settings(board, cold, limit):
    require(type(limit) is int and 250_000 <= limit <= 10_000_000, "unsafe vector CSV limit")
    return dict(
        dynamic=True,
        fast=True,
        forceChunks=True,
        requireZero=False,
        minTicks=96 if cold else 16,
        quietTicks=24 if cold else 14,
        maxTicks=max(640 if cold else 48, 2 * board.period_gt),
        settleTicks=max(1024 if cold else 256, 4 * board.period_gt),
        lowImpact=True,
        heapMB=1536,
        timeoutSeconds=1800,
        failFast=True,
        vectorSprintLimit=limit,
        stagingSettleSeconds=8,
    )


def source(board, probes, air=(), *, observe=False):
    """Observe points only. Never substitute direct drives for real lever operations."""
    placement, script = meter.source(board)
    require(
        len(set(probes)) == len(probes) and all(p in board.blocks for p in probes),
        "missing or repeated probe",
    )
    require(not set(air).intersection(board.blocks), "halo watch overlaps board")
    before, tests = script.split("test ", 1)
    watches = "".join(f"watch {x} {y} {z}\n" for x, y, z in air)
    taps = "".join(f"probe {x} {y} {z}\n" for x, y, z in probes)
    if observe:
        return placement, before + watches + taps + "".join(
            f"observe {drive}\n" for drive, _ in board.vectors
        )
    return placement, before + watches + taps + "test " + tests


def identity(board):
    rows = [[*q, raw] for q, raw in sorted(board.blocks.items())]
    return dict(
        **board.geometry,
        details=board.details,
        period_gt=board.period_gt,
        group=board.group,
        voxels_sha256=sha(rows),
        pins_sha256=sha([board.inputs, board.outputs]),
        placement_sha256=sha256(meter.source(board)[0].encode("ascii")).hexdigest(),
    )


_ROTATED = re.compile(r"(\d{4}-\d\d-\d\d)-(\d+)\.log\.gz")


def _log_parts(log):
    """Keep the original launch when a fresh JVM spans local midnight."""
    previous = []
    for source in log.parent.glob("*.log.gz"):
        match = _ROTATED.fullmatch(source.name)
        require(match and source.is_file() and not source.is_symlink(),
                "unexpected rotated client log")
        previous.append((match[1], int(match[2]), source))
    return [p for _, _, p in sorted(previous)] + [log]


def _lifecycle(log, path):
    tokens = ("Loading Minecraft ", "Stopping server", "Saving worlds", "Saving chunks for level ")
    parts, lines = [], []
    for source in _log_parts(log):
        require(not source.is_symlink(), "redirected client log")
        opener = gzip.open if source.suffix == ".gz" else open
        with opener(source, "rt", encoding="utf8", errors="replace") as stream:
            picked = [line.rstrip("\r\n") for line in stream
                      if any(f"]: {token}" in line for token in tokens)]
        lines.extend(picked)
        parts.append(dict(name=source.name, sha256=digest(source), count=len(picked),
                          projected_sha256=sha(picked)))
    if len(parts) > 1:
        freeze(path / "rotation.json", parts, False)
    (path / "lifecycle.txt").write_text("\n".join(lines) + "\n", encoding="utf8")


def lifecycle(path, latest_sha256):
    lines = (path / "lifecycle.txt").read_text(encoding="utf8").splitlines()
    if (path / "rotation.json").is_file():
        chunks = read(path / "rotation.json")
        require(len(chunks) >= 2 and chunks[-1]["name"] == "latest.log" and
                chunks[-1]["sha256"] == latest_sha256, "changed final JVM log")
        names = []
        for part in chunks[:-1]:
            match = _ROTATED.fullmatch(part["name"])
            require(match, "unknown JVM log segment")
            names.append((match[1], int(match[2])))
        require(names == sorted(set(names)), "unordered or repeated JVM log")
        start = 0
        for part in chunks:
            size = part["count"]
            require(type(size) is int and size >= 0 and re.fullmatch("[0-9a-f]{64}", part["sha256"])
                    and sha(lines[start:start + size]) == part["projected_sha256"],
                    "changed rotated JVM lifecycle")
            start += size
        require(start == len(lines) and sum("Loading Minecraft " in row for row in lines) == 1,
                "incomplete or cross-launch JVM log")
    return lines


def _collect(local, path):
    """Retain original SHA-256 plus filtered lifecycle lines, never client logs or saves."""
    files = {}
    for name in (*STANDARD, "reload.txt", "failure.txt", "teardown-stall.txt", "levels.csv"):
        original = local / name
        if not original.is_file():
            continue
        files[name] = digest(original)
        target = path / ALIASES.get(name, name)
        if name == "failure.txt":
            lines = original.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            target.write_text("\n".join(map(public, lines)) + "\n", encoding="utf8")
        else:
            shutil.copyfile(original, target)
    log = local / "logs/latest.log"
    if log.is_file():
        files["latest.log"] = digest(log)
        _lifecycle(log, path)
    return files


def capture(path, board, tag, script, config, *, world=None, bounds=None):
    require(runtime.load()["version"] == "26.4", "wrong Java installation")
    require(re.fullmatch(r"[A-Za-z0-9_-]+", tag), "unexpected take label")
    path.mkdir()
    take = f"hy4_{tag}_{uuid.uuid4().hex[:16]}"
    local = ROOT / "build/lab" / take
    require(not local.exists(), "reused Java launch directory")
    saved = local / "saves/chip"
    # Allow the OS to drain writes from the preceding saved world before
    # re-opening it. Keep the 3 s sampler and all load vetoes unchanged.
    monitor = QuietHost(idle_intervals=6 if world is not None else 2)
    record = dict(take=take, source=None, idle_intervals=monitor.idle_intervals)
    if world is not None:
        from .cold import fingerprint

        record["source"] = fingerprint(world, bounds)
    save(path / "launch.json", record)
    try:
        with TemporaryDirectory(prefix="hybrid-", dir=ROOT / "build") as tmp:
            package = Path(tmp) / "board"
            meter.prepare(package, board)
            (package / "test.txt").write_text(script, encoding="ascii", newline="\n")
            save(package / "lab.json", config)
            with monitor:
                destination = qualify.run_lab(package, take, reload=world, _retry=False)
            require(destination == local, "launcher returned a different trial")
    except Exception as exc:
        record["launch_error"] = public(exc)
        raise
    finally:
        save(path / "host.json", monitor.record)
        record["raw_sha256"] = _collect(local, path)
        if bounds is not None and saved.is_dir():
            from .cold import save_snapshot

            try:
                record.update(save_snapshot(saved, bounds, path))
            except Exception as exc:
                record["scan_error"] = public(exc)
        save(path / "launch.json", record)
    return saved


def validate(path, board, tag, sources, config, chunks, *, reload=False):
    record = read(path / "launch.json")
    require(
        re.fullmatch(r"hy4_" + re.escape(tag) + r"_[a-f0-9]{16}", record["take"]),
        "wrong or reordered Java launch",
    )
    require(
        not record.get("launch_error") and not record.get("scan_error"),
        record.get("launch_error") or record.get("scan_error") or "launch failed",
    )
    files = hashes(path)
    names = set(STANDARD) | {"latest.log"} | ({"reload.txt"} if reload else set())
    if "levelTrace" in config:
        names.add("levels.csv")
    else:
        require("levels.csv" not in files, "additional trace in an uninstrumented trial")
    require(set(record["raw_sha256"]) == names, "missing evidence or failed Java trial")
    for key in names - {"latest.log"}:
        require(
            record["raw_sha256"][key] == files.get(ALIASES.get(key, key)),
            f"altered raw observation {key}",
        )
    require(re.fullmatch("[0-9a-f]{64}", record["raw_sha256"]["latest.log"]), "missing log digest")
    lines = lifecycle(path, record["raw_sha256"]["latest.log"])
    require(
        any("Loading Minecraft 26.4 with Fabric Loader " in line for line in lines)
        and any("Stopping server" in line for line in lines)
        and any(
            "Saving chunks for level " in line and line.endswith("/minecraft:overworld")
            for line in lines
        ),
        "incomplete Java 26.4 lifecycle",
    )
    pid = int((path / "pid.txt").read_text(encoding="utf-8-sig"))
    require(pid > 0, "missing JVM pid")
    placement, script = sources
    for file, expected in (("inspection.txt", placement), ("test.txt", script)):
        require((path / file).read_text(encoding="ascii") == expected, f"changed {file}")
    active = (path / "placement.txt").read_text(encoding="ascii")
    require(
        (not active.strip() if reload else active == placement)
        and (path / "reload.txt").exists() == reload
        and bool(record["source"]) == reload,
        "unexpected installation or reload",
    )
    require(read(path / "lab.json") == config, "changed lab settings")
    status = read(path / "status.json")
    require(
        status["status"] == "PASS"
        and status["phase"] == "FINISHED"
        and status["vector"] == len(board.vectors) - 1
        and status["reload"] is reload
        and not status["build_only"]
        and status["dynamic"]
        and status["errors"] == 0
        and status["total_vectors"] == len(board.vectors)
        and status["commands_placed"] == (0 if reload else len(board.blocks))
        and status["inspected_positions"] == len(board.blocks)
        and status["chunks"] == chunks
        and status["fast"]
        and status["min_ticks"] == config["minTicks"]
        and status["quiet_ticks"] == config["quietTicks"]
        and status["max_ticks"] == config["maxTicks"]
        and status["settle_ticks"] == config["settleTicks"]
        and not (path / "failure.txt").exists()
        and not (path / "teardown-stall.txt").exists(),
        "failed, truncated or mismatched Java trial",
    )
    host = read(path / "host.json")
    start, stop = (datetime.fromisoformat(host[key]) for key in ("start_utc", "end_utc"))
    require(
        start.tzinfo is not None and stop.tzinfo is not None and start < stop, "invalid time range"
    )
    return dict(
        take=record["take"],
        pid=pid,
        clean=clean_record(host),
        start_utc=host["start_utc"],
        end_utc=host["end_utc"],
        host_sha256=files["host.json"],
        hashes=files,
        commands_placed=status["commands_placed"],
        chunks=chunks,
    )
