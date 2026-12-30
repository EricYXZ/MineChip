"""Offline protocol tests. All terminal streams here are small synthetic test fixtures."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from zipfile import ZipFile

import pytest

from examples.snake import build, cpu
from examples.snake import console as snake
from minechip import flash
from rededa import program_readback, reference_rtl_native, runtime


def write(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(data) + "\n").encode("utf8"))
    return path


def save_csv(folder, name, header, rows):
    with (folder / name).open("w", encoding="ascii", newline="") as stream:
        csv.writer(stream).writerows([header.split(","), *rows])


@pytest.mark.parametrize(
    "text",
    [
        "",
        "4:up+left",
        "1:seed+seed",
        "5:UNKNOWN",
        "4097:idle",
        "-1:right",
        "0:idle",
        "2:clk",
        "4:run",
        "1:lamp",
        "1:up,,5:down",
        ",".join(["1:idle"] * 257),
    ],
)
def test_input_sequence_cannot_supply_a_clock_or_rom(text):
    with pytest.raises(ValueError):
        snake.sequence(text)


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    """Use the original unprojected board RTL as a small replayable test graph."""
    root = tmp_path_factory.mktemp("snake")
    module = reference_rtl_native.compile_module(build.sources(), cpu.TOP, defines=cpu.DEFINES)
    write(root, "socket-formal/gold.json", {"modules": {cpu.TOP: module}})
    names = list(module["netnames"])
    write(root, "phase/state-map.json", {k: k for k in names})
    signals = iter([[i, 64, 0] for i in range(8192)])
    contacts = {name: next(signals) for name in (*snake.INPUTS, "clk", "run")}
    pins = [
        dict(name=k, kind="clock" if k == "clk" else "run" if k == "run" else "input", contact=p)
        for k, p in contacts.items()
    ]
    pins.extend(dict(name=f"led[{i}]", kind="output", contact=next(signals)) for i in range(256))
    write(root, "pin-map.json", dict(pins=pins))
    write(
        root,
        "osc.json",
        dict(
            root=next(signals),
            run=contacts["run"],
            clock=contacts["clk"],
            sampleDelay=92,
            period_gt=100,
            registers=[{"name": n} for n in names],
        ),
    )
    write(
        root,
        "program-rom.json",
        dict(
            address_q=cpu.ADDRESS_Q,
            address_probes=[next(signals) for _ in range(6)],
            data_probes=[next(signals) for _ in range(32)],
        ),
    )
    (root / "test.txt").write_text(
        "".join("state %d %d %d\n" % tuple(next(signals)) for _ in names)
        + "test ignored-by-console\n"
    )
    archive = root / "vex_snake.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("MineChip-vex_snake/level.dat", b"private fixture")
    write(
        root,
        "closure.json",
        dict(
            top=cpu.TOP,
            status="CLOSED",
            lamp_panel={"size": [16, 16]},
            timing={"sample_gt": 110},
            clock=dict(status="PASS", period_gt=100, sample_delay_gt=92),
            archive_sha256=snake._sha(archive),
        ),
    )
    return root


def test_only_physical_coordinates_timing_and_controls_enter_game(reference):
    idle = snake.plan(reference)
    assert idle["rate"] == 600 and not idle["check"] and not idle["segments"]
    config = snake.plan(reference, check=True, controls="2:UP, 4:left+wrap,1:reset+seed")
    assert config["segments"] == [[2, 4], [4, 96], [1, 129]] and config["edges"] == 7
    assert set(config) == {
        "format",
        "archive",
        "check",
        "rate",
        "switches",
        "run",
        "root",
        "lamps",
        "states",
        "address",
        "data",
        "delay",
        "period",
        "wait",
        "edges",
        "segments",
    }
    assert len(config["switches"]) == 9 and len(config["lamps"]) == 256
    assert len(config["address"]) == 6 and len(config["data"]) == 32
    assert len(config["states"]) > 256 and snake._bits(16) == "000010000"
    assert not any(
        term in json.dumps(config)
        for term in ("expected", "firmware", "trail", "fruit", "head", "dead")
    )
    for value in (False, True, 199, 2401, 999999):
        with pytest.raises(ValueError):
            snake.plan(reference, rate=value)
    with pytest.raises(ValueError):
        snake.plan(reference, controls="1:up")


def synthetic_trace(project, dest, cfg):
    """Model only the test's wire protocol and timing, with no Java or Minecraft."""
    words = cpu.image().words
    keyboard = cfg["format"] == snake.KEY_FORMAT
    steps = snake.sequence(snake.KEY_SEGMENTS) if keyboard else cfg["segments"]
    actions = [mask for n, mask in steps for _ in range(n)]
    cycles = snake.expected(project, words, actions)
    raw = []
    rom = []
    segments = []
    arm = 90
    write(dest, "well.json", cfg)
    save_csv(dest, "initial-rom.csv", "sample_gt,address,word", [[arm + 110, 0, f"{words[0]:08x}"]])
    for index, (count, mask) in enumerate(steps):
        run = arm + 110
        start = len(raw)
        for step in range(count):
            rise = run + 8 + step * 100
            address, word, q, display = next(cycles)
            rom.append([len(raw), rise + 92, address, f"{word:08x}"])
            raw.append([len(raw), rise, rise + 50, rise + 92, snake._bits(mask), q, display])
        stop = raw[-1][2]
        segments.append([index, start, count, snake._bits(mask), arm, run, stop, stop + 210])
        arm = stop + 210
    save_csv(dest, "segments.csv", snake.SEGMENTS, segments)
    save_csv(dest, "raw-trace.csv", snake.RAW, raw)
    save_csv(dest, "rom-reads.csv", "edge,sample_gt,address,word", rom)
    pulls = sum((s[1] ^ (steps[i - 1][1] if i else 0)).bit_count() for i, s in enumerate(steps))
    write(
        dest,
        "play-status.json",
        dict(
            status="PASS",
            archive_sha256=cfg["archive"],
            samples=len(raw),
            lamp_count=256,
            segments=len(segments),
            run_transitions=2 * len(segments),
            switches_written=2 * len(segments) + pulls + (3 if keyboard else 0),
            peak_rate_limit=cfg["rate"],
            running=False,
            clock=False,
            tick=arm + int(keyboard),
            **({"key_events": snake.KEY_EVENTS} if keyboard else {}),
        ),
    )


