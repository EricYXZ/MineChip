"""Synchronous-write, asynchronous-read 1RW SRAM and pin workloads.

The first data switch is WE, followed by address and DIN bits, least
significant first within each bus. CLK is always last. This module describes
RTL and external stimulus only. No generated command writes Q or D nodes.
"""

from __future__ import annotations

import csv
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path


def _address_width(depth: int, width: int) -> int:
    if type(depth) is not int or depth < 2:
        raise ValueError("depth must be an integer >= 2")
    if type(width) is not int or width < 1:
        raise ValueError("width must be a positive integer")
    return (depth-1).bit_length()


def _word(x: int, n: int) -> str:
    return format(x, f"0{n}b")[::-1]


def source(depth: int, width: int, top: str = "sram") -> str:
    """Emit a fixed-size RAM. Unwritten words have unconstrained RTL state."""
    aw = _address_width(depth, width)
    if not isinstance(top, str) or not re.fullmatch("[A-Za-z_][A-Za-z_0-9]*", top):
        raise ValueError("top must be a simple module identifier")
    if depth & (depth-1):
        from ..pnr.macrogen import sram_model
        return sram_model(top, depth, width)
    return f"""// 1RW SRAM, {depth} words x {width} bits. No reset or HDL initialization.
// DOUT follows the selected word. On a write edge it changes to DIN.
module {top}(
    input wire clk, we,
    input wire [{aw - 1}:0] addr,
    input wire [{width - 1}:0] din,
    output wire [{width - 1}:0] dout
);
    reg [{width - 1}:0] mem [0:{depth - 1}];
    always @(posedge clk)
        if (we) mem[addr] <= din;
    assign dout = mem[addr];
endmodule
"""


def state_names(depth: int, width: int) -> list[str]:
    """Match Slang and Yosys flat DFF labels, numeric row then bit order."""
    _address_width(depth, width)
    return [
        f"mem[{row}][{bit}]" if width > 1 else f"mem[{row}]"
        for row in range(depth)
        for bit in range(width)
    ]


def retained_words(depth: int, width: int, *, retain: bool = True) -> list[int]:
    """Address-dependent contents after the last workload edge."""
    _address_width(depth, width)
    mask = (1 << width) - 1
    # Gray permutation then odd affine multiplication is one-to-one when
    # address width <= data width. Walking patterns exercise all data bits too.
    return [
        ((0xA5 + (i ^ (i >> 1)) * 0x35) & mask) if retain else 0 for i in range(depth)
    ]


def retained_bits(depth: int, width: int, *, retain: bool = True) -> str:
    return "".join(_word(v, width) for v in retained_words(depth, width, retain=retain))


def _drive(we: int, addr: int, din: int, clk: int, aw: int, width: int) -> str:
    return f"{we}{_word(addr, aw)}{_word(din, width)}{clk}"


def readback(depth: int, width: int, *, retain: bool = True) -> list[tuple[str, str]]:
    """Read the retained bank without a rising edge or a data write."""
    aw = _address_width(depth, width)
    return [
        (_drive(0, i, 0, 0, aw, width), _word(v, width))
        for i, v in enumerate(retained_words(depth, width, retain=retain))
    ]


