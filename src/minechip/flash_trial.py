"""Run a programmed world blind, then check the samples against the frozen CPU."""

from __future__ import annotations

import csv
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

from rededa import gold, patterns, formal, runtime
from rededa.pnr.program_rom import Shape
from . import direct_socket
from .flash import (
    archive_name,
    digest,
    extract,
    contract,
    profile,
    read,
    require,
    verify_burn,
    write,
)
from .paths import ROOT

TRACE = "edge,segment,rise_gt,fall_gt,period_gt,high_gt,low_gt,sample_gt,run,clock,root,inputs,expected_q,observed_q,expected,observed,status"


def plan(project, archive, edges):
    cfg = direct_socket.monitor(project)
    with (project / "test.txt").open(encoding="ascii") as stream:
        states = [list(map(int, line.split()[1:])) for line in stream if line.startswith("state ")]
    probes = {}
    if states:
        # Probe the physical type as well as the position. A paired FF's
        # receiver is a bulb. A side-locked memory bit is the repeater itself.
        registers = read(project / "osc.json")["registers"]
        paths = read(project / "report.json")["clock_paths"]
        require(
            len(registers) == len(states) == len(paths)
            and {reg["name"] for reg in registers} == paths.keys(),
            "physical clock paths and state order differ",
        )
        kinds = []
        for reg, point in zip(registers, states, strict=True):
            path = paths[reg["name"]]
            if path.get("storage") == "locked_repeater":
                require(path["q"] == point, "incorrect locked memory probe")
                kinds.append("r")
            elif path.get("storage") == "copper_bulb":
                # A local TFFE can also have a feedback bulb. A blind sample
                # must bind the primary even when both settle to the same Q.
                require(path["q"] == point, "incorrect primary copper probe")
                kinds.append("b")
            else:
                require("master" in path, "unsupported register probe")
                kinds.append("b")
        probes["stateKinds"] = "".join(kinds)
        if cfg.get("distributed"):
            probes["distributed"] = True
    pins = read(project / "program-rom.json")
    require(4 <= edges <= 4096, "choose 4..4096 edges")
    return dict(
        format="minechip/flash-run-1",
        check=True,
        archive=archive,
        edges=edges,
        width=len(states),
        states=states,
        **probes,
        address=pins["address_probes"],
        data=pins["data_probes"],
        **{
            k: cfg[k]
            for k in ("switches", "lamps", "run", "root", "wait", "period", "delay", "rate")
        },
    )


def expected(project, words, count):
    """Interpret the *already compiled* open reference, no HDL compilation or placement."""
    spec = read(project / "osc.json")
    order = [r["name"] for r in spec["registers"]]
    from rededa.pnr import near_rom

    pins = read(project / "program-rom.json")
    names = pins["address_q"]
    paths = [order.index(n) for n in names]
    signed = read(project / "closure.json")
    top = signed["top"]
    direct = (project / "firmware/socket/gold.json").is_file()
    require(direct != (project / "socket-formal/gold.json").is_file(),
            "expected exactly one bound socket oracle")
    folder = "firmware/socket" if direct else "socket-formal"
    payload = read(project / folder / "gold.json")
    circuit = gold.decode(payload["modules"][top], order)
    data = pins.get("data_signals", near_rom.DATA)
    shape = Shape(len(names), len(data))
    target = contract(project)
    words = shape.validate(words) if target == "raw" else profile(target).validate(words)
    leads = pins.get("address_signals", near_rom._ADDR)
    require(len(data) == len(set(data)) and len(set(paths)) == len(paths),
            "invalid frozen ROM interface")
    rom = [circuit.inputs[k] for k in data]
    projected = set(leads) if direct else set()
    if direct:
        require(not any(circuit.initial_state.values()) and all(
            circuit.outputs[lead] == circuit.state[name]
            for lead, name in zip(leads, names, strict=True)
        ), "wrong direct reset or address wiring")
    visible = [key for key in circuit.outputs if key not in projected]
    if (project / "pin-map.json").is_file():
        actual = [p["name"] for p in read(project / "pin-map.json")["pins"] if p["kind"] == "output"]
        require(len(actual) == len(visible) and set(actual) == set(visible),
                "open proof differs from the signed output terminals")
        visible = pins.get("visible_outputs", actual)
        require(len(visible) == len(actual) and set(visible) == set(actual),
                "invalid visible output order")
    require(visible and (not direct_socket.output_count(signed)
            or direct_socket.output_count(signed) == len(visible)), "wrong frozen output width")
    outputs = [circuit.outputs[key] for key in visible]
    regs = [circuit.state[n] for n in order]
    ds = [circuit.next_state[n] for n in order]
    q = [False] * len(order)

    def step():
        a = sum(int(q[i]) << j for j, i in enumerate(paths))
        word = words[a]
        v = {"0": False, "1": True, "x": False, "z": False}
        v.update(dict.fromkeys(circuit.inputs.values(), False))
        v.update(zip(regs, q, strict=True))
        v.update((key, bool(word >> i & 1)) for i, key in enumerate(rom))
        for net, op, args in circuit.gates:
            v[net] = formal._gold_gate(patterns.Bool, op, [v[k] for k in args])
        return a, word, [v[k] for k in ds], "".join("1" if v[k] else "0" for k in outputs)

    address, word, nq, led = step()
    require(address == 0 and word == words[0], "unexpected reset vector")
    for _ in range(count):
        q = nq
        address, word, nq, led = step()
        yield address, word, "".join("1" if b else "0" for b in q), led


