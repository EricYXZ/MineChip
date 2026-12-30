"""Choose a low-transition instruction layout on the unchanged Snake board.

Enumerate the register pairs and ADD operand orders for the longest unrolled
cached loop fitting the 64-word ROM. Compare the same 223 decisions through
the memory-mapped interface, including the occupied-food detour. Only a model
of stable values at clock edges is used here, never a wattage estimate.
"""

from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
from itertools import groupby, permutations
import json
from pathlib import Path

from examples.snake import cpu, machine, victory
from examples.snake.console import sequence
from rededa import rv32_assembler, rv32_profile

snake_profile = rv32_profile.load("rv32-load-store")

EVIDENCE = machine.HERE / "evidence" / "firmware.json"
CACHED = machine.HERE / "cached.S"
REPEATS = (64 - 2 - 1) // 3  # start, initial load, jump
TAPS = ("head", "tail", "trail", "span", "food", "growing", "dead", "won", "led")


def program(head, delta, delta_first):
    """Keep the low byte of head in one architectural register across stores."""
    if head == delta or not {head, delta} <= {1, 2, 3}:
        raise ValueError("choose two different writable registers")
    first = f"""# Seed the accumulator from the hardware on every reset.
# The low byte of x{head} is the head index. Addition wraps modulo 256.
# x{delta} samples the latched turn. Each store commits one step.
start:
    sw x0, 0x10c(x0)
    lw x{head}, 0x100(x0)

loop:
"""
    left, right = (delta, head) if delta_first else (head, delta)
    body = f"""    lw x{delta}, 0x104(x0)
    add x{head}, x{left}, x{right}
    sw x{head}, 0x108(x0)

"""
    return first + body * REPEATS + "    jal x0, loop\n    .pad 64, addi x0, x0, 0\n"


def _state(board):
    return tuple(board.read(name) for name in TAPS)


def decisions(base):
    """Obtain the input at each LW 0x104 and the state at each matching SW 0x108."""
    ref = deepcopy(base)
    samples = []
    held = None
    for duration, mask in sequence(victory.controls()):
        for _ in range(duration):
            count = len(ref.bus)
            ref.edge(mask)
            if len(ref.bus) == count:
                continue
            addr = ref.bus[-1][2]
            if addr == 0x104:
                held = mask
            elif addr == 0x108:
                if held is None:
                    raise ValueError("missing joystick read")
                samples.append((held, _state(ref)))
                held = None
        if ref.read("won"):
            break
    if len(samples) != 223 or ref.edges != 3172 or not ref.read("won"):
        raise ValueError("factory game changed")
    return samples


def measure(base, words, samples):
    """Compare stable Q, post-edge physical address bits and 32 data lines."""
    board = deepcopy(base)
    board.words = snake_profile.validate(words)
    q = board.m["q"]
    previous = bytes(len(q))
    masks = []
    q_changes = rom_changes = pc_changes = 0

    def edge(mask):
        nonlocal previous, q_changes, rom_changes, pc_changes
        pc = board.read("pc_word")
        count = len(board.bus)
        board.edge(mask)
        masks.append(mask)
        after = board.read("pc_word")
        pc_changes += (pc ^ after).bit_count()
        rom_changes += (words[pc] ^ words[after]).bit_count()
        now = bytes(board.v[i] for i in q)
        q_changes += (
            int.from_bytes(previous, "little") ^ int.from_bytes(now, "little")
        ).bit_count()
        previous = now
        return board.bus[-1][2] if len(board.bus) > count else None

    # Only WRAP high at boot. Keep the direction through all fruit retries.
    for _ in range(32):
        if edge(64) == 0x10C:
            break
    else:
        raise ValueError("boot stalled")
    for move, (mask, expected) in enumerate(samples, 1):
        for _ in range(32):
            if edge(mask) == 0x108:
                break
        else:
            raise ValueError(f"CPU stalled before move {move}")
        if _state(board) != expected:
            raise ValueError(f"external state diverged on store {move}")
        for _ in range(33):
            if not board.read("growing"):
                break
            if edge(mask) is not None:
                raise ValueError("unexpected transaction during fruit placement")
        else:
            raise ValueError("fruit placement stalled")
    if not board.read("won"):
        raise ValueError("full game did not finish")
    return dict(
        edges=board.edges,
        q_changes=q_changes,
        pc_changes=pc_changes,
        rom_changes=rom_changes,
        torches=sum(word.bit_count() for word in words),
    ), [[len(list(run)), mask] for mask, run in groupby(masks)]


def rank(entry):
    # PC is already among the original 685 Qs. Do not count it twice.
    return entry["edges"], entry["q_changes"] + entry["rom_changes"], entry["torches"]


def study():
    base = machine.Board()
    if tuple(base.words) != cpu.image().words:
        raise ValueError("factory image differs from the desktop netlist")
    samples = decisions(base)
    factory, steps = measure(base, base.words, samples)
    if steps != sequence(victory.controls())[:-3]:
        raise ValueError("decisions do not reconstruct the factory control trace")
    candidates = []
    winner = None
    for head, delta in permutations((1, 2, 3), 2):
        for delta_first in (False, True):
            source = program(head, delta, delta_first)
            image = rv32_assembler.assemble(source)
            result, controls = measure(base, image.words, samples)
            row = dict(head=head, delta=delta, delta_first=delta_first, **result)
            candidates.append(row)
            if winner is None or rank(row) < rank(winner):
                winner, firmware, steps = row, source, controls
                program_hash = hashlib.sha256(image.hex().encode("ascii")).hexdigest()
    return firmware, dict(
        format="minechip/snake-firmware-1",
        reference=hashlib.sha256(machine.MACHINE.read_bytes()).hexdigest(),
        moves=len(samples),
        repeats=REPEATS,
        q_count=len(base.m["q"]),
        factory=factory,
        candidates=candidates,
        selected=winner,
        program_sha256=program_hash,
        controls=steps,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="compare with the checked-in artifacts")
    mode.add_argument(
        "--out", type=Path, help="write cached.S and firmware.json to a new directory"
    )
    args = p.parse_args(argv)
    if args.out is not None and args.out.exists():
        p.error("choose a new output directory")
    source, result = study()
    firmware = source.encode("ascii")
    data = (json.dumps(result, indent=2) + "\n").encode("ascii")
    if args.check:
        if CACHED.read_bytes() != firmware or EVIDENCE.read_bytes() != data:
            raise ValueError("stale firmware study or assembly")
    else:
        args.out.mkdir(parents=True)
        (args.out / "cached.S").write_bytes(firmware)
        (args.out / "firmware.json").write_bytes(data)
    print("PASS | 12 alternatives | 223 matching stores |", result["selected"])


if __name__ == "__main__":
    main()
