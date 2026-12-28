"""Observe both VexRiscv Wishbone ports and writeback from the RTL itself.

There is deliberately no firmware, ISA model, instruction timing or expected
LED trace here. The only stimulus is a sequence of eight physical inputs.
"""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from examples.falling.native8 import _settle
from examples.frontend.serv_trace.generate import simulate
from rededa import gold, reference_rtl_native
from rededa.rtl import read_design

from .prepare import DEFINES, TOP, sources

INPUTS = ["reset", "prog", "slot[0]", "slot[1]", *(f"nibble[{i}]" for i in range(4))]
LEDS = [f"led[{i}]" for i in range(128)]
BUS = {
    "fetch": 1,
    "pc": 32,
    "instruction": 32,
    "request": 1,
    "d_ack": 1,
    "commit": 1,
    "write": 1,
    "db_addr": 32,
    "db_data": 32,
    "byte_en": 4,
}
CPU = {
    "writeBack_arbitration_isFiring": 1,
    "writeBack_PC": 32,
    "writeBack_INSTRUCTION": 32,
    "_zz_1": 1,  # The enable on the actual RegFilePlugin_regFile write port.
    "lastStageRegFileWrite_payload_address": 5,
    "lastStageRegFileWrite_payload_data": 32,
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _once(text, old, new):
    require(text.count(old) == 1, f"unexpected probe attachment at {old!r}")
    return text.replace(old, new, 1)


def synthesis():
    """The normal board. None of the observation pins enter this design."""
    g = read_design(
        sources(),
        TOP,
        defines=DEFINES,
        frontend="native",
        adder="kogge-stone",
        case_style="parallel",
    )
    require(g.clock == "clk" and list(g.inputs) == INPUTS, "wrong programmer interface")
    require(
        list(g.outputs) == LEDS and all(g.outputs[k] == g.state_bits[k] for k in LEDS),
        "expected 128 direct independently stored outputs",
    )
    bank = {f"cpu.RegFilePlugin_regFile[{row}][{bit}]" for row in range(32) for bit in range(32)}
    require(bank <= set(g.state_bits), "incomplete VexRiscv register file")
    return g


def _elaborate(g):
    # Tap the full buses *before* dead-cone pruning. For example, the ROM
    # normally consumes just 6 bits of PC, and the screen ignores store bit 31.
    core, board = [f.read_text(encoding="ascii") for f in sources()]
    width = sum(CPU.values())
    total = width + sum(BUS.values())
    core = _once(
        core,
        "module VexRiscv (",
        f"module VexRiscv (\n  output wire [{width - 1}:0] observed_cpu,",
    )
    # Only the first module is VexRiscv. Other modules implement the FIFO.
    first, terminator, rest = core.partition("endmodule")
    require(terminator and "observed_cpu" in first, "missing VexRiscv module")
    core = first + "assign observed_cpu = {" + ",".join(reversed(CPU)) + "};\n" + terminator + rest
    board = _once(
        board,
        "output reg [127:0] led",
        f"output reg [127:0] led, output wire [{total - 1}:0] observed",
    )
    board = _once(
        board,
        "VexRiscv cpu (",
        f"wire [{width - 1}:0] observed_cpu;\n    VexRiscv cpu (.observed_cpu(observed_cpu),",
    )
    board = _once(
        board,
        "endmodule",
        "assign observed = {observed_cpu," + ",".join(reversed(BUS)) + "};\nendmodule",
    )
    with TemporaryDirectory(prefix="vex-observe-") as folder:
        files = [Path(folder) / name for name in ("cpu.v", "board.sv")]
        for path, source in zip(files, (core, board), strict=True):
            path.write_text(source, encoding="ascii")
        module = reference_rtl_native.compile_module(files, TOP, defines=DEFINES)
    # Tapping dead high bits can retain extra storage in the observer only.
    # Every primary Q must still match by name and value, never by position.
    extra = sorted(set(module["netnames"]) - g.state_bits.keys())
    require(set(extra) <= set(g.dead_state), "observer introduced unexpected state")
    ref = gold.decode(module, [*g.state_bits, *extra], tool=gold.SELF_ENGINE)
    require(ref.clock == g.clock and list(ref.inputs) == INPUTS, "reference input mismatch")
    require(
        len(ref.outputs) == total + len(LEDS) and all(ref.outputs[k] == ref.state[k] for k in LEDS),
        "reference LED bindings differ",
    )
    taps = {}
    offset = 0
    for name, count in {**BUS, **CPU}.items():
        taps[name] = [ref.outputs[f"observed[{offset + i}]"] for i in range(count)]
        offset += count
    return ref, taps


class Observer:
    """Reusable elaboration. Each execution starts at the board's zero-Q state."""

    def __init__(self):
        self.graph = synthesis()
        self.ref, self.taps = _elaborate(self.graph)

    def run(self, switches, *, stop_writes=None):
        g, ref = self.graph, self.ref
        values = {"0": 0, "1": 1, "x": 2, "z": 2}
        state = list(ref.state.values())
        d_pins = list(ref.next_state.values())
        values.update(dict.fromkeys(state, 0))
        led_pins = [ref.outputs[k] for k in LEDS]
        q_count = len(g.state_bits)
        require(list(ref.state)[:q_count] == list(g.state_bits), "wrong Q correspondence")
        q = "0" * q_count
        edges, transcript = [], []
        stores = 0

        def number(name):
            result = 0
            for i, pin in enumerate(self.taps[name]):
                value = values[pin]
                require(value in (0, 1), f"unknown {name} at edge {edge}")
                result |= value << i
            return result

        def lights():
            return "".join("01"[values[pin]] for pin in led_pins)

        for edge, data in enumerate(switches):
            require(type(data) is int and 0 <= data <= 255, "expected eight input bits")
            inputs = f"{data:08b}"[::-1]
            values.update(zip(ref.inputs.values(), map(int, inputs), strict=True))
            _settle(ref.gates, values)
            if number("fetch"):
                transcript.append(f"FETCH {edge} {number('pc'):08x} {number('instruction'):08x}")
            if number("writeBack_arbitration_isFiring"):
                transcript.append(
                    f"RETIRE {edge} {number('writeBack_PC'):08x} {number('writeBack_INSTRUCTION'):08x}"
                )
            if number("_zz_1"):
                transcript.append(
                    f"RF {edge} {number('lastStageRegFileWrite_payload_address'):02x} "
                    f"{number('lastStageRegFileWrite_payload_data'):08x}"
                )
            ack, commit = number("d_ack"), number("commit")
            if number("request"):
                require(ack and commit and number("write"), f"unexpected bus cycle at edge {edge}")
                transcript.append(
                    f"STORE {edge} {number('db_addr'):08x} {number('db_data'):08x} {number('byte_en'):x}"
                )
                stores += 1
            else:
                require(not (ack or commit), "spurious data bus acknowledgement")
            before = lights()
            # Read every D before changing a single Q.
            next_state = [values[pin] for pin in d_pins]
            require(2 not in next_state, f"unknown next state at edge {edge}")
            after_q = "".join(map(str, next_state[:q_count]))
            require(
                simulate(g, inputs, q) == (before, after_q),
                f"unmodified synthesis graph disagrees with reference at edge {edge}",
            )
            values.update(zip(state, next_state, strict=True))
            after = lights()
            edges.append(
                dict(
                    edge=edge,
                    input_bits=inputs,
                    before_bits=before,
                    expected_bits=after,
                    q_before=q,
                    q_after=after_q,
                )
            )
            q = after_q
            transcript.append(
                f"EDGE {edge} {data:02x} {int(before[::-1], 2):032x} {int(after[::-1], 2):032x}"
            )
            if stores == stop_writes:
                break
        require(edges and (stop_writes is None or stores == stop_writes), "incomplete RTL run")
        transcript.append(f"DONE {len(edges)}")
        return edges, "\n".join(transcript) + "\n"