def _csv(path, fields):
    with path.open(encoding="ascii", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        require(reader.fieldnames == fields.split(","), f"invalid columns in {path.name}")
        rows = list(reader)
    require(
        all(None not in row and None not in row.values() for row in rows), "invalid monitor record"
    )
    return rows


def validate(project, out, evidence, config):
    """Compare only after Minecraft has closed. No reference values enter the JVM."""
    status = read(evidence / "play-status.json")
    period = config["period"]
    count = config["edges"]
    require(
        status["status"] == "PASS"
        and status["archive_sha256"] == config["archive"]
        and status["samples"] == count
        and status["run_transitions"] == 2,
        "incomplete blind observation",
    )
    readback = read(out / "readback.json")
    words = readback["words"]
    digits = (readback.get("width", 32) + 3) // 4
    boot = _csv(evidence / "initial-rom.csv", "sample_gt,address,word")
    require(
        len(boot) == 1 and boot[0]["address"] == "0" and boot[0]["word"] == f"{words[0]:0{digits}x}",
        "rewritten first word did not settle before RUN",
    )
    raw = _csv(
        evidence / "raw-trace.csv", "edge,rise_gt,fall_gt,sample_gt,inputs,observed_q,observed"
    )
    reads = _csv(evidence / "rom-reads.csv", "edge,sample_gt,address,word")
    require(len(raw) == len(reads) == count, "missing physical samples")
    first = int(raw[0]["rise_gt"])
    require(first > int(boot[0]["sample_gt"]), "initial read must precede the first rise")
    seen = set()
    changes = []
    size = len(config["lamps"]) if "lamps" in config else len(raw[0]["observed"])
    last = "0" * size
    records = []
    for i, (row, actual, ref) in enumerate(
        zip(raw, reads, expected(project, words, count), strict=True)
    ):
        address, word, q, led = ref
        require(len(led) == size and len(q) == config["width"], "wrong observed bank width")
        rise = first + i * period
        fall = rise + period // 2
        at = rise + config["delay"]
        require(
            row
            == dict(
                edge=str(i),
                rise_gt=str(rise),
                fall_gt=str(fall),
                sample_gt=str(at),
                inputs="0" * len(config.get("switches", row["inputs"])),
                observed_q=q,
                observed=led,
            ),
            f"physical CPU differs at edge {i}",
        )
        require(
            actual
            == dict(edge=str(i), sample_gt=str(at), address=str(address), word=f"{word:0{digits}x}"),
            f"physical ROM differs from the CPU PC at edge {i}",
        )
        seen.add(address)
        if led != last:
            changes.append(dict(edge=i + 1, led_hex=f"{int(led[::-1], 2):0{(size + 3) // 4}x}"))
        last = led
        records.append(
            [
                i,
                "run",
                rise,
                fall,
                period if i else "",
                period // 2,
                period // 2 if i else "",
                at,
                int(i + 1 < count),
                0,
                0,
                row["inputs"],
                q,
                row["observed_q"],
                led,
                row["observed"],
                "PASS",
            ]
        )
    return records, dict(
        status="PASS",
        edges=count,
        updates=len(changes),
        changes=changes,
        addresses=sorted(seen),
        clock_gt=period,
        first_word=boot[0]["word"],
        register_bits=config["width"],
        raw_samples_sha256=digest(evidence / "raw-trace.csv"),
        rom_reads_sha256=digest(evidence / "rom-reads.csv"),
        mode="blind-run-only",
    )


def observe(project, out, archive, cfg):
    """Record a clean pre-qualified image. The caller supplies its checked ROM readback."""
    take = "flash_" + uuid.uuid4().hex[:10]
    require(digest(archive) == cfg["archive"], "changed observation archive")
    with tempfile.TemporaryDirectory(prefix="minechip-blind-") as temp:
        folder = Path(temp)
        world = extract(archive, folder / "copy", top=read(project / "closure.json")["top"])
        settings = folder / "monitor.json"
        write(settings, cfg)
        print(f"Java 26.4 | blind RUN-only trial | {take}", flush=True)
        subprocess.run(
            [
                *runtime.lab_command(),
                "-Build",
                str(project),
                "-Take",
                take,
                "-Reload",
                str(world),
                "-Play",
                str(settings),
                "-WaitForExit",
            ],
            cwd=ROOT,
            check=True,
        )
    evidence = ROOT / "build" / "lab" / take
    records, game = validate(project, out, evidence, cfg)
    game["lab"] = take
    for filename in ("initial-rom.csv", "rom-reads.csv", "raw-trace.csv", "play-status.json"):
        shutil.copyfile(evidence / filename, out / filename)
    with (out / "run-trace.csv").open("w", encoding="ascii", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(TRACE.split(","))
        writer.writerows(records)
    return game


def check(project, out, edges):
    project, out = Path(project).resolve(), Path(out).resolve()
    report = verify_burn(project, out)
    require(report["status"] == "BURNED", "this image already has a successful trial")
    cfg = plan(project, report["archive_sha256"], edges)
    game = observe(project, out, out / archive_name(report["top"]), cfg)
    report.update(status="VERIFIED", game=game)
    write(out / "flash.json", report)
    return game


def replay(project, out, report):
    """Recompute the blind trial from saved Java samples after verifying the ROM."""
    trial = report["game"]
    cfg = plan(project, report["archive_sha256"], trial["edges"])
    rows, computed = validate(project, out, out, cfg)
    require(
        {k: v for k, v in trial.items() if k != "lab"} == computed,
        "blind RUN receipt differs from physical samples",
    )
    with (out / "run-trace.csv").open(encoding="ascii", newline="") as stream:
        recorded = list(csv.reader(stream, strict=True))
    require(
        recorded == [TRACE.split(","), *[list(map(str, row)) for row in rows]],
        "blind RUN comparison trace changed",
    )
    return computed
