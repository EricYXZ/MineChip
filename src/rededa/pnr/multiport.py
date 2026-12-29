"""Single-copy 2R1W register file.

Two independent read gates tap the *same* locked repeater. There are no
replicas, initialization constraints, equality assumptions or hidden Q bits.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

from .. import dualport, memrtl, sram
from ..clocktree import EAST, SOUTH, WEST, straight
from .die import Geometry
from .layout import TORCH


def _source(name, params, depth, width, aw):
    return f"""module {name}{params}(
    input wire clk, we,
    input wire [{aw}-1:0] waddr,
    input wire [{width}-1:0] din,
    input wire [{aw}-1:0] raddr0, raddr1,
    output reg [{width}-1:0] dout0, dout1
);
    reg [{width}-1:0] mem [0:{depth}-1];
    always @(posedge clk)
        if (we && waddr < {depth}) mem[waddr] <= din;

    integer row;
    always @* begin
        dout0 = {{{width}{{1'b0}}}};
        dout1 = {{{width}{{1'b0}}}};
        for (row=0; row<{depth}; row=row+1) begin
            if (raddr0 == row) dout0 = mem[row];
            if (raddr1 == row) dout1 = mem[row];
        end
    end
endmodule
"""


GENERIC = _source(
    "rededa_sram_2r1w",
    " #(parameter integer DEPTH=16, WIDTH=8)",
    "DEPTH",
    "WIDTH",
    "$clog2(DEPTH)",
)


def model(name, depth, width):
    """Independent Verilog reference for a fixed-size 2R1W cell."""
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
        raise ValueError("expected a simple module name")
    return _source(name, "", depth, width, memrtl._address_width(depth, width))


class _Array(dualport._Array):
    """Reuse the complete write circuit and the existing first read plane."""

    @property
    def read_offset(self):
        # Keep every north contact on a separate even X track. The third
        # set of literal rails sits beyond the interleaved W/R0 decoder.
        return -14 - 4 * (self.words - 1).bit_length()

    def pin_in(self, x, h, name, kind="input"):
        if name == "raddr" or name.startswith("raddr["):
            name = "raddr0" + name[5:]
        return super().pin_in(x, h, name, kind)

    def address(self):
        super().address()
        aw = (self.words - 1).bit_length()
        y = self.base + 4
        for i in range(aw):
            x = self.read_offset - 4 * i
            self.pin_in(x, y, sram.port("raddr1", i, aw))
            self.role = "gate"
            self.via(x, y, -8, "gate", "literal")
            self.wall_torch((x + 1, y, -8), EAST)
            self.solid((x + 1, y + 1, -8), "gate")
            self.wall_torch((x + 2, y + 1, -8), EAST)
            self.solid((x + 2, y + 2, -8), "gate")
            self.role = "z"
            for polarity, line in enumerate((x, x + 2)):
                last = next(
                    r for r in reversed(range(self.words)) if (r >> i) & 1 == polarity
                )
                self.wire((line, y + 2, -8), (line, y + 2, 4 * last), "z")

    def row(self, r):
        super().row(r)
        y, z = self.base + 8, 4 * r
        aw = (self.words - 1).bit_length()
        taps = [self.read_offset - 4 * i + 2 * ((r >> i) & 1) for i in range(aw)]
        self.tag, self.role = f"SEL.R1[{r}]", "join"
        for x in taps:
            self.put((x, y - 1, z), TORCH)
        start = min(taps), y, z
        self.solid(start, "join")
        self.role = "x"
        self.wire(start, (self.east - 4, y, z), "x")

    def bit(self, r, b):
        super().bit(r, b)
        x, y, z = 4 * b, self.base, 4 * r
        # The Q conductor is at (x,y,z+2). Two west-facing torches relay
        # the same value to the next free even column. A chain of three
        # inversions reaches the second row-mismatch gate with ~Q.
        self.role = "join"
        for i in (0, 1):
            self.wall_torch((x - i - 1, y + i, z + 2), WEST)
            self.solid((x - i - 1, y + i + 1, z + 2), "join")
        x -= 2
        for h in (y + 2, y + 4, y + 6):
            self.via(x, h, z + 2, "join", "read_tap")
        self.diode((x, y + 8, z + 1), SOUTH, "support_x")
        self.put((x, y + 9, z + 2), TORCH)
        self.vias.append(
            {
                "stage": 10,
                "src": self.tag,
                "dst": sram.port("dout1", b, self.bits),
                "kind": "read_enable",
                "start": (x, y + 8, z + 2),
                "end": (x, y + 10, z + 2),
            }
        )

    def data(self, b):
        x, y = 4 * b, self.base
        source = self.pin_in(x, y - 4, sram.port("din", b, self.bits))
        self.role = "z"
        self.wire(source, (x, y - 4, self.south), "z")
        # At Y=24 the lower tap needs four vertical inversions. The upper
        # tap needs two wall inversions, advancing its endpoint by two in Z.
        for name, lane, h, end in (
            ("dout0", x, y + 4, self.south + 6),
            ("dout1", x - 2, y + 10, self.south + 4),
        ):
            pin = sram.port(name, b, self.bits)
            self.tag, self.role = "OUT." + pin, "pad_out"
            start, stop = (lane, h, 2), (lane, h, end)
            self.solid(start, "gate")
            self.solid(stop, "gate")
            straight(self, start, stop, "z", "support_z")
            self.outputs[pin] = stop


def make(spec):
    """Build a bare master with one physical memory repeater per RTL bit."""
    if spec.kind != "sram_2r1w":
        raise ValueError("expected a sram_2r1w specification")
    depth, width = spec.depth, spec.width
    aw = memrtl._address_width(depth, width)
    bus = dualport._bus
    inputs = [
        "we",
        *bus("waddr", aw),
        *bus("din", width),
        *bus("raddr0", aw),
        *bus("raddr1", aw),
    ]
    outputs = [*bus("dout0", width), *bus("dout1", width)]
    desc = SimpleNamespace(
        clock="clk",
        inputs=inputs,
        outputs=outputs,
        state=dict.fromkeys(memrtl.state_names(depth, width)),
    )
    m = Geometry(clock="clk", base=0)
    m.spec = spec
    raw = _Array(desc, m.pdk, depth, width, base=12)

    def transform(point):
        x, y, z = point
        return x - raw.low[0], y, z + 14

    switches = set(raw.inputs.values())
    for p, block in raw.blocks.items():
        if p not in switches:
            m.tag, m.role = raw.tags[p], raw.classes[p]
            m.put(transform(p), block)
    m.registers = {
        name: {k: transform(p) for k, p in reg.items()}
        for name, reg in raw.registers.items()
    }
    m.sram = dict(raw.sram, mode="2R1W")
    m.cells = [{**item, "pos": transform(item["pos"])} for item in raw.cells]
    m.stages = [dict(s) for s in raw.stages]
    for y, axis in ((18, "Z"), (20, "X"), (22, "Z")):
        m.stages.append({"stage": len(m.stages), "y": y, "axis": axis, "nets": []})
    m.vias = [
        {
            **v,
            "dst": v["dst"].replace("dout", "dout0", 1)
            if v["dst"].split("[")[0] == "dout"
            else v["dst"],
            "start": transform(v["start"]),
            "end": transform(v["end"]),
        }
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
    for name, pos in raw.outputs.items():
        m.tag, m.role = "OUT." + name, "pad_out"
        endpoint = transform(pos)
        m.outputs[name] = m.up(endpoint, 24 - endpoint[1], "gate")
    m.refresh()
    if m.low != (0, 0, 0) or any(p[2] != m.high[2] for p in m.outputs.values()):
        raise ValueError("non-normalized 2R1W master")
    m.plan.c.inputs = dict.fromkeys(inputs)
    m.plan.c.outputs = dict.fromkeys(outputs)
    m.plan.c.state = dict.fromkeys(m.registers)
    return m