def _sequence(depth: int, width: int, retain: bool, profile: str):
    aw = _address_width(depth, width)
    if profile not in ("full", "smoke"):
        raise ValueError("profile must be 'full' or 'smoke'")
    mask = (1 << width) - 1
    even = sum(1 << i for i in range(0, width, 2))

    def read(phase, address, din=0):
        return phase, _drive(0, address, din, 0, aw, width)

    def write(phase, address, din, high_change=False):
        # A low-clock setup sample is mandatory before each rising edge.
        yield phase + "_setup", _drive(1, address, din, 0, aw, width)
        yield phase + "_edge", _drive(1, address, din, 1, aw, width)
        if high_change:
            # Keep WE asserted and change both DIN and address while CLK is
            # already high. A transparent cell would corrupt a neighboring row.
            yield phase + "_high_hold", _drive(1, address ^ 1, din ^ mask, 1, aw, width)
            yield phase + "_fall", _drive(1, address ^ 1, din ^ mask, 0, aw, width)
        else:
            yield phase + "_fall", _drive(1, address, din, 0, aw, width)

    if profile == "full":
        if depth < (1<<aw):
            for unused in sorted({depth,(1<<aw)-1}):
                yield from write("invalid_address",unused,mask)
                yield read("invalid_read",unused)
        for a in range(depth):
            yield read("power_on", a)
        for a in range(depth):
            yield from write("fill_ones", a, mask)
            yield read("neighbor", a ^ 1)
        for a in reversed(range(depth)):
            yield read("verify_ones", a)
            yield from write("overwrite_zero", a, 0)
            yield read("verify_zero", a, mask)
        for a in range(depth):
            data = even if a % 2 == 0 else mask ^ even
            yield from write("checkerboard", a, data, high_change=True)
            yield read("neighbor_after_high", a ^ 1)
        for a in reversed(range(depth)):
            din = mask ^ even if a % 2 == 0 else even
            # Even with a real clock, low WE must suppress writes.
            for level in (0, 1, 0):
                yield "write_disabled", _drive(0, a, din, level, aw, width)
        for bit in range(width):
            a = (bit * 3) % depth
            yield from write("walking_one", a, 1 << bit)
            yield read("verify_walking_one", a)
            yield from write("walking_zero", a, mask ^ (1 << bit))
            yield read("verify_walking_zero", a)
    else:
        yield read("power_on", 0)
        yield from write("same_address", depth - 1, mask)
        yield from write("same_address", depth - 1, 0, high_change=True)
        yield read("neighbor_after_high", (depth - 1) ^ 1)
    for a, data in enumerate(retained_words(depth, width, retain=retain)):
        yield from write("retain" if retain else "clear", a, data)
    for drive, _ in reversed(readback(depth, width, retain=retain)):
        yield "final_sweep", drive


def patterns(
    depth: int, width: int, *, retain: bool = True, profile: str = "full"
) -> list[str]:
    """Provide ordered switch vectors for patterns.Oracle.drive()."""
    return [v for _, v in _sequence(depth, width, retain, profile)]


@dataclass(frozen=True)
class Observation:
    vector: int
    phase: str
    drive: str
    expected: str
    expected_q: str
    address: int
    write_enable: int
    data_in: int
    clock: int
    rising: int


def observations(depth: int, width: int, *, retain: bool = True, profile: str = "full"):
    """Independent addressable word model for the measured external contract.

    A test fixture starts in a physically inspected zero state. That is
    separate from all-state formal verification of the RTL.
    """
    aw = _address_width(depth, width)
    bank = [0] * depth
    previous = 0
    for i, (phase, drive) in enumerate(_sequence(depth, width, retain, profile)):
        we, clk = int(drive[0]), int(drive[-1])
        address = int(drive[1 : 1 + aw][::-1], 2)
        data = int(drive[1 + aw : -1][::-1], 2)
        rising = int(not previous and clk)
        if rising and we and address < depth:
            bank[address] = data
        yield Observation(
            i,
            phase,
            drive,
            _word(bank[address] if address < depth else 0, width),
            "".join(_word(v, width) for v in bank),
            address,
            we,
            data,
            clk,
            rising,
        )
        previous = clk
    if bank != retained_words(depth, width, retain=retain):
        raise ValueError("workload did not produce the requested final contents")


def write_workload(
    out, depth: int, width: int, *, retain: bool = True, profile: str = "full"
) -> dict:
    """Write independent workload, reload-only sweep and pin metadata."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    aw = _address_width(depth, width)
    count = edges = writes = 0
    with (out / "workload.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(Observation.__annotations__))
        writer.writeheader()
        for row in observations(depth, width, retain=retain, profile=profile):
            writer.writerow(asdict(row))
            count += 1
            edges += row.rising
            writes += row.rising * row.write_enable
    final = retained_bits(depth, width, retain=retain)
    with (out / "readback.csv").open("w", encoding="utf8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(("drive", "expected", "expected_q", "address"))
        for a, (bits, expected) in enumerate(readback(depth, width, retain=retain)):
            writer.writerow((bits, expected, final, a))

    def names(name, n):
        return [f"{name}[{i}]" for i in range(n)] if n > 1 else [name]

    result = {
        "depth": depth,
        "width": width,
        "address_bits": aw,
        "state_bits": depth * width,
        "input_order": ["we", *names("addr", aw), *names("din", width), "clk"],
        "output_order": names("dout", width),
        "state_order": state_names(depth, width),
        "profile": profile,
        "retain": retain,
        "initial_q": "0" * (depth * width),
        "final_q": final,
        "retained_words": retained_words(depth, width, retain=retain),
        "vectors": count,
        "edges": edges,
        "writes": writes,
        "reload_reads": depth,
    }
    (out / "memory.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf8"
    )
    return result