@pytest.fixture
def synthetic_backend(reference, monkeypatch):
    archive = snake._sha(reference / (cpu.TOP + ".zip"))
    monkeypatch.setattr(
        snake, "check_release", lambda project: dict(top=cpu.TOP, archive=dict(sha256=archive))
    )

    def readback(project, *, archive):
        return dict(
            status="PASS",
            assembly="PASS",
            archive_sha256=snake._sha(archive),
            words=cpu.image().words,
            hex_sha256=cpu.image().hex(),
        )

    monkeypatch.setattr(program_readback, "readback", readback)
    monkeypatch.setattr(runtime, "lab_command", lambda: ["synthetic-lab"])

    def observe(args, cwd, check):
        assert check and args[0] == "synthetic-lab"
        settings = Path(args[args.index("-Play") + 1])
        cfg = snake._read(settings)
        copy = Path(args[args.index("-Reload") + 1])
        assert not copy.is_relative_to(reference)
        assert (copy / "level.dat").read_bytes() == b"private fixture"
        assert cfg["check"] == ("-WaitForExit" in args)
        if cfg["check"]:
            dest = cwd / "build/lab" / args[args.index("-Take") + 1]
            synthetic_trace(reference, dest, cfg)

    monkeypatch.setattr(snake.subprocess, "run", observe)


