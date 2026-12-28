"""Reference semantics over decoded assembly, independent of ABI bit positions."""

from __future__ import annotations

from dataclasses import dataclass

from .boards import board

ZERO = (0,) * 8
STATE_ORDER = board("micro8").state
OUTPUT_ORDER = [f"led[{i}]" for i in range(8)]


def bits(value, width=8):
    if not 0 <= value < 1 << width:
        raise ValueError("value outside port width")
    return f"{value:0{width}b}"[::-1]


@dataclass(frozen=True)
class State:
    regs: tuple[int, ...] = ZERO
    ram: tuple[int, ...] = ZERO
    pc: int = 0
    led: int = 0

    def q(self, top="micro8"):
        # Only the serialization duplicates registers. The architectural ISA
        # has a single register array and two independent reads from it.
        rf = "".join(map(bits, self.regs))
        return (
            rf * len(board(top).banks)
            + "".join(map(bits, self.ram))
            + bits(self.pc, 4)
            + bits(self.led)
        )


@dataclass(frozen=True)
class Event:
    state: State
    dest: int | None = None
    store: int | None = None
    load: int | None = None
    taken: bool = False
    out: bool = False


def step(before, program, reset=False):
    """Execute one instruction using old register values throughout the edge."""
    if reset:
        return Event(State(before.regs, before.ram))
    inst = program[before.pc]
    op, args = inst.op, inst.args
    old = before.regs
    reg, ram = list(old), list(before.ram)
    led = before.led
    pc = (before.pc + 1) % 16
    dest = store = load = None
    taken = False
    if op == "LDI":
        dest, value = args
        reg[dest] = value
    elif op == "ADD":
        dest, a, b = args
        reg[dest] = (old[a] + old[b]) % 256
    elif op == "LD":
        dest, a = args
        load = old[a] % 8
        reg[dest] = before.ram[load]
    elif op == "ST":
        a, b = args
        store = old[a] % 8
        ram[store] = old[b]
    elif op == "OUT":
        led = old[args[0]]
    elif op == "BNZ":
        if old[args[0]] != 0:
            taken = True
            pc = args[1]
    elif op != "NOP":
        raise ValueError("unsupported instruction")
    return Event(
        State(tuple(reg), tuple(ram), pc, led), dest, store, load, taken, op == "OUT"
    )


def run(program, count, restarts=()):
    state = State()
    for edge in range(count):
        reset = edge in restarts
        event = step(state, program, reset)
        yield edge, reset, state, event
        state = event.state
