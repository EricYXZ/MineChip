"""Run the pinned VexRiscv board with MineChip's native RTL engines."""

from __future__ import annotations

import argparse
import csv
import hashlib
from itertools import cycle
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.falling import well8 as game
from examples.frontend.qualify import metric, write
from examples.vexriscv.evidence import compare_recorded
from examples.vexriscv.observe import Observer, require
from examples.vexriscv.prepare import (
    BOARD_SHA256,
    REVISION,
    SOURCE_SHA256,
    TOP,
    VARIANT_SHA256,
    sources,
)

__all__ = ["TOP", "generate", "sources"]
DEFAULT, PATCHED = game.DEFAULT, game.PATCHED
STORES = 32


def switches(patches, steer, limit):
    """Only player controls. The simulator determines every bus transaction."""
    require(type(steer) is int and 0 <= steer <= 3, "expected mirror mask 0..3")
    start = [] if patches is None else game.program_switches(*patches)
    run = 2 | (steer << 2) if steer else 0
    return [*start, *([run] * limit)]


def _stores(code):
    """A small architectural model. It has no pipeline timing or cycle numbers."""
    x1 = 0
    panel = game.Wells()
    for word, _ in cycle(code):
        op = word & 127
        if op == 0x13:
            imm = word >> 20
            x1 = ((x1 << imm) & 0xFFFFFFFF) if (word >> 12) & 7 else imm
        elif op == 0x23:
            address = (word >> 25) << 5 | ((word >> 7) & 31)
            value = x1 if (word >> 20) & 31 else 0
            led, cleared = panel.commit(address, value)
            yield address, value, led, cleared
        elif op != 0x6F:
            raise ValueError(f"unexpected program opcode {op}")


def _check(log, edges, code):
    """Decode observed wires, separating speculative fetches and writeback."""
    fetched, retired, rf, writes = [], [], [], []
    expected = _stores(code)
    lamp = x1 = checked_edges = 0
    rf_due = None
    done = False
    for row in log.splitlines():
        kind, index, *values = row.split()
        edge = int(index)
        require(not done and edge == checked_edges, "observation edge number differs")
        if kind == "DONE":
            require(not values, "invalid end marker")
            done = True
            continue
        require(edge < len(edges), "too many simulation edges")
        args = [int(value, 16) for value in values]
        if kind in ("FETCH", "RETIRE"):
            pc, word = args
            require(pc % 4 == 0, "unaligned instruction PC")
            slot = pc // 4
            in_rom = slot < len(code)
            if in_rom:
                require(word == code[slot][0], f"instruction differs at PC {pc}")
            event = dict(
                edge=edge, pc=pc, word=f"{word:08x}", asm=code[slot][1] if in_rom else None
            )
            if kind == "FETCH":
                # The pipelined Wishbone interface may run past JAL. A bus
                # read there is real but must never reach retirement.
                fetched.append(event)
            else:
                require(in_rom and slot == len(retired) % len(code), "wrong retirement order")
                retired.append(event)
                if word & 127 == 0x13:
                    imm = word >> 20
                    x1 = ((x1 << imm) & 0xFFFFFFFF) if (word >> 12) & 7 else imm
                    rf_due = x1
        elif kind == "RF":
            rd, value = args
            # RegFilePlugin also writes zero to x0 during reset.
            if rd == 0:
                require(value == 0 and not retired, "unexpected x0 write")
            else:
                require(rd == 1 and value == rf_due, f"wrong RF write at edge {edge}")
                rf_due = None
            rf.append(dict(edge=edge, rd=rd, data=value))
        elif kind == "STORE":
            address, data, select = args
            before = lamp
            lamp = int(edges[edge]["expected_bits"][::-1], 2)
            cleared = address == 0x110 and before >> 120 == 255
            require(
                select == 15 and (address, data, lamp, cleared) == next(expected),
                f"unexpected MMIO or lamp state at edge {edge}",
            )
            writes.append(
                dict(
                    edge=edge,
                    address=address,
                    data=data,
                    byte_en=select,
                    led=lamp,
                    led_hex=f"{lamp:032X}",
                    rows=game.rows(lamp),
                    cleared=cleared,
                )
            )
        elif kind == "EDGE":
            data, before, after = args
            sample = edges[edge]
            require(
                rf_due is None
                and data == int(sample["input_bits"][::-1], 2)
                and before == int(sample["before_bits"][::-1], 2)
                and after == lamp == int(sample["expected_bits"][::-1], 2),
                f"state or writeback discrepancy at edge {edge}",
            )
            checked_edges += 1
        else:
            raise ValueError(f"unknown trace record {kind}")
    require(done and checked_edges == len(edges) and fetched and retired, "incomplete observations")
    return dict(fetches=fetched, retired=retired, rf=rf, writes=writes)


