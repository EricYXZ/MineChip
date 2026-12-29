"""Derive the single-read-port, non-compressed PicoRV32 from the pinned ISC source."""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
ORIGINAL = HERE / "upstream" / "picorv32.v"
CORE = HERE / "picorv32_redstone.v"
REVISION = "ef203c2b0a3fb793280f5114941416c425c5b461"
SHA256 = "0836050971b3c6cdd28ac3b1e5719a67fb645161912bef1e472e63995ceb0622"


def derive() -> bytes:
    """Keep the original decoder, datapath, register array, memory and CPU FSM.

    The numbered ranges refer only to the checked upstream bytes. Fully disabled
    features, debug code and verification-only branches need no HDL elaboration.
    """
    raw = ORIGINAL.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("unexpected PicoRV32 upstream source")
    lines = raw.decode("ascii").splitlines()
    # Source ranges are 1-based and inclusive. Differences from upstream
    # parameter defaults are fixed here and repeated in the independent bench.
    omit = [
        (20, 89),
        (108, 159),
        (179, 193),
        (202, 202),
        (205, 348),
        (433, 433),
        (436, 543),
        (546, 564),
        (690, 857),
        (893, 1034),
        (1038, 1038),
        (1184, 1197),
        (1198, 1200),
        (1212, 1212),
        (1218, 1218),
        (1229, 1238),
        (1244, 1245),
        (1247, 1247),
        (1280, 1283),
        (1286, 1289),
        (1336, 1336),
        (1339, 1343),
        (1345, 1345),
        (1349, 1358),
        (1360, 1360),
        (1361, 1364),
        (1366, 1366),
        (1368, 1401),
        (1406, 1408),
        (1416, 1431),
        (1440, 1440),
        (1452, 1456),
        (1469, 1469),
        (1474, 1474),
        (1476, 1476),
        (1495, 1525),
        (1538, 1556),
        (1561, 1562),
        # PCPI, counter, IRQ and second register read port disabled.
        (1586, 1622),
        (1624, 1624),
        (1626, 1640),
        (1650, 1695),
        (1729, 1753),
        (1768, 1786),
        (1819, 1819),
        (1855, 1856),
        (1865, 1868),
        (1870, 1870),
        (1893, 1896),
        (1898, 1898),
        (1915, 1921),
        (1925, 1927),
        (1932, 1934),
        (1940, 1942),
        (1963, 1963),
        (1974, 1974),
    ]
    skip = {n for first, last in omit for n in range(first, last + 1)}
    insert = {
        20: f"""// Reproduced by prepare.py from YosysHQ/picorv32 at {REVISION}.
// Two-state redstone target. Disabled options are local constants, not parameters.
module picorv32_redstone (""",
        161: "\n".join(
            (line.rstrip(",").replace("parameter", "localparam") + ";").replace(
                "= 1;", "= 0;" if n in (63, 64, 66) else "= 1;"
            )
            for n, line in enumerate(lines[62:88], 63)
        ),
        # The invalid 2'b11 word size is a synthesis don't-care in the original.
        402: """        mem_la_wdata = 0;
        mem_la_wstrb = 0;
        mem_rdata_word = 0;""",
        # Decode one wordline per register. x0 has no physical state.
        1361: "        case (decoded_rs)\n"
        + "".join(f"            5'd{i}: cpuregs_rs1 = cpuregs[{i}];\n" for i in range(1, 32))
        + "            default: cpuregs_rs1 = 0;\n        endcase",
        # The blocking temporaries in the upstream posedge block have no
        # inter-cycle state. Lift their reaching definitions to continuous wires.
        1400: """    wire [31:0] current_pc = latched_branch && latched_store ?
            (latched_stalu ? alu_out_q : reg_out) & 32'hfffffffe : reg_next_pc;
    wire set_mem_do_rinst = resetn && cpu_state == cpu_state_exec &&
            is_beq_bne_blt_bge_bltu_bgeu && alu_out_0;
    wire set_mem_do_wdata = resetn && cpu_state == cpu_state_stmem &&
            (!mem_do_prefetch || mem_done) && !mem_do_wdata;
    wire set_mem_do_rdata = resetn && cpu_state == cpu_state_ldmem &&
            (!mem_do_prefetch || mem_done) && !mem_do_rdata;
""",
    }
    result = []
    for n, line in enumerate(lines[:1975], 1):
        if n in insert:
            result.append(insert[n])
        if n in skip or line.lstrip().startswith(("\x60assert", "\x60debug", "(*", "dbg_")):
            continue
        if n == 107:
            line = line.rstrip(",")
        result.append(line.rstrip())
    text = "\n".join(result) + "\nendmodule\n"
    text = re.sub(r"('[bh])\s+(?=\w)", r"\1", text)
    text = re.sub(r"'bx\b", "'b0", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.expandtabs(4).encode("ascii")


def check() -> Path:
    if CORE.read_bytes() != derive():
        raise ValueError("PicoRV32 redstone RTL differs from the pinned derivation")
    return CORE


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="regenerate the derived module")
    if parser.parse_args().write:
        CORE.write_bytes(derive())
    print(check().name, hashlib.sha256(CORE.read_bytes()).hexdigest())
