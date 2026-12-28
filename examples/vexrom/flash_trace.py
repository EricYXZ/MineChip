"""Execute a replaceable image on one previously elaborated Vex socket.

Only the PC register outputs select the ROM word. The two native evaluators
are constructed without knowing any program. The ISA checker runs afterwards.
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
import hashlib
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling.native8 import _settle
from examples.falling.well8 import Wells, rows
from examples.frontend.qualify import metric, write
from examples.frontend.serv_trace.generate import simulate
from examples.vexriscv import evidence, generate as prior, observe as vx, prepare
from examples.vexrom import assembler, socket, source
from examples.vexrom.observe import effective_word
from rededa import gold, open_program, reference_rtl_native
from rededa.rv32_profile import kind, validate

require = vx.require
TOP = socket.TOP
PAIRED = source.HERE / "paired.S"


def _observe(files, g):
    """Add full PC, writeback and data probes to a private observation copy."""
    cpu, board = [p.read_text(encoding="ascii") for p in files]
    width = sum(vx.CPU.values())
    total = width + sum(vx.BUS.values())
    cpu = vx._once(
        cpu,
        "module VexRiscv (",
        f"module VexRiscv (\n    output wire [{width - 1}:0] observed_cpu,",
    )
    first, end, rest = cpu.partition("endmodule")
    require(end and "observed_cpu" in first, "unexpected CPU module")
    cpu = first + "assign observed_cpu = {" + ",".join(reversed(vx.CPU)) + "};\n" + end + rest
    board = vx._once(
        board,
        "output reg [127:0] led",
        f"output reg [127:0] led, output wire [{total - 1}:0] observed",
    )
    board = vx._once(
        board,
        "VexRiscv cpu (",
        f"wire [{width - 1}:0] observed_cpu;\n    VexRiscv cpu (.observed_cpu(observed_cpu),",
    )
    board = vx._once(
        board,
        "endmodule",
        "assign observed = {observed_cpu," + ",".join(reversed(vx.BUS)) + "};\nendmodule",
    )
    with TemporaryDirectory(prefix="vex-ports-") as tmp:
        paths = [Path(tmp) / n for n in ("cpu.v", "flash.sv")]
        for file, text in zip(paths, (cpu, board), strict=True):
            file.write_text(text, encoding="ascii")
        module = reference_rtl_native.compile_module(paths, TOP, defines=socket.DEFINES)
    extra = sorted(set(module["netnames"]) - g.state_bits.keys())
    require(set(extra) <= set(g.dead_state), "unexpected observer storage")
    ref = gold.decode(module, [*g.state_bits, *extra], tool=gold.SELF_ENGINE)
    require(
        ref.clock == g.clock == "clk"
        and list(ref.inputs) == list(g.inputs) == [*vx.INPUTS, *open_program.DATA]
        and list(ref.state)[: len(g.state_bits)] == list(g.state_bits)
        and all(ref.outputs[k] == ref.state[k] for k in vx.LEDS),
        "observation bindings differ",
    )
    taps = {}
    offset = 0
    for name, size in {**vx.BUS, **vx.CPU}.items():
        taps[name] = [ref.outputs[f"observed[{i + offset}]"] for i in range(size)]
        offset += size
    return ref, taps


class Observer:
    """A reusable open machine. full_core selects the independent full CPU comparison."""

    def __init__(self, *, full_core=False):
        files = socket.open_sources()
        if full_core:
            files = [prepare.sources()[0], files[-1]]
        self.core_sha256, self.board_sha256 = (
            hashlib.sha256(p.read_bytes()).hexdigest() for p in files
        )
        self.graph = open_program.original(files, TOP, socket.DEFINES)
        open_program.check_interface(self.graph, socket.ADDRESS_Q)
        self.ref, self.taps = _observe(files, self.graph)

    def run(self, words, controls, *, stop_writes=None):
        require(
            len(words) == 64 and all(type(v) is int and 0 <= v < 1 << 32 for v in words),
            "expected 64 raw ROM words",
        )
        g, ref = self.graph, self.ref
        q_count = len(g.state_bits)
        q = "0" * q_count
        states = list(ref.state.values())
        data_pins = list(ref.next_state.values())
        leds = [ref.outputs[k] for k in vx.LEDS]
        values = {"0": 0, "1": 1, "x": 2, "z": 2}
        values.update(dict.fromkeys(states, 0))
        address = [ref.state[k] for k in socket.ADDRESS_Q]
        valid = [ref.state[f"patch_valid[{i}]"] for i in range(4)]
        edges, log, reads = [], [], []
        written = 0
        patched = [None] * 4

        def number(pins):
            bits = [values[pin] for pin in pins]
            require(2 not in bits, "unknown bit on an active Vex probe")
            return sum(v << i for i, v in enumerate(bits))

        def read(name):
            return number(self.taps[name])

        for edge, control in enumerate(controls):
            require(type(control) is int and 0 <= control < 256, "bad programmer input")
            addr = number(address)
            raw = words[addr]
            pins = f"{control:08b}"[::-1]
            bus = pins + f"{raw:032b}"[::-1]
            values.update(zip(ref.inputs.values(), map(int, bus), strict=True))
            _settle(ref.gates, values)
            mask = number(valid)
            require(
                mask == sum((x is not None) << i for i, x in enumerate(patched)), "wrong patch mask"
            )
            selected = kind(raw, addr)
            want = (
                effective_word(raw, addr, patched, control)
                if selected == "addi"
                else raw
                if selected
                else 0x13
            )
            inst = read("instruction")
            require(inst == want, f"hardware instruction guard differs at edge {edge}")
            if read("fetch"):
                pc = read("pc")
                require(pc & 255 == 4 * addr, f"PC and instruction pins differ at {edge}")
                log.append(f"FETCH {edge} {pc:08x} {inst:08x}")
                reads.append(
                    dict(
                        edge=edge,
                        pc=pc,
                        address=addr,
                        raw=f"{raw:08x}",
                        valid=mask,
                        instruction=f"{inst:08x}",
                    )
                )
            if read("writeBack_arbitration_isFiring"):
                log.append(
                    f"RETIRE {edge} {read('writeBack_PC'):08x} {read('writeBack_INSTRUCTION'):08x}"
                )
            if read("_zz_1"):
                log.append(
                    f"RF {edge} {read('lastStageRegFileWrite_payload_address'):02x} "
                    f"{read('lastStageRegFileWrite_payload_data'):08x}"
                )
            if read("request"):
                require(
                    read("d_ack") and read("commit") and read("write"), "invalid Wishbone write"
                )
                log.append(
                    f"STORE {edge} {read('db_addr'):08x} {read('db_data'):08x} {read('byte_en'):x}"
                )
                written += 1
            else:
                require(not (read("d_ack") or read("commit")), "spurious bus acknowledge")
            before = number(leds)
            after = [values[pin] for pin in data_pins]
            require(2 not in after, "unknown next state")
            next_q = "".join(map(str, after[:q_count]))
            prev = f"{before:0128b}"[::-1]
            require(simulate(g, bus, q) == (prev, next_q), f"open RTL differs at edge {edge}")
            values.update(zip(states, after, strict=True))
            now = number(leds)
            log.append(f"EDGE {edge} {control:02x} {before:032x} {now:032x}")
            edges.append(
                dict(
                    edge=edge,
                    input_bits=pins,
                    rom_bits=bus[8:],
                    before_bits=prev,
                    expected_bits=f"{now:0128b}"[::-1],
                    q_before=q,
                    q_after=next_q,
                )
            )
            q = next_q
            if control & 3 == 3:
                patched[(control >> 2) & 3] = control >> 4
            if written == stop_writes:
                break
        require(edges and (stop_writes is None or written == stop_writes), "incomplete program")
        return edges, "\n".join([*log, f"DONE {len(edges)}", ""]), reads


def _next(registers, pc, word):
    """Architectural check of a committed instruction with no cycle oracle."""
    rd = (word >> 7) & 31
    rs1 = (word >> 15) & 31
    op = kind(word, pc // 4)
    require(op is not None, "illegal retirement")
    store = writeback = None
    following = pc + 4
    if op in ("addi", "slli"):
        imm = word >> 20
        if imm >= 2048:
            imm -= 4096
        value = (registers[rs1] + imm if op == "addi" else registers[rs1] << imm) & 0xFFFFFFFF
        if rd:
            registers[rd] = value
            writeback = (rd, value)
    elif op == "jal":
        offset = ((word >> 22) & 63) - (64 if word >> 31 else 0)
        following = pc + 4 * offset
    else:
        store = ((word >> 25) << 5 | rd, registers[(word >> 20) & 31])
    return following & 255, writeback, store


def check(log, edges, image, reads):
    accepted = {r["edge"]: r for r in reads}
    fetched, retired, rf, writes = [], [], [], []
    regs = [0] * 4
    next_pc = 0
    pending = []
    need = None
    stores = []
    display = Wells()
    led = 0
    for line in log.splitlines():
        event, index, *vals = line.split()
        i = int(index)
        args = [int(v, 16) for v in vals]
        if event in ("FETCH", "RETIRE"):
            pc, word = args
            addr = (pc >> 2) & 63
            op = image.lines[addr][1]
            if word != image.words[addr]:
                require(
                    kind(word, addr) == "addi"
                    and addr in (0, 16)
                    and not ((word ^ image.words[addr]) & ~0xFF00000),
                    "only the selected ADDI immediate bytes may change",
                )
                imm = (word >> 20) - ((word >> 31) << 12)
                op = f"addi x{(word >> 7) & 31}, x{(word >> 15) & 31}, {imm}"
            row = dict(edge=i, pc=pc, word=f"{word:08x}", asm=op)
            if event == "FETCH":
                require(accepted[i]["instruction"] == row["word"], "wrong fetch")
                fetched.append(row)
                pending.append((pc, word))
            else:
                require(
                    pc == next_pc and (pc, word) in pending, "unexpected retirement or jump target"
                )
                del pending[: pending.index((pc, word)) + 1]
                next_pc, need, store = _next(regs, pc, word)
                if store is not None:
                    require(stores and stores.pop(0) == store, "retiring store differs from MMIO")
                retired.append(row)
        elif event == "RF":
            reg, val = args
            require(
                (not retired and (reg, val) == (0, 0)) or need == (reg, val), "wrong register write"
            )
            rf.append(dict(edge=i, rd=reg, data=val))
            need = None
        elif event == "STORE":
            address, val, sel = args
            require(sel == 15 and not stores, "unexpected partial or unretired store")
            stores.append((address, val))
            led, cleared = display.commit(address, val)
            writes.append(
                dict(
                    edge=i,
                    address=address,
                    data=val,
                    byte_en=sel,
                    led=led,
                    led_hex=f"{led:032X}",
                    rows=rows(led),
                    cleared=cleared,
                )
            )
        elif event == "EDGE":
            require(
                need is None and args[2] == led == int(edges[i]["expected_bits"][::-1], 2),
                "screen or register-file discrepancy",
            )
    if stores:
        require(
            pending
            and any(p == next_pc and _next(regs.copy(), p, w)[2] == stores[0] for p, w in pending),
            "final active store not accounted for by the instruction stream",
        )
    return dict(fetches=fetched, retired=retired, rf=rf, writes=writes)


def generate(out, *, patches=None, steer=0, observer=None, image=None, stores=32, count=None):
    require(
        count is None or type(count) is int and 1 <= count <= 4096, "expected 1..4096 clock edges"
    )
    require(type(stores) is int and 1 <= stores <= 248, "expected 1..248 writes")
    patches = None if patches is None else tuple(patches)
    require(
        patches is None
        or len(patches) == 2
        and all(type(x) is int and 0 <= x < 256 for x in patches),
        "patches must be two bytes",
    )
    image = image or assembler.assemble(assembler.SOURCE.read_text(encoding="utf-8-sig"))
    validate(image.words)
    observer = observer or Observer()
    control = prior.switches(patches, steer, count or 64 + 64 * stores)
    edges, log, reads = observer.run(
        image.words, control[:count], stop_writes=stores if count is None else None
    )
    events = check(log, edges, image, reads)
    original = image.words == source.words()
    snapshot = evidence.compare_recorded(log, patches, steer) if original else None
    graph = observer.graph
    result = dict(
        program=TOP,
        engine="native",
        revision=prepare.REVISION,
        width=32,
        q_order=list(graph.state_bits),
        output_order=list(graph.outputs),
        input_order=vx.INPUTS,
        patches=patches,
        steer=steer,
        rom_reads=reads,
        rising_edges=len(edges),
        metrics=metric(graph),
        log_sha256=hashlib.sha256(log.encode("ascii")).hexdigest(),
        upstream_recording=snapshot,
        hex_sha256=hashlib.sha256(image.hex().encode("ascii")).hexdigest(),
        q_transitions=sum(
            a != b for row in edges for a, b in zip(row["q_before"], row["q_after"], strict=True)
        ),
        observer_state_bits=len(observer.ref.state),
        rom_words=len(image.words),
        rom_bits=32 * len(image.words),
        core_sha256=observer.core_sha256,
        board_sha256=observer.board_sha256,
        scope="Native RTL with a replaceable physical ROM interface. No game samples.",
        frontend_crosscheck="PASS",
        firmware_crosscheck="PASS",
        **events,
    )
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "simulation.log").write_text(log, encoding="ascii", newline="\n")
    with (out / "rom-reads.csv").open("w", encoding="ascii", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=["edge", "pc", "address", "raw", "valid", "instruction"],
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerows(reads)
    write(out / "edges.json", edges)
    write(out / "summary.json", result)
    return result


if __name__ == "__main__":
    from minechip.flash import load_image

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "program",
        type=Path,
        nargs="?",
        default=assembler.SOURCE,
        help="1..64 words as .S, .asm, .hex, .mem or little-endian .bin",
    )
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--edges", type=int)
    cli.add_argument("--patch", nargs=2, type=lambda x: int(x, 0), metavar=("A", "B"))
    cli.add_argument("--steer", type=int, choices=range(4), default=0)
    cli.add_argument(
        "--compare", action="store_true", help="also run the complete 32-register VexRiscv core"
    )
    args = cli.parse_args()
    firmware, _, supplied = load_image(args.program)
    summary = generate(
        args.out, image=firmware, count=args.edges, patches=args.patch, steer=args.steer
    )
    summary.update(supplied_words=supplied, nop_padding=64 - supplied)
    if args.compare:
        original = Observer(full_core=True)
        count = summary["rising_edges"]
        controls = prior.switches(args.patch, args.steer, count)[:count]
        _, raw, reads = original.run(firmware.words, controls)
        evidence.compare(raw, (args.out / "simulation.log").read_text(encoding="ascii"))
        require(reads == summary["rom_reads"], "different raw fetches on the full processor")
        summary["complete_core_comparison"] = dict(
            status="PASS",
            core_sha256=original.core_sha256,
            log_sha256=hashlib.sha256(raw.encode("ascii")).hexdigest(),
            edges=count,
            fetches=len(reads),
        )
    write(args.out / "summary.json", summary)
    print(
        TOP,
        summary["rising_edges"],
        "edges |",
        len(summary["fetches"]),
        "fetches |",
        len(summary["writes"]),
        "MMIO |",
        "full core match" if args.compare else "native",
    )
