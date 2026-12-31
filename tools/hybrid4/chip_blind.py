"""Public 40-edge flash and offline blind validation for a signed ROM socket.

The console process gets only the physical world, monitor coordinates and
timing. Program material, expected states and regenerated traces stay on
the verifier side. A fresh attempt always starts from the same signed ZIP.
"""

from __future__ import annotations

import argparse
import csv
from hashlib import sha256
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from minechip import flash, flash_trial
from minechip.paths import ROOT
from rededa import anvil, program_patch, program_readback, program_rom
from rededa.export import runtime
from tools.quiet_host import QuietHost, clean_record
from tools.weave3_micro.meter import digest, require, save

from . import (
    chip_lab_board as boards,
    chip_lab_raw as raw,
    chip_lab_release as history,
    lab_io as io,
)

LEGACY_FORMAT = "minechip/hybrid-blind-flash-1"
FORMAT = "minechip/hybrid-blind-flash-2"
EDGES = 40
RAW = ("play-status.json", "initial-rom.csv", "rom-reads.csv", "raw-trace.csv")
META = ("flash.json", "program-rom.json", "changes.json", "readback.json", "run-trace.csv")
FACTORY = re.compile(r"flash_[0-9a-f]{10}")
FORBIDDEN = (
    "lab.json",
    "test.txt",
    "inspect.mcfunction",
    "osc.json",
    "program-rom.json",
    "program.hex",
    "program.bin",
    "flash.json",
    "vectors.json",
    "states.json",
    "run-trace.csv",
    "expected.csv",
    "build-only.txt",
    "watch.txt",
    "levels.csv",
    "failure.txt",
    "teardown-stall.txt",
)


