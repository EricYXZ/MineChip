"""Static 1R1W word array with two independent asynchronous address decoders.

A second decoder occupies the space above the write-address lines. Its
north contacts use the interleaved X positions, so the row pitch, bit
pitch and outer box stay identical to the corresponding 1RW master.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from .. import memrtl, sram
from ..clocktree import EAST, SOUTH
from .die import Geometry
from .layout import LAMP, TORCH


def _source(name, params, depth, width, aw):
    return f"""module {name}{params}(
    input wire clk, we,
    input wire [{aw}-1:0] waddr,
    input wire [{width}-1:0] din,
    input wire [{aw}-1:0] raddr,
    output reg [{width}-1:0] dout
);
    reg [{width}-1:0] mem [0:{depth}-1];
    always @(posedge clk)
        if (we && waddr < {depth}) mem[waddr] <= din;

    integer row;
    always @* begin
        dout = {{{width}{{1'b0}}}};
        for (row=0; row<{depth}; row=row+1)
            if (raddr == row) dout = mem[row];
    end
endmodule
"""


GENERIC = _source(
    "rededa_sram_1r1w",
    " #(parameter integer DEPTH=16, WIDTH=8)",
    "DEPTH",
    "WIDTH",
    "$clog2(DEPTH)",
)


def model(name, depth, width):
    """Return a fixed-size, plain Verilog reference with a defined invalid read."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
        raise ValueError("expected a simple module name")
    aw = memrtl._address_width(depth, width)
    return _source(name, "", depth, width, aw)


def _bus(name, width):
    return [sram.port(name, i, width) for i in range(width)]


class _Array(sram.Array):
    """Share the original cell, bit lines and single rising-edge one-shot."""

    def address(self):
        aw = (self.words - 1).bit_length()
        # Each pair of Z tracks carries the low and high literal of a bit.
        # Offset the read rails by two blocks in X and seven in Y. Their
        # input sockets then occupy the gaps between adjacent write sockets.
        for bus, offset, level in (
            ("waddr", -14, self.base - 9),
            ("raddr", -12, self.base - 2),
        ):
            for i in range(aw):
                x = offset - 4 * i
                self.pin_in(x, level, sram.port(bus, i, aw))
                self.role = "gate"
                self.via(x, level, -8, "gate", "literal")
                self.wall_torch((x + 1, level, -8), EAST)
                self.solid((x + 1, level + 1, -8), "gate")
                self.wall_torch((x + 2, level + 1, -8), EAST)
                self.solid((x + 2, level + 2, -8), "gate")
                self.role = "z"
                # End each rail at its final real decoder tap. A rail that
                # runs past that row leaves a floating tail on a captured
                # write-address path, which fails the return-path check.
                for polarity, line in enumerate((x, x + 2)):
                    last = next(
                        r
                        for r in reversed(range(self.words))
                        if (r >> i) & 1 == polarity
                    )
                    self.wire((line, level + 2, -8), (line, level + 2, 4 * last), "z")

    def row(self, r):
        y, z = self.base, 4 * r
        aw = (self.words - 1).bit_length()
        # An OR of inverted literals indicates a mismatch. Only the lower
        # decoder receives WE and the pulse. The read plane continuously
        # exposes the selected Q through the existing per-bit sense gate.
        for bus, offset, level, end in (
            ("W", -14, y - 5, -6),
            ("R", -12, y + 2, self.east - 2),
        ):
            self.tag = f"SEL.{bus}[{r}]"
            self.role = "join"
            taps = {offset - 4 * i + 2 * ((r >> i) & 1) for i in range(aw)}
            if bus == "W":
                taps.update((-8, -6))
            for x in sorted(taps):
                self.put((x, level - 1, z), TORCH)
            start = min(taps), level, z
            self.solid(start, "join")
            self.role = "x"
            self.wire(start, (end, level, z), "x")

        self.tag = f"WRITE[{r}]"
        self.role = "clock"
        for i, direction in enumerate((SOUTH, EAST, EAST)):
            self.wall_torch((-6 + i, y - 5 + i, z + 1), direction)
            self.solid((-6 + i, y - 4 + i, z + 1), "clock")
        self.wire((-4, y - 2, z + 1), (self.east, y - 2, z + 1), "clock")


def make(spec):
    """Build a normalized, fixture-free 1R1W master for the assembly backend."""
    if spec.kind != "sram_1r1w":
        raise ValueError("expected a sram_1r1w specification")
    depth, width = spec.depth, spec.width
    aw = memrtl._address_width(depth, width)
    inputs = ["we", *_bus("waddr", aw), *_bus("din", width), *_bus("raddr", aw)]
    outputs = _bus("dout", width)
    desc = SimpleNamespace(
        clock="clk",
        inputs=inputs,
        outputs=outputs,
        state=dict.fromkeys(memrtl.state_names(depth, width)),
    )
    m = Geometry(clock="clk", base=0)
    m.spec = spec
    raw = _Array(desc, m.pdk, depth, width, base=13)

    def transform(point):
        x, y, z = point
        return x - raw.low[0], y, z + 14

    # The array builder terminates its nets with a detachable test fixture.
    # Strip switches, replace lamps by conductors and lift all contacts to
    # the same north and south planes used by other hard memories.
    switches = set(raw.inputs.values())
    for p, block in raw.blocks.items():
        if p in switches:
            continue
        m.tag, m.role = raw.tags[p], raw.classes[p]
        m.put(transform(p), m.palette["gate"] if block == LAMP else block)
    m.registers = {
        name: {k: transform(p) for k, p in reg.items()}
        for name, reg in raw.registers.items()
    }
    m.sram = dict(raw.sram, mode="1R1W")
    m.cells = [{**item, "pos": transform(item["pos"])} for item in raw.cells]
    m.stages = [dict(s) for s in raw.stages]
    m.vias = [
        {**v, "start": transform(v["start"]), "end": transform(v["end"])}
        for v in raw.vias
    ]
    for name, (x, y, z) in raw.inputs.items():
        socket = transform((x, y, z + 1))
        pin = socket[0], 0, 0
        m.tag = "IN." + name
        m.role = "clock" if name == m.clock else "pad_in"
        material = "clock" if name == m.clock else "input"
        m.solid(pin, material)
        m.route(m.up(pin, y, material), socket, material)
        m.inputs[name] = pin
    for name, lamp in raw.outputs.items():
        m.tag, m.role = "OUT." + name, "pad_out"
        endpoint = transform(lamp)
        m.outputs[name] = m.up(endpoint, 20 - endpoint[1], "gate")
    m.refresh()
    if m.low != (0, 0, 0) or any(p[2] != m.high[2] for p in m.outputs.values()):
        raise ValueError("non-normalized dual-port master")
    m.plan.c.inputs = dict.fromkeys(inputs)
    m.plan.c.outputs = dict.fromkeys(outputs)
    m.plan.c.state = dict.fromkeys(m.registers)
    return m