def generate(out, *, patches=None, steer=0, stores=STORES, observer=None):
    """Generate a self-contained trace without starting any external process."""
    require(type(stores) is int and 1 <= stores <= 248, "expected 1..248 store transactions")
    patch = None if patches is None else tuple(patches)
    require(patch is None or len(patch) == 2, "expected two patch bytes")
    # The watchdog is a loose upper bound, not a schedule for the CPU.
    stimulus = switches(patch, steer, 64 + 32 * stores)
    observer = observer or Observer()
    edges, log = observer.run(stimulus, stop_writes=stores)
    upstream = compare_recorded(log, patch, steer)
    # Check the real observations only after the external switches have run.
    code = game.firmware(*(patch if patch is not None else DEFAULT), steer=steer)
    events = _check(log, edges, code)
    require(len(events["writes"]) == stores, "wrong number of observed MMIO transactions")
    graph = observer.graph
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "simulation.log").write_text(log, encoding="ascii", newline="\n")
    (out / "switches.hex").write_text(
        "".join(f"{b:02x}\n" for b in stimulus[: len(edges)]), encoding="ascii", newline="\n"
    )
    (out / "program.hex").write_text(
        "".join(f"{word:08x}\n" for word, _ in code), encoding="ascii", newline="\n"
    )
    (out / "program.S").write_text(
        ".option norvc\nstart:\n"
        + "".join(
            "    " + ("jal x0,start" if op.startswith("jal ") else op) + "\n" for _, op in code
        ),
        encoding="ascii",
        newline="\n",
    )
    write(out / "edges.json", edges)
    with (out / "edges.csv").open("w", encoding="ascii", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(edges[0]))
        writer.writeheader()
        writer.writerows(edges)
    summary = dict(
        program=TOP,
        revision=REVISION,
        engine="native",
        width=32,
        patches=patch,
        steer=steer,
        input_order=list(graph.inputs),
        output_order=list(graph.outputs),
        q_order=list(graph.state_bits),
        rising_edges=len(edges),
        metrics=metric(graph),
        observer_state_bits=len(observer.ref.state),
        register_file_bits=1024,
        q_transitions=sum(
            a != b for e in edges for a, b in zip(e["q_before"], e["q_after"], strict=True)
        ),
        frontend_crosscheck="PASS",
        firmware_crosscheck="PASS",
        upstream_recording=upstream,
        source_sha256=SOURCE_SHA256,
        variant_sha256=VARIANT_SHA256,
        rtl_sha256=BOARD_SHA256,
        log_sha256=hashlib.sha256(log.encode("ascii")).hexdigest(),
        edges_sha256=hashlib.sha256((out / "edges.csv").read_bytes()).hexdigest(),
        scope="Native RTL observations and ISA checks. No physical execution claim.",
        **events,
    )
    write(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--patch", type=lambda x: int(x, 0), nargs=2, metavar=("A", "B"))
    parser.add_argument("--steer", type=int, choices=range(4), default=0)
    parser.add_argument("--stores", type=int, default=STORES)
    args = parser.parse_args()
    result = generate(args.out, patches=args.patch, steer=args.steer, stores=args.stores)
    print(TOP, "| native RTL |", result["rising_edges"], "edges |", len(result["q_order"]), "Q")
    print(
        len(result["fetches"]),
        "fetches |",
        len(result["retired"]),
        "retired |",
        len(result["rf"]),
        "RF writes |",
        len(result["writes"]),
        "MMIO writes |",
        "recorded Icarus match"
        if result["upstream_recording"]
        else "no matching upstream recording",
    )
    for w in result["writes"]:
        print(f"{w['edge'] + 1:3d}  0x{w['address']:03x}  {w['led_hex']}")
