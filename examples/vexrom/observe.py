"""Read-only instrumentation for the VexRiscv ROM board. No ISA or frame model."""

from __future__ import annotations

from copy import copy
from pathlib import Path
from tempfile import TemporaryDirectory

from examples.frontend.serv_trace.generate import simulate
from examples.vexriscv import observe as vex
from rededa import gold, reference_rtl_native
from rededa.rtl import read_design

from .source import ADDRESS_Q, DEFINES, TOP, sources, words

require = vex.require


def _instrument(files, graph):
    """Keep the dedicated ROM instance and add observation pins on private copies."""
    cpu_file, rom_file, board_file = files
    cpu = cpu_file.read_text(encoding="ascii")
    board = board_file.read_text(encoding="ascii")
    core_bits = sum(vex.CPU.values())
    total = core_bits + sum(vex.BUS.values())
    cpu = vex._once(
        cpu,
        "module VexRiscv (",
        f"module VexRiscv (\n    output wire [{core_bits - 1}:0] observed_cpu,",
    )
    first, delimiter, rest = cpu.partition("endmodule")
    require(delimiter and "observed_cpu" in first, "wrong VexRiscv module")
    cpu = (
        first + "assign observed_cpu = {" + ",".join(reversed(vex.CPU)) + "};\n" + delimiter + rest
    )
    board = vex._once(
        board,
        "output reg [127:0] led",
        f"output reg [127:0] led, output wire [{total - 1}:0] observed",
    )
    board = vex._once(
        board,
        "VexRiscv cpu (",
        f"wire [{core_bits - 1}:0] observed_cpu;\n    VexRiscv cpu (.observed_cpu(observed_cpu),",
    )
    board = vex._once(
        board,
        "endmodule",
        "assign observed = {observed_cpu," + ",".join(reversed(vex.BUS)) + "};\nendmodule",
    )
    with TemporaryDirectory(prefix="vexrom-probe-") as tmp:
        core, wrapper = Path(tmp) / "cpu.v", Path(tmp) / "board.sv"
        core.write_text(cpu, encoding="ascii")
        wrapper.write_text(board, encoding="ascii")
        module = reference_rtl_native.compile_module(
            [core, rom_file, wrapper], TOP, defines=DEFINES
        )
    extra = sorted(set(module["netnames"]) - graph.state_bits.keys())
    require(set(extra) <= set(graph.dead_state), "unexpected extra observer state")
    ref = gold.decode(module, [*graph.state_bits, *extra], tool=gold.SELF_ENGINE)
    require(
        ref.clock == "clk"
        and list(ref.inputs) == vex.INPUTS
        and len(ref.outputs) == total + len(vex.LEDS)
        and all(ref.outputs[k] == ref.state[k] for k in vex.LEDS),
        "incorrect reference interface",
    )
    taps = {}
    offset = 0
    for key, n in {**vex.BUS, **vex.CPU}.items():
        taps[key] = [ref.outputs[f"observed[{offset + i}]"] for i in range(n)]
        offset += n
    return ref, taps


def effective_word(raw, addr, values, control):
    """Check nibble writes in external bit order, independent of the hardware mux."""
    if addr not in (0, 16):
        return raw
    piece = addr // 16
    value = raw
    for half in range(2):
        data = values[2 * piece + half]
        if data is not None:
            shift = 20 + 4 * half
            value = (value & ~(15 << shift)) | data << shift
    if (control & 3) == 2 and (control & (4 << piece)):
        reverse = int(f"{(value >> 20) & 15:04b}"[::-1], 2)
        value = (value & ~(15 << 20)) | reverse << 20
    return value


class Observer(vex.Observer):
    """Compare a fresh reference execution to the uninstrumented native RTL."""

    def __init__(self):
        files = sources()
        self.image = words()
        self.graph = g = read_design(
            files, TOP, defines=DEFINES, adder="prefix", case_style="parallel"
        )
        require(
            g.clock == "clk"
            and list(g.inputs) == vex.INPUTS
            and list(g.outputs) == vex.LEDS
            and all(g.outputs[k] == g.state_bits[k] for k in vex.LEDS)
            and all(
                g.net_names[f"pc_word[{i}]"] == g.state_bits[k] for i, k in enumerate(ADDRESS_Q)
            ),
            "wrong clock, panel or ROM address driver",
        )
        self.ref, self.taps = _instrument(files, g)
        # Observation-only expression roots in a separate view of the DAG.
        # These sample all raw word bits, including bits used only by a patch.
        self.probe = copy(g)
        self.probe.outputs = {
            "fetch": g.net_names["fetch"],
            **{
                f"{k}[{i}]": g.net_names[f"{k}[{i}]"]
                for k, n in (
                    ("pc_word", 6),
                    ("rom_data", 32),
                    ("instruction", 32),
                    ("patch_valid", 4),
                )
                for i in range(n)
            },
        }

    def reads(self, edges, events):
        """Check every combinational ROM read and each accepted instruction fetch."""
        patches = [None] * 4
        fetches = {f["edge"]: f for f in events["fetches"]}
        result = []
        for row in edges:
            edge = row["edge"]
            data = int(row["input_bits"][::-1], 2)
            bits, after = simulate(self.probe, row["input_bits"], row["q_before"])
            require(after == row["q_after"], f"ROM probe D mismatch at edge {edge}")
            addr = int(bits[1:7][::-1], 2)
            raw = int(bits[7:39][::-1], 2)
            delivered = int(bits[39:71][::-1], 2)
            valid = int(bits[71:75][::-1], 2)
            expect = sum((n is not None) << i for i, n in enumerate(patches))
            require(
                valid == expect
                and self.image[addr] == raw
                and delivered == effective_word(raw, addr, patches, data),
                f"wrong ROM or patch selection at edge {edge}",
            )
            fetch = fetches.get(edge)
            require((bits[0] == "1") == bool(fetch), f"fetch strobe mismatch at edge {edge}")
            if fetch:
                require(
                    ((fetch["pc"] >> 2) & 63) == addr and int(fetch["word"], 16) == delivered,
                    f"reference instruction differs at edge {edge}",
                )
                result.append(
                    dict(
                        edge=edge,
                        pc=fetch["pc"],
                        address=addr,
                        raw=f"{raw:08x}",
                        valid=valid,
                        instruction=f"{delivered:08x}",
                    )
                )
            if data & 3 == 3:
                patches[(data >> 2) & 3] = data >> 4
        require(len(result) == len(events["fetches"]), "missing ROM fetch")
        return result