def test_default_scenario_on_real_rtl_and_isolated_reaudit(
    reference, synthetic_backend, monkeypatch, tmp_path
):
    monkeypatch.setattr(snake, "ROOT", tmp_path)
    evidence = tmp_path / "results"
    assert snake.main([str(reference), "--check", "--rate", "2400", "--out", str(evidence)]) == 0
    report = snake._read(evidence / "snake-audit.json")
    assert report["edges"] == 179 and report["period_gt"] == 100
    assert report["lamp_panel"] == [16, 16]
    assert report["lever_pulls"] == 34
    assert report["collisions"] == [{"edge": 169, "head": 156, "cause": "body"}]
    assert report["events"] == dict(
        start=[7, 176],
        move=[21, 43, 57, 71, 85, 99, 113, 127, 141, 155],
        turn=[113, 127, 141, 155],
        growth=[43, 141],
        pause=list(range(23, 31)),
        collision=[169],
        reset=[170],
        win=[],
    )
    assert [f["edge"] for f in report["changes"]] == [
        7,
        21,
        44,
        57,
        71,
        85,
        99,
        113,
        127,
        142,
        155,
        170,
        176,
    ]
    rows = list(csv.DictReader((evidence / "snake.csv").read_text().splitlines()))
    assert all(len(row["lamps_hex"]) == 64 for row in rows)
    assert [int(rows[i - 1]["head"]) for i in [7, 21, 43, 99, 113, 127, 141, 155, 169, 176]] == [
        118,
        119,
        120,
        124,
        140,
        141,
        157,
        156,
        156,
        118,
    ]
    assert [int(rows[i - 1]["length"]) for i in [21, 43, 141, 176]] == [3, 4, 5, 3]
    assert int(rows[43]["lamps_hex"], 16).bit_count() == 5
    assert (int(rows[141]["lamps_hex"], 16) >> 194) & 1
    assert int(rows[141]["lamps_hex"], 16).bit_count() == 6
    monkeypatch.setattr(
        snake.subprocess, "run", lambda *a, **kw: pytest.fail("must not start a game to verify")
    )
    assert snake.main([str(reference), "--verify", str(evidence)]) == 0
    broken = evidence / "snake.csv"
    broken.write_bytes(b"tampered\n")
    report["files"]["snake.csv"] = snake._sha(broken)
    write(evidence, "snake-audit.json", report)
    with pytest.raises(ValueError, match="decoded trace"):
        snake.play(reference, verify=evidence)
    with pytest.raises(ValueError, match="new evidence"):
        snake.play(reference, check=True, out=evidence)


@pytest.mark.parametrize(
    "name,col,replacement",
    [
        ("raw-trace.csv", 1, "9999"),
        ("raw-trace.csv", 4, "100000000"),
        ("raw-trace.csv", 5, "0"),
        ("raw-trace.csv", 6, "1"),
        ("rom-reads.csv", 2, "63"),
        ("rom-reads.csv", 3, "11223344"),
        ("segments.csv", 6, "555"),
        ("initial-rom.csv", 2, "00000013"),
    ],
)
def test_observer_fails_on_tampered_physical_readback(
    reference, tmp_path, synthetic_backend, name, col, replacement
):
    cfg = snake.plan(reference, check=True, controls="9:idle,1:reset")
    synthetic_trace(reference, tmp_path, cfg)
    path = tmp_path / name
    rows = list(csv.reader(path.read_text().splitlines()))
    assert rows[1][col] != replacement
    rows[1][col] = replacement
    save_csv(tmp_path, name, ",".join(rows[0]), rows[1:])
    with pytest.raises(ValueError):
        snake.validate(reference, tmp_path, cfg)


def test_burned_copy_needs_separate_receipt_and_never_modifies_master(
    reference, tmp_path, monkeypatch, synthetic_backend
):
    monkeypatch.setattr(snake, "ROOT", tmp_path)
    master = reference / "vex_snake.zip"
    before = master.read_bytes()
    burn = tmp_path / "other"
    burn.mkdir()
    with ZipFile(burn / master.name, "w") as z:
        z.writestr("MineChip-vex_snake-new/level.dat", b"private fixture")
    report = dict(top=cpu.TOP, archive_sha256=snake._sha(burn / master.name))
    monkeypatch.setattr(flash, "verify_burn", lambda p, b: report)
    result = snake.play(reference, check=True, controls="3:reset,10:seed+wrap", burn=burn)
    assert snake._read(result / "snake-audit.json")["archive_sha256"] == report["archive_sha256"]
    assert master.read_bytes() == before
    report["archive_sha256"] = None
    with pytest.raises(ValueError, match="burned"):
        snake.play(reference, check=True, burn=burn)


