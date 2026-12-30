"""Run or recheck the full 16x16 game with only physical joystick inputs.

The independent queue player in tests/test_snake_board.py derives the same
input runs. The Java observer never receives an expected PC, lamp or Q.
"""

import argparse
import csv
import hashlib
import json
from pathlib import Path

from examples.snake import console as snake_play


def controls():
    # Durations count board edges, not moves. The first 57 segments include
    # a detour to obstruct the next fruit and exercise the occupied-site retry.
    runs = (
        (7, "wrap"),
        (98, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (46, "down+wrap"),
        (69, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (32, "down+wrap"),
        (69, "right+wrap"),
        (43, "down+wrap"),
        (69, "right+wrap"),
        (32, "down+wrap"),
        (69, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (46, "down+wrap"),
        (69, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (29, "down+wrap"),
        (72, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (43, "down+wrap"),
        (72, "right+wrap"),
        (98, "down+wrap"),
        (157, "left+wrap"),
        (44, "up+wrap"),
        (13, "left+wrap"),
        (59, "down+wrap"),
        (168, "right+wrap"),
        (29, "down+wrap"),
        (72, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (43, "down+wrap"),
        (72, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (29, "down+wrap"),
        (72, "right+wrap"),
        (43, "down+wrap"),
        (69, "right+wrap"),
        (29, "down+wrap"),
        (72, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (43, "down+wrap"),
        (72, "right+wrap"),
        (29, "down+wrap"),
        (69, "right+wrap"),
        (29, "down+wrap"),
        (72, "right+wrap"),
        (43, "down+wrap"),
        (69, "right+wrap"),
        (28, "down+wrap"),
        (22, "up"),
        (1, "reset"),
        (6, "idle"),
    )
    return ",".join(f"{duration}:{direction}" for duration, direction in runs)


def _recipe():
    path = Path(__file__).with_name("evidence") / "firmware.json"
    return json.loads(path.read_bytes())


def cached_controls():
    """Stop on the winning display after testing 22 more edges at rest."""
    runs = _recipe()["controls"]
    parts = []
    for n, mask in runs:
        keys = "+".join(k for i, k in enumerate(snake_play.INPUTS) if mask >> i & 1)
        parts.append(f"{n}:{keys or 'idle'}")
    text = ",".join([*parts, "22:up"])
    if snake_play.sequence(text) != [*runs, [22, 4]] or sum(n for n, _ in runs) != 2719:
        raise ValueError("invalid cached-firmware inputs")
    return text


def check_win(evidence, *, cached=False):
    """Apply the end-to-end criteria after the physical evidence has passed replay."""
    report = json.loads((evidence / "snake-audit.json").read_bytes())
    events = report["events"]
    win, stop = (2719, 2741) if cached else (3172, 3201)
    expected = cached_controls() if cached else controls()
    if not (
        report["status"] == "PASS"
        and report["segments"] == snake_play.sequence(expected)
        and report["edges"] == stop
        and (not cached or report["program_sha256"] == _recipe()["program_sha256"])
        and events["start"] == ([7] if cached else [7, 3201])
        and len(events["move"]) == 223
        and len(events["growth"]) == 29
        and events["win"] == [win]
        and events["reset"] == ([] if cached else [3195])
        and not events["collision"]
    ):
        raise ValueError("incorrect inputs, firmware or physical victory events")
    with (evidence / "snake.csv").open(newline="", encoding="ascii") as f:
        rows = list(csv.DictReader(f))
    if len(rows) != stop:
        raise ValueError("incomplete physical run")
    last = rows[win - 1]
    if not (
        last["alive"] == "0"
        and last["length"] == "32"
        and last["won"] == "1"
        and int(last["lamps_hex"], 16).bit_count() == 32
        and all(
            r["lamps_hex"] == last["lamps_hex"] and r["won"] == "1" for r in rows[win : win + 22]
        )
    ):
        raise ValueError("incorrect winning or stopped display")
    if not cached and not (
        rows[-1]["alive"] == "1"
        and rows[-1]["length"] == "3"
        and rows[-1]["lamps_hex"] == rows[6]["lamps_hex"]
    ):
        raise ValueError("incorrect restarted display")
    return report


def check_source(project, evidence, *, cached=False):
    """Independently map original pre-reduction RTL Qs into physical observation order."""
    from examples.snake import build, cpu, machine
    from rededa import open_program, rv32_assembler

    circuit = open_program.original(build.sources(), cpu.TOP, cpu.DEFINES)
    states = json.loads((project / "phase/state-map.json").read_bytes())
    names = [r["name"] for r in json.loads((project / "osc.json").read_bytes())["registers"]]
    slots = {key: circuit.state_bits[original] for original, key in states.items()}
    if len(slots) != len(states) or set(slots) != set(names) or len(names) != len(slots):
        raise ValueError("register projection is not a bijection")
    pins = [slots[name] for name in names]
    source = cpu.PROGRAM.with_name("cached.S") if cached else cpu.PROGRAM
    image = rv32_assembler.assemble(source.read_text(encoding="utf-8-sig"))
    board = machine.Board(json.loads(machine.encoded()), words=image.words)
    digest = hashlib.sha256()
    segments = snake_play.sequence(cached_controls() if cached else controls())
    actions = (mask for count, mask in segments for _ in range(count))
    with (
        (evidence / "raw-trace.csv").open(encoding="ascii", newline="") as raw,
        (evidence / "rom-reads.csv").open(encoding="ascii", newline="") as bus,
    ):
        for mask, row, port in zip(actions, csv.DictReader(raw), csv.DictReader(bus), strict=True):
            lamps = board.edge(mask)
            q = "".join(str(board.v[i]) for i in pins)
            pc = board.read("pc_word")
            if not (
                q == row["observed_q"]
                and lamps == int(row["observed"][::-1], 2)
                and pc == int(port["address"])
                and image.words[pc] == int(port["word"], 16)
            ):
                raise ValueError(f"original RTL mismatch at physical edge {board.edges}")
            digest.update(q.encode("ascii"))
    if sum(addr == 0x108 for _, _, addr, _ in board.bus) != 223:
        raise ValueError("incorrect number of CPU stores")
    return digest.hexdigest()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="run one fresh isolated game and save the evidence")
    mode.add_argument("--verify", type=Path, help="recheck an existing run without launching Java")
    p.add_argument("--rate", type=int, default=600)
    p.add_argument("--burn", type=Path, help="verified cached.S burn, stop at the winning screen")
    args = p.parse_args(argv)
    cached = args.burn is not None
    if cached:
        flash = json.loads((args.burn / "flash.json").read_bytes())
        if flash["program_sha256"] != _recipe()["program_sha256"]:
            p.error("--burn requires a verified cached.S image")
    actions = cached_controls() if cached else controls()
    evidence = snake_play.play(
        args.project,
        rate=args.rate,
        check=args.verify is None,
        controls=actions if args.verify is None else None,
        burn=args.burn,
        out=args.out,
        verify=args.verify,
    )
    r = check_win(evidence, cached=cached)
    digest = check_source(args.project, evidence, cached=cached)
    print(f"PASS | original RTL vs physical Q, ROM and lamps | Q SHA-256 {digest}")
    end = "parked at victory" if cached else "reset, restart"
    print(f"PASS | {r['edges']} edges, 223 moves, 29 fruits, win, 22 stationary edges, {end}")


if __name__ == "__main__":
    main()