def _sweep():
    # Exercise both nibbles of the immediate, every destination, the control
    # nibble and the unpaired MSB. Odd words output the preceding even
    # word's destination. Bit eleven stays low during every traversal.
    words = tuple(
        (int(i % 2 == 0) << 16)
        | (i << 12)
        | (((i // 2 + 4 * (i % 2)) & 7) << 8)
        | (((i - 1) & 15) << 4)
        | ((5 * i + 3) & 15)
        for i in range(16)
    )
    return program_rom.Shape(4, 17).hex(words)


def fixture(path):
    """Make one immutable 16x17 data image for the bare and packaged boards."""
    path = Path(path)
    require(path.suffix.lower() == ".hex", "the sweep is a .hex image")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as out:
        out.write(_sweep())
    return digest(path)


def _project(save_zip, pins):
    """Portable text projection of every block, comparator and tick in the ROM and halo."""
    _, lo, hi = program_readback._pins(json.dumps(pins).encode())
    captured = anvil._scan(save_zip, lo, hi, 1)
    return dict(
        archive_sha256=digest(save_zip),
        low=list(lo),
        high=list(hi),
        halo=1,
        versions=sorted(set(captured.versions)),
        blocks=[[*p, s] for p, s in sorted(captured.blocks.items())],
        comparators=[[*p, v] for p, v in sorted(captured.comparators.items())],
        ticks=[[*p, t, delay] for p, t, delay in sorted(captured.ticks)],
    )


def _decode(view, pins, archive):
    geo, lo, hi = program_readback._pins(json.dumps(pins).encode())
    require(
        view["archive_sha256"] == archive
        and view["low"] == list(lo)
        and view["high"] == list(hi)
        and view["halo"] == 1
        and view["versions"] == [5136],
        "wrong saved-world ROM extent, version or archive",
    )

    def table(key):
        result = {tuple(r[:3]): r[3] for r in view[key]}
        require(
            view[key] == [[*p, v] for p, v in sorted(result.items())]
            and all(
                len(p) == 3
                and all(
                    type(x) is int and a - 1 <= x <= b + 1
                    for a, x, b in zip(lo, p, hi, strict=True)
                )
                for p in result
            ),
            "aliased, reordered or off-tile saved projection",
        )
        return result

    blocks, voltages = table("blocks"), table("comparators")
    ticks = Counter((tuple(v[:3]), v[3], v[4]) for v in view["ticks"])
    require(
        not any(anvil._parse(v)[0] in program_readback._COMMAND_BLOCKS for v in blocks.values()),
        "command infrastructure in the ROM halo",
    )
    return program_readback._decode(blocks, geo), blocks, voltages, ticks


def _patch(board, source, old, image, trial):
    """Bind both physical projections to the pin map and exact editable delta."""
    report, patch, reread = (
        io.read(trial / k) for k in ("flash.json", "changes.json", "readback.json")
    )
    pins = io.read(board / "program-rom.json")
    seal = io.read(board / "closure.json")
    source_hash = seal["archive_sha256"]
    archive = report["archive_sha256"]
    shape = program_rom.Shape.pins(pins)
    before, origin, old_levels, old_ticks = _decode(old, pins, source_hash)
    after, blocks, levels, ticks = _decode(io.read(trial / "rom.json"), pins, archive)
    require(
        old_levels == levels
        and shape.hex(before) == (board / "firmware/program.hex").read_bytes()
        and after == tuple(image.words)
        and list(after) == reread["words"]
        and not any(
            all(a <= x <= b for a, x, b in zip(old["low"], p, old["high"], strict=True))
            for p, _, _ in old_ticks
        ),
        "incorrect old or new programming image, pending update or directly edited comparator",
    )
    selected = program_patch._settled(origin, pins, before, comparators=old_levels)
    changes, wakes = (
        program_patch._hex_changes(pins, before, after, selected, origin)
        if shape.strength
        else program_patch._changes(pins, before, after, selected)
    )
    projected = dict(origin)
    for edit in changes:
        p = tuple(edit["position"])
        value = program_patch._replacement(edit)
        if value == "air":
            del projected[p]
        else:
            projected[p] = value
    pending = Counter(((w["x"], w["y"], w["z"]), w["i"], w["t"]) for w in wakes)
    delta = [u ^ v for u, v in zip(before, after, strict=True)]
    count = sum(v.bit_count() for v in delta)
    hardware = flash.hardware(board, world=False)
    require(
        report["format"] == "minechip/flash-1"
        and report["status"] in ("BURNED", "VERIFIED")
        and all(report[k] == v for k, v in hardware.items() if k != "source_sha256")
        and report["file"] == source.name
        and report["source_sha256"] == patch["source_sha256"] == source_hash
        and reread["archive_sha256"] == patch["archive_sha256"] == archive
        and reread["status"] == patch["status"] == "PASS"
        and patch["runtime"] == "NOT_RUN"
        and report["pin_map_sha256"]
        == reread["pin_map_sha256"]
        == digest(trial / "program-rom.json")
        and shape.hex(after) == (trial / "firmware/program.hex").read_bytes()
        and digest(trial / "firmware/program.hex")
        == patch["hex_sha256"]
        == reread["hex_sha256"]
        == report["program_sha256"]
        and patch["before_hex_sha256"] == digest(board / "firmware/program.hex")
        and report["changed_bits"] == patch["changed_bits"] == count > 0
        and report["changed_words"]
        == patch["changed_words"]
        == [i for i, d in enumerate(delta) if d]
        and reread["mask_torches"]
        == report["mask_torches"]
        == patch["mask_torches"]
        == flash._mask_torches(pins, after)
        and patch["before_mask_torches"] == flash._mask_torches(pins, before)
        and patch["selected_address"] == selected == 0
        and patch["changes"] == changes
        and patch["scheduled_ticks"] == wakes
        and patch["scheduled_tick_count"] == report["scheduled_tick_count"] == len(wakes)
        and projected == blocks
        and old_ticks + pending == ticks
        and (
            not shape.strength
            or (
                patch["changed_contacts"] == len(changes)
                and patch["first_binary_bit"] == 4 * (shape.width // 4)
            )
        ),
        "unbound programming contact, physical wake, readback or changed master",
    )
    return report, dict(
        changed_bits=count,
        changed_contacts=len(changes),
        wakes=len(wakes),
        changed_words=len(patch["changed_words"]),
        comparator_states=len(levels),
        projection_sha256=digest(trial / "rom.json"),
    )


# The authenticated scope is the private take after JVM exit. Both --gameDir
# and the working directory in lab/run.ps1 point there. The verifier's
# build, burn and firmware trees are separate. Its shared client libraries
# and assets are not copies staged in the take.
VISIBILITY = "minechip/flash-game-directory-1"
_NESTED_INPUTS = frozenset({
    "program-rom.json", "inspect.mcfunction", "run-trace.csv", "expected.csv",
    "program.hex", "program.bin", "program.s", "program.asm", "program.lst",
    "osc.json", "vectors.json",
})


def _visibility(local):
    """Retain relative names and digests only, including nested saves and mods.

    Reject rather than follow a redirected directory. Scan the exact fresh
    game tree. There is no recursive inspection of the parent build or of
    shared asset/classpath locations. This is a post-exit audit, not a JVM
    sandbox or a claim about files removed before shutdown.
    """
    local = Path(local)
    files, special, listings = {}, [], []
    stack = [local]
    while stack:
        path = stack.pop()
        key = path.relative_to(local).as_posix()
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            special.append(key)
        elif path.is_dir():
            stack.extend(path.iterdir())
        elif path.is_file():
            files[key] = digest(path)
            # A renamed RV32 listing with regenerated line endings still
            # identifies its assembler. A launcher's arbitrary .lst file
            # is not an assembly listing merely because of that suffix.
            if path.suffix.casefold() in (".lst", ".txt", ".asm", ".s"):
                with path.open("rb") as stream:
                    first = stream.read(128).removeprefix(b"\xef\xbb\xbf").lstrip()
                if first.startswith(b"word  byte  machine   line  instruction"):
                    listings.append(key)
        else:
            special.append(key)
    data = dict(format=VISIBILITY, files=files, special=sorted(special), listings=sorted(listings))
    return dict(**data, sha256=io.sha(data))


def _private_inputs(board, source, image, text):
    """Identify the actual protected bytes even under a different file name."""
    names = {source.name.casefold()}
    hashes = {digest(source), sha256(image.binary()).hexdigest(),
              sha256(image.hex().encode("ascii")).hexdigest()}
    if text is not None:
        names.add(source.with_suffix(".lst").name.casefold())
        hashes.update(sha256(raw.encode("utf-8")).hexdigest() for raw in (text, image.listing()))
    for name in ("test.txt", "osc.json", "program-rom.json", "states.json", "vectors.json",
                 "firmware/program.hex", "firmware/program.bin", "run-trace.csv"):
        p = board / name
        if p.is_file() and p.stat().st_size:
            hashes.add(digest(p))
    return names, hashes


def _check_visibility(log, *, protected=None, legacy=False):
    """Bind selected raw files to a versioned, replayable game-tree inventory."""
    if legacy:
        require("visibility" not in log, "cannot downgrade a recursive blind inventory")
        return {}
    scan = log.get("visibility")
    require(isinstance(scan, dict) and set(scan) == {
        "format", "files", "special", "listings", "sha256"
    } and scan["format"] == VISIBILITY
            and scan["special"] == [] and scan["listings"] == []
            and scan["sha256"] == io.sha({k: v for k, v in scan.items() if k != "sha256"})
            and isinstance(scan["files"], dict), "incomplete or redirected blind game inventory")
    names, protected_hashes = protected if protected is not None else (set(), set())
    visible = scan["files"]
    folded = set()
    for key, h in visible.items():
        require(isinstance(key, str) and key and "\\" not in key and ":" not in key
                and all(p not in ("", ".", "..") for p in key.split("/"))
                and key.casefold() not in folded and isinstance(h, str)
                and re.fullmatch("[a-f0-9]{64}", h), "aliased or invalid game inventory")
        parts = key.casefold().split("/")
        folded.add(key.casefold())
        leaf = parts[-1]
        # Keep the original strict top-level protocol. Below it, ordinary
        # engine .bin/.lst files, logs, classes and region files are legal.
        # Check specific firmware and oracle identities throughout the tree.
        require(
            not (len(parts) == 1 and leaf in FORBIDDEN)
            and leaf not in _NESTED_INPUTS and leaf not in names
            and not leaf.endswith((".asm", ".s"))
            and not ("firmware" in parts[:-1] and leaf.endswith((".lst", ".hex", ".mem", ".bin")))
            and h not in protected_hashes,
            "source, listing or oracle exposed to the blind monitor",
        )
    for key, h in log["original_sha256"].items():
        physical = "logs/latest.log" if key == "latest.log" else key
        require(visible.get(physical) == h, "raw file differs from blind game inventory")
    require(visible.get("mods/probe.jar") == log["monitor_jar_sha256"],
            "monitor differs from blind game inventory")
    copied = {io.ALIASES.get(k, k) for k in log["original_sha256"] if k != "latest.log"}
    copied.add("lifecycle.txt")
    if "rotation.json" in log["files"]:
        copied.add("rotation.json")
    require(copied == set(log["files"]), "unexpected unbound portable game file")
    return dict(game_files=len(visible), game_inventory_sha256=scan["sha256"])


def _inventory(local, dest):
    """Retain even an incomplete console launch, without a save or runnable mod."""
    dest.mkdir(parents=True, exist_ok=False)
    source = io._collect(local, dest)
    for name in (*RAW, "well.json", "classes/fabric.mod.json", "options.txt"):
        if (local / name).is_file():
            boards.copy(local, dest, name)
            source[name] = digest(local / name)
    jars = {}
    jar = local / "mods/probe.jar"
    if jar.is_file():
        with ZipFile(jar) as bundle:
            for member in bundle.infolist():
                if not member.is_dir():
                    require(member.filename not in jars, "duplicate console mod file")
                    jars[member.filename] = sha256(bundle.read(member)).hexdigest()
    return dict(
        files=boards.inventory(dest),
        original_sha256=source,
        visibility=_visibility(local),
        forbidden=[k for k in FORBIDDEN if (local / k).exists()],
        monitor_files=jars,
        monitor_jar_sha256=digest(jar) if jar.is_file() else None,
    )


def _capture(project, source, trial):
    """Invoke the public CLI function once. Keep all attempts and never reuse the ZIP."""
    base = ROOT / "build/lab"
    seen = {p.name for p in base.glob("flash_*")}
    host = QuietHost()
    with TemporaryDirectory(prefix="blind-program-") as scratch:
        target = Path(scratch) / "burn"
        try:
            with host:
                flash.main(
                    [
                        str(project),
                        str(source),
                        "--out",
                        str(target),
                        "--world",
                        "--check",
                        str(EDGES),
                    ]
                )
        finally:
            save(trial / "host.json", host.record)
            for k in (*RAW, *META, "firmware/program.hex"):
                if (target / k).is_file():
                    boards.copy(target, trial, k)
            for ext in ("*.S", "*.asm", "*.lst"):
                for f in (target / "firmware").glob(ext):
                    boards.copy(target, trial, f.relative_to(target).as_posix())
            fresh = sorted(
                p.name
                for p in base.glob("flash_*")
                if p.name not in seen and p.is_dir() and FACTORY.fullmatch(p.name)
            )
            launches = {name: _inventory(base / name, trial / "raw" / name) for name in fresh}
            save(trial / "launches.json", launches)
            if (target / "flash.json").is_file():
                report = io.read(target / "flash.json")
                zip_file = target / flash.archive_name(report["top"])
                if zip_file.is_file():
                    save(
                        trial / "rom.json", _project(zip_file, io.read(target / "program-rom.json"))
                    )
        require(
            digest(project / flash.archive_name(report["top"])) == report["source_sha256"],
            "master changed after flashing",
        )


def _blind(trial, monitor, game, *, protected=None, legacy=False):
    take = game["lab"]
    launches = io.read(trial / "launches.json")
    require(
        FACTORY.fullmatch(take)
        and set(launches) == {take}
        and {p.name for p in (trial / "raw").iterdir()} == {take},
        "unexpected or missing fresh console launch",
    )
    folder = trial / "raw" / take
    log = launches[take]
    footprint = _check_visibility(log, protected=protected, legacy=legacy)
    files = boards.inventory(folder)
    jar = log["monitor_files"]
    manifest = io.read(folder / "classes/fabric.mod.json")
    require(
        files == log["files"]
        and not log["forbidden"]
        and all(
            files.get(io.ALIASES.get(k, k)) == h
            for k, h in log["original_sha256"].items()
            if k != "latest.log"
        )
        and re.fullmatch("[0-9a-f]{64}", log["original_sha256"]["latest.log"])
        and re.fullmatch("[0-9a-f]{64}", log["monitor_jar_sha256"])
        and "eda/FlashMonitor.class" in jar
        and all(
            n in ("META-INF/MANIFEST.MF", "fabric.mod.json")
            or re.fullmatch(r"eda/FlashMonitor(?:\$[A-Za-z0-9_]+)?\.class", n)
            for n in jar
        )
        and jar["fabric.mod.json"] == files["classes/fabric.mod.json"]
        and manifest["entrypoints"] == {"client": ["eda.FlashMonitor"]}
        and "mixins" not in manifest
        and all(k not in files for k in FORBIDDEN)
        and not (folder / "placement.txt").read_text(encoding="ascii").strip()
        and all(files[k] == digest(trial / k) for k in RAW)
        and io.read(folder / "well.json") == monitor
        and (folder / "well.json").read_bytes()
        == (json.dumps(monitor, indent=2, ensure_ascii=False) + "\n").encode(),
        "wrong JVM, nonblind input, an installation, or replaced physical observations",
    )
    lines = io.lifecycle(folder, log["original_sha256"]["latest.log"])
    pid = int((folder / "pid.txt").read_text(encoding="utf-8-sig"))
    require(
        pid > 0
        and any("Loading Minecraft 26.4 with Fabric Loader " in s for s in lines)
        and any("Stopping server" in s for s in lines)
        and any(
            "Saving chunks for level " in s and s.endswith("/minecraft:overworld") for s in lines
        ),
        "missing Java 26.4 lifecycle",
    )
    return dict(
        take=take,
        pid=pid,
        monitor_sha256=files["well.json"],
        monitor_class_sha256=jar["eda/FlashMonitor.class"],
        **footprint,
    )


def _observations(board, trial, report, sweep, *, protected=None, legacy=False):
    game = report["game"]
    require(game["edges"] == EDGES and game["mode"] == "blind-run-only", "wrong blind duration")
    cfg = flash_trial.plan(board, report["archive_sha256"], EDGES)
    launch = _blind(trial, cfg, game, protected=protected, legacy=legacy)
    replay = flash_trial.replay(board, trial, report)
    status = io.read(trial / "play-status.json")
    with (trial / "raw-trace.csv").open(encoding="ascii", newline="") as f:
        rows = list(csv.DictReader(f, strict=True))
    with (trial / "rom-reads.csv").open(encoding="ascii", newline="") as f:
        addresses = [int(r["address"]) for r in csv.DictReader(f, strict=True)]
    pins = io.read(board / "program-rom.json")
    order = [r["name"] for r in io.read(board / "osc.json")["registers"]]
    other = [i for i, k in enumerate(order) if k not in set(pins["address_q"])]
    data = ["".join(row["observed_q"][i] for i in other) for row in rows]
    lamps = [r["observed"] for r in rows]
    toggles = sum(a != b for a, b in zip(["0" * len(other), *data], data))
    require(
        len(rows) == len(addresses) == EDGES
        and len(order) == cfg["width"]
        and status["samples"] == EDGES == status["vector"] + 1
        and status["run_transitions"] == 2
        and status["lamp_count"] == len(cfg["lamps"]) == len(lamps[-1])
        and status["rate"] == cfg["rate"]
        and status["tick"] >= int(rows[-1]["fall_gt"]) + cfg["wait"] + cfg["period"]
        and int(status["last_led_hex"], 16) == int(lamps[-1][::-1], 2),
        "wrong duration, display, initialisation or drain of the blind observation",
    )
    if sweep:
        require(
            addresses == [(i + 1) % 16 for i in range(EDGES)]
            and replay["addresses"] == list(range(16))
            and replay["updates"] >= 4
            and len(set(lamps)) >= 3
            and toggles >= 4
            and len(set(data)) >= 3,
            "sequential sweep did not exercise every address, state and lamp bank",
        )
    return dict(
        **launch,
        register_bits=cfg["width"],
        period_gt=cfg["period"],
        lamp_bits=len(lamps[-1]),
        lamp_updates=replay["updates"],
        distinct_displays=len(set(lamps)),
        nonaddress_state_changes=toggles,
        addresses=replay["addresses"],
        edges=EDGES,
        run_transitions=2,
        raw_samples_sha256=replay["raw_samples_sha256"],
        rom_reads_sha256=replay["rom_reads_sha256"],
    )


def _audit_attempt(board, source, header, trial, replay):
    image, text, supplied = flash.socket_image(board, source)
    old = io.read(trial.parent / "master-rom.json")
    report, physical = _patch(board, source, old, image, trial)
    require(
        report["status"] == "VERIFIED"
        and report["supplied_words"] == supplied
        and report["nop_padding"] == len(image.words) - supplied
        and report["opcodes"] == flash._opcodes(image, flash.contract(board)),
        "assembled image shape or padding differs",
    )
    if text is not None:
        assembly = trial / "firmware" / flash.source_name(trial / "firmware")
        require(
            assembly.read_bytes() == text.encode("utf8")
            and assembly.with_suffix(".lst").read_bytes() == image.listing().encode("utf8"),
            "published assembly or listing changed",
        )
    legacy = replay and header["format"] == LEGACY_FORMAT
    observed = _observations(
        board, trial, report, header["sweep"], legacy=legacy,
        protected=None if legacy else _private_inputs(board, source, image, text),
    )
    host = io.read(trial / "host.json")
    require(
        raw.utc(header["selected_utc"]) < raw.utc(host["start_utc"]) < raw.utc(host["end_utc"]),
        "unordered blind witness",
    )
    records = boards.inventory(trial)
    records.pop("result.json", None)
    require(
        not any(Path(k).suffix.lower() in boards.NONPORTABLE for k in records),
        "nonportable blind evidence",
    )
    result = dict(
        status="PASS" if clean_record(host) else "INVALID",
        attempt=trial.name,
        start_utc=host["start_utc"],
        end_utc=host["end_utc"],
        files_sha256=io.sha(records),
        archive_sha256=report["archive_sha256"],
        program_sha256=report["program_sha256"],
        **physical,
        **observed,
    )
    return io.freeze(trial / "result.json", result, replay)


def _prepare(project, image, folder, attempts, replay):
    if not replay:
        require(
            runtime.load()["version"] == "26.4"
            and image.suffix.lower() in (".s", ".hex")
            and image.is_file()
            and not image.is_symlink(),
            "expected a Java 26.4 lab and .S or .hex image",
        )
        boards.copy_board(project, folder / "board")
        boards.copy(image.parent, folder / "input", image.name)
        seal = io.read(project / "closure.json")
        pins = io.read(project / "program-rom.json")
        save(folder / "master-rom.json", _project(project / flash.archive_name(seal["top"]), pins))
    saved = io.read(folder / "header.json") if replay else {}
    version = saved["format"] if replay else FORMAT
    require(version == FORMAT or (replay and version == LEGACY_FORMAT),
            "unsupported blind receipt version")
    files = boards.inventory(folder / "input")
    require(len(files) == 1, "expected one frozen blind input")
    name = next(iter(files))
    source = boards.safe(folder / "input", name)
    require(
        source.parent == folder / "input" and source.suffix.lower() in (".s", ".hex"),
        "unrecognized input type",
    )
    if replay:
        attempts = saved["max_attempts"]
    require(type(attempts) is int and 1 <= attempts <= 99, "invalid blind trial budget")
    return source, dict(
        format=version,
        game="Java 26.4",
        mode="blind-run-only",
        edges=EDGES,
        selected_utc=saved["selected_utc"] if replay else datetime.now(timezone.utc).isoformat(),
        max_attempts=attempts,
        input=name,
        input_sha256=files[name],
        sweep=source.read_bytes() == _sweep(),
        master_projection_sha256=digest(folder / "master-rom.json"),
        board_files_sha256=io.sha(boards.inventory(folder / "board")),
    )


def run(folder, *, project=None, image=None, attempts=3, replay=False):
    """Perform clean 40-edge trials. Only noisy complete attempts may be superseded."""
    folder = Path(folder)
    if replay and (folder / "failed.json").exists():
        return history.verify_failure(folder)
    if not replay:
        project, image = Path(project), Path(image)
        require(
            not folder.resolve().is_relative_to(project.resolve()),
            "keep evidence outside the signed board",
        )
        folder.mkdir(parents=True, exist_ok=False)
    try:
        source, head = _prepare(project, image, folder, attempts, replay)
        with boards.materialize(folder / "board") as board:
            cert = boards.certificate(board)
            require(cert["status"] == "CLOSED" and cert["loads"] == 2, "unreleased test board")
            head["board"] = cert
            head["command"] = [
                "minechip",
                "flash",
                "PROJECT",
                source.name,
                "--out",
                "BURN",
                "--world",
                "--check",
                str(EDGES),
            ]
            head = io.freeze(folder / "header.json", head, replay)
            rows = []
            for i in range(1, head["max_attempts"] + 1):
                trial = folder / f"attempt-{i:02d}"
                if not replay:
                    trial.mkdir()
                    _capture(project, source, trial)
                row = _audit_attempt(board, source, head, trial, replay)
                require(
                    all(prev["take"] != row["take"] for prev in rows)
                    and (not rows or raw.utc(rows[-1]["end_utc"]) < raw.utc(row["start_utc"])),
                    "reused, overlapping or reordered blind trial",
                )
                rows.append(row)
                if row["status"] == "PASS":
                    break
            require(
                {p.name for p in folder.iterdir() if p.is_dir()}
                == {"input", "board", *(r["attempt"] for r in rows)},
                "missing or surplus blind attempt",
            )
            require(
                boards.inventory(folder / "input") == {head["input"]: head["input_sha256"]}
                and io.sha(boards.inventory(folder / "board")) == head["board_files_sha256"]
                and digest(folder / "master-rom.json") == head["master_projection_sha256"],
                "changed blind input or qualification",
            )
            result = dict(
                format=head["format"],
                status=rows[-1]["status"],
                header_sha256=digest(folder / "header.json"),
                attempts=rows,
                edges=EDGES,
                input_sha256=head["input_sha256"],
                top=cert["top"],
                master_sha256=cert["archive_sha256"],
                signoff_sha256=cert["signoff_sha256"],
                layout_sha256=cert["layout_sha256"],
                socket_bits=cert.get("socket_bits"),
                checked_bits=cert["checked_bits"],
                selected=rows[-1]["attempt"] if rows[-1]["status"] == "PASS" else None,
            )
            return io.freeze(folder / "result.json", result, replay)
    except (Exception, SystemExit) as exc:
        if not replay:
            history.failed(folder, exc)
        raise


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("fixture", "run", "replay"))
    cli.add_argument("folder", type=Path)
    cli.add_argument("--project", type=Path)
    cli.add_argument("--image", type=Path)
    cli.add_argument("--attempts", type=int, default=3)
    args = cli.parse_args(argv)
    if args.action == "fixture":
        print(fixture(args.folder))
        return
    if args.action == "run" and (not args.project or not args.image):
        cli.error("supply --project and --image")
    result = run(
        args.folder,
        project=args.project,
        image=args.image,
        attempts=args.attempts,
        replay=args.action == "replay",
    )
    print(result["status"], result.get("selected"), flush=True)
    if result["status"] != "PASS":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
