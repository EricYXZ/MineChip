"""Execute the assembled RV32I ROM; observe actual fetch, retirement, RF and IO."""

from __future__ import annotations

import argparse
import csv
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]

from examples.frontend.qualify import metric, write
from examples.vexriscv import evidence, generate as vex, prepare
from examples.vexrom.assembler import SOURCE, assemble, emit
from examples.vexrom.observe import Observer, effective_word, require
from examples.vexrom.source import BOARD, ROM, TOP


def _program(image, patches, steer):
    """Executed region only. Check the speculative fetches separately against all 64 words."""
    fields = [None] * 4 if patches is None else [v for b in patches for v in (b & 15, b >> 4)]
    control = (steer << 2) | 2 if steer else 0
    code = []
    for addr, (raw, (_, op)) in enumerate(zip(image.words, image.lines, strict=True)):
        word = effective_word(raw, addr, fields, control)
        if word != raw:
            require(raw & 0xFFFFF == 0x93, "patch address is not an ADDI x1,x0")
            op = f"addi x1, x0, 0x{(word >> 20) & 255:02X}"
        code.append((word, op))
        if word & 127 == 0x6F:
            break
    require(len(code) == 35 and code[-1][0] & 127 == 0x6F, "unexpected executable ROM extent")
    return code


def _csv(path, rows):
    with path.open("w", encoding="ascii", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def generate(out, *, patches=None, steer=0, stores=32, observer=None):
    require(type(stores) is int and 1 <= stores <= 248, "expected 1..248 writes")
    patch = None if patches is None else tuple(patches)
    require(
        patch is None or (len(patch) == 2 and all(type(n) is int and 0 <= n < 256 for n in patch)),
        "patches must be two bytes",
    )
    stimulus = vex.switches(patch, steer, 64 + 32 * stores)
    observer = observer or Observer()
    edges, log = observer.run(stimulus, stop_writes=stores)
    # No instruction oracle has participated in the RTL execution.
    image = assemble(SOURCE.read_text(encoding="utf-8-sig"))
    require(observer.image == image.words, "assembled source changed during execution")
    code = _program(image, patch, steer)
    events = vex._check(log, edges, code)
    require(len(events["writes"]) == stores, "incomplete MMIO")
    reads = observer.reads(edges, events)
    baseline = evidence.compare_recorded(log, patch, steer)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    emit(image, out)
    (out / "simulation.log").write_text(log, encoding="ascii", newline="\n")
    (out / "switches.hex").write_text(
        "".join(f"{v:02x}\n" for v in stimulus[: len(edges)]), encoding="ascii", newline="\n"
    )
    _csv(out / "rom-reads.csv", reads)
    _csv(out / "edges.csv", edges)
    write(out / "edges.json", edges)
    graph = observer.graph
    summary = dict(
        program=TOP,
        revision=prepare.REVISION,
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
        rom_words=len(image.words),
        rom_bits=32 * len(image.words),
        rom_reads=reads,
        q_transitions=sum(
            a != b for e in edges for a, b in zip(e["q_before"], e["q_after"], strict=True)
        ),
        frontend_crosscheck="PASS",
        firmware_crosscheck="PASS",
        upstream_recording=baseline,
        source_sha256=prepare.SOURCE_SHA256,
        variant_sha256=prepare.VARIANT_SHA256,
        rtl_sha256=_sha(BOARD),
        rom_sha256=_sha(ROM),
        assembly_sha256=_sha(SOURCE),
        binary_sha256=_sha(out / "program.bin"),
        hex_sha256=_sha(out / "program.hex"),
        log_sha256=_sha(out / "simulation.log"),
        edges_sha256=_sha(out / "edges.csv"),
        scope="Full native ROM RTL; comparison with prior four-state board traces where available. "
        "No physical execution claim.",
        **events,
    )
    write(out / "summary.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--patch", nargs=2, type=lambda x: int(x, 0), metavar=("A", "B"))
    parser.add_argument("--steer", type=int, choices=range(4), default=0)
    parser.add_argument("--stores", type=int, default=32)
    args = parser.parse_args()
    info = generate(args.out, patches=args.patch, steer=args.steer, stores=args.stores)
    print(
        TOP,
        info["rising_edges"],
        "edges |",
        len(info["rom_reads"]),
        "ROM fetches |",
        len(info["retired"]),
        "retired |",
        len(info["writes"]),
        "MMIO stores |",
        "prior four-state match" if info["upstream_recording"] else "native only",
    )