def test_continuous_key_contract_and_complete_edge_reaudit(
    reference, synthetic_backend, monkeypatch, tmp_path
):
    monkeypatch.setattr(snake, "ROOT", tmp_path)
    out = tmp_path / "keyboard"
    assert snake.main([str(reference), "--key-check", "--out", str(out)]) == 0
    config = snake._read(out / "well.json")
    # No target segments or state values are delivered to the controller.
    assert config["format"] == snake.KEY_FORMAT and config["check"]
    assert config["segments"] == [] and config["edges"] == 460
    report = snake._read(out / "snake-audit.json")
    assert report["segments"][:2] == [[256, 64], [8, 64]]
    assert report["events"]["reset"] == [280, 436]
    assert report["collisions"] == [{"edge": 426, "head": 127, "cause": "wall"}]
    snake.play(reference, verify=out)
    status = snake._read(out / "play-status.json")
    status["key_events"].remove("277:blur")
    write(out, "play-status.json", status)
    with pytest.raises(ValueError, match="keyboard events"):
        snake.play(reference, verify=out)
    with pytest.raises(ValueError, match="keyboard test requires"):
        snake.play(reference, key_check=True, burn=tmp_path)
    with pytest.raises(ValueError, match="keyboard test requires"):
        snake.plan(reference, check=True, controls="5:up", key_check=True)


def test_console_has_no_backdoor_for_cpu_or_display():
    source = Path(__file__).resolve().parents[1] / "src/minechip/lab/java/eda/SnakeConsole.java"
    java = source.read_text(encoding="utf8")
    assert java.count("((LeverBlock)state.getBlock()).pull(") == 1
    assert "switches.subList(0,8).contains(p)" in java
    for forbidden in (
        "setBlock(",
        "setBlockAndUpdate(",
        "performPrefixedCommand",
        "setGameMode(",
        "teleportTo(",
        "getCommands(",
        "setData(",
        "dispatchCommand(",
        "program.hex",
        "simulation.log",
        "0x2e00000000000000",
    ):
        assert forbidden not in java


@pytest.mark.parametrize("mask,edges,head", [(64, 147, 112), (64 | 4, 119, 246)])
def test_real_rtl_wraps_across_sixteen_columns_and_rows(reference, mask, edges, head):
    # East wraps from (15,7) to (0,7), north wraps from (6,0) to (6,15).
    actions = [mask] * edges
    _, _, bits, lamps = list(snake.expected(reference, cpu.image().words, actions))[-1]
    fields = snake._fields(reference)
    assert sum(int(bits[j]) << i for i, j in enumerate(fields["head"])) == head
    assert lamps[head] == "1" and bits[fields["dead"][0]] == "0"


@pytest.mark.parametrize(
    "top,width", [("vex_flash8", 8), ("vex_flash8_composter", 8), ("vex_snake", 16)]
)
def test_strict_nbt_placement_counts_each_panel_pin(tmp_path, top, width):
    from tools import paste_java_structure as paste
    from rededa import structure_nbt

    low = [-20, 50, -3]
    high = [low[0] + 2 * (width - 1), low[1] + 30, -3]
    outputs = {
        f"led[{i}]": [2 * (width - 1 - i % width), 2 * (15 - i // width), 0]
        for i in range(16 * width)
    }
    blocks = {
        tuple(a + b for a, b in zip(low, p, strict=True)): "redstone_lamp[lit=false]"
        for p in outputs.values()
    }
    file = tmp_path / (top + ".nbt")
    structure_nbt.write(file, name=top, low=low, high=high, blocks=blocks)
    manifest = dict(
        top=top,
        format="minechip/implementation-1",
        status="PASS",
        state="parked-layout",
        data_version=5136,
        origin="minimum-xyz",
        low=low,
        high=high,
        blocks=len(blocks),
        block_entities=0,
        size=[2 * width - 1, 31, 1],
        ports={"outputs": outputs},
        files={"nbt": {"name": file.name, "sha256": snake._sha(file)}},
    )
    write(tmp_path, "implementation.json", manifest)
    assert paste._meta(file)["lamp_count"] == width * 16
    outputs["led[0]"] = outputs["led[1]"]
    write(tmp_path, "implementation.json", manifest)
    with pytest.raises(ValueError, match="lamp panel"):
        paste._meta(file)
