"""Check the board and 12 test programs from physical pins. Optionally replay Icarus."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from .build import AUTO_EDGES, manual
from .firmware import HERE, boot, programming, sources
from .prepare import ORIGINAL, REVISION
from .simulate import compare_icarus, graph, run, write

# Expected architectural writes in program order. Values are independent
# of the cycle trace and are checked modulo 2**32. Branch tests loop on JAL.
CASES = (
    ("arithmetic", (1, 2, 3, 4, 5, 6), (-16, 3, -13, -19, 1, 0)),
    ("shifts", (31, 17, 18, 19, 20, 21, 22), (0x80000000, 4, 0xF8000000, 0x08000000, 64, -1, 1)),
    ("immediates", (1, 2, 3, 4, 5, 6, 7), (-1, 0x80000000, 1, 0, 0x7FFFFFFF, 85, 341)),
    ("logic", (1, 2, 3, 4, 5, 6), (85, 51, 102, 119, 17, 0x1014)),
    ("byte", (1, 2, 3, 4), (-2, -2, 254, 0xFE00)),
    ("halfword", (1, 2, 3, 4), (-128, -128, 0xFF80, 0xFF800000)),
    ("beq-bne-blt", (1, 31), (-1, 32)),
    ("bge-bltu-bgeu", (1, 31), (-1, 32)),
    ("jump", (1, 2, 3, 4), (4, 21, 16, 127)),
    ("illegal", (), ()),
    ("misaligned", (), ()),
    ("ecall", (), ()),
)


def require(value, message):
    if not value:
        raise ValueError(message)


def check_programs(g, icarus=False):
    programs = (HERE / "checks.hex").read_text(encoding="ascii").splitlines()
    pins = []
    spans = []
    for (name, regs, expected), text in zip(CASES, programs, strict=True):
        words = [int(item, 16) for item in text.split()]
        require(len(words) == 8, f"{name}: expected eight program words")
        pins.extend(programming(words))
        spans.append((name, regs, expected, len(pins)))
        pins.extend([4] * 70)
    rows = run(pins, g)
    reports = []
    for name, regs, expected, start in spans:
        part = rows[start : start + 70]
        writes = [(r.rd, r.result) for r in part if r.rd]
        spinning = name in ("beq-bne-blt", "bge-bltu-bgeu")
        if spinning:
            require(
                len(writes) > 2 and all(w == (31, 32) for w in writes[1:]),
                f"{name}: expected repeated JAL writes to x31",
            )
            writes = writes[:2]
        want = [(rd, data & 0xFFFFFFFF) for rd, data in zip(regs, expected, strict=True)]
        require(writes == want, f"{name}: unexpected writeback {writes}")
        trap_at = next((i for i, r in enumerate(part, 1) if r.trap), None)
        if spinning:
            require(trap_at is None, f"{name}: unexpected trap")
        else:
            require(trap_at and all(r.trap for r in part[trap_at - 1 :]), f"{name}: missing trap")
        stores = [(r.address, r.strobe, r.data) for r in part if r.event == "store"]
        wanted = {
            "arithmetic": [(512, 15, 0xFFFFFFED)],
            "jump": [(512, 15, 127)],
            "byte": [(284, 15, 0), (284, 2, 0xFEFEFEFE)],
            "halfword": [(284, 15, 0), (284, 12, 0xFF80FF80)],
        }
        require(stores == wanted.get(name, []), f"{name}: unexpected stores {stores}")
        reports.append(
            dict(
                name=name,
                trap_at=trap_at,
                register_writes=len([r for r in part if r.rd]),
                led=part[-1].led,
            )
        )
    if icarus:
        compare_icarus(g, rows)
    return reports, len(rows)


def led_writes(rows):
    return [(r.cycle, r.data) for r in rows if r.event == "store" and r.address == 512]


def check_boot(rows, nibble=0):
    a, b = 0xA5, 0x5A
    expected = [(edge, value) for edge, value in ((13, a), (22, b)) if edge <= len(rows)]
    for cycle in range(61, len(rows) + 1, 39):
        a, b = b, (a + b + nibble) & 0xFFFFFFFF
        expected.append((cycle, b))
    require(led_writes(rows) == expected, "ROM arithmetic or write timing differs")
    words = boot().words
    count = 0
    last = 0
    for row in rows:
        if row.event == "fetch":
            pc = 4 * (count if count < 3 else 3 + (count - 3) % 9)
            require((row.address, row.data) == (pc, words[pc // 4]), "wrong fetch address/data")
            count += 1
        if row.event == "store" and row.address == 512:
            last = row.data & 0xFFFF
        require(row.led == last and not row.trap, "unexpected lamp value or trap")


def qualify(out=None, *, icarus=False):
    g = graph()
    auto = run([0] * AUTO_EDGES, g)
    switches = run(manual(), g)
    live = run([0x90] * 178, g)
    check_boot(auto)
    check_boot(live, 9)
    require(led_writes(switches) == [(48, 0x321), (60, 0x322)], "RAM program failed")
    require([r.cycle for r in switches if r.event == "wait"] == [37, 38], "stall not observed")
    require(not any(r.trap for r in switches), "RAM execution trapped")
    if icarus:
        for trial in (auto, switches, live):
            compare_icarus(g, trial)
    cases, count = check_programs(g, icarus)
    files = [ORIGINAL, *sources(), HERE / "checks.S", HERE / "checks.hex", HERE / "bench.sv"]
    result = dict(
        status="PASS",
        upstream=REVISION,
        icarus=icarus,
        sha256={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
        state_bits=len(g.state_bits),
        panel_bits=len(g.outputs),
        edges=dict(automatic=len(auto), manual=len(switches), live_inputs=len(live), isa=count),
        rom_writes=led_writes(auto),
        ram_writes=led_writes(switches),
        programs=cases,
    )
    if out is not None:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=False)
        for name, rows in (("automatic", auto), ("manual", switches), ("switch9", live)):
            write(out / f"{name}.csv", rows)
        (out / "summary.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf8")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument(
        "--icarus", action="store_true", help="also compare the pinned upstream core"
    )
    result = qualify(**vars(parser.parse_args()))
    print("PASS", result["edges"], "Icarus", result["icarus"])
