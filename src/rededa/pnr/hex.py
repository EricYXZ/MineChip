"""Dust-free 0..15 datapath. Every stage transports a level, never a bit bus."""

from __future__ import annotations

from ..frontend.hex import ports, outputs, require

E, S, W, N = (1, 0), (0, 1), (-1, 0), (0, -1)
REAR = {E: "west", W: "east", S: "north", N: "south"}


class Track:
    def __init__(self):
        self.cells = {}
        self.kind = "input"
        self.inputs = {}
        self.latch = None
        self.taps = []
        self.x, self.z = 0, 0

    def put(self, x, z, block, dy=0):
        p = (x, 72 + dy, z)
        require(p not in self.cells, f"overlapping {self.kind} and {self.cells.get(p)} at {p}")
        self.cells[p] = (block, self.kind)
        return p

    def block(self, x, z, dy=0):
        return self.put(x, z, "cyan_concrete", dy)

    def cmp(self, x, z, d=E, *, subtract=False, delay=None):
        if (x, 71, z) not in self.cells:
            self.put(x, z, "light_blue_stained_glass", -1)
        raw = (
            f"repeater[delay={delay}"
            if delay
            else "comparator[mode=" + ("subtract" if subtract else "compare")
        )
        return self.put(x, z, raw + ",facing=" + REAR[d] + "]")

    def connect(self, x, z, d, n):
        """Restore strength through a string of directional comparators."""
        require(n >= 2, "an analog span needs a driver")
        for i in range(1, n):
            u, v = x + d[0] * i, z + d[1] * i
            if i % 2 or i == n - 1:
                self.cmp(u, v, d)
            else:
                self.block(u, v)

    def barrel(self, x, z, name):
        self.inputs[name] = self.put(x, z, "barrel[facing=up,open=false]")

    def operand(self, x, z, d, arg):
        """Comparator at (x,z) drives the operand into the port ahead of it."""
        dx, dz = d
        bx, bz = x - dx, z - dz
        if isinstance(arg, str):
            self.barrel(bx, bz, arg)
            self.cmp(x, z, d)
        elif arg <= 6 or arg == 8 or arg == 15:
            self.put(bx, bz, "redstone_block" if arg == 15 else f"composter[level={arg}]")
            self.cmp(x, z, d)
        else:
            # Level 7 is not a stable composter fill. Use 15-8 for it.
            self.put(bx, bz, "redstone_block")
            self.cmp(x, z, d, subtract=True)
            side = (dz, -dx)
            self.cmp(x - side[0], z - side[1], side)
            self.put(x - 2 * side[0], z - 2 * side[1], f"composter[level={15 - arg}]")

    def pad(self, delta=4):
        self.connect(self.x, self.z, E, delta)
        self.x += delta
        self.block(self.x, self.z)

    def step(self, stage):
        op = stage["op"]
        self.kind = op
        self.pad()
        x, z = self.x, self.z
        b = stage.get("arg")
        if op in ("sub", "compare"):
            self.cmp(x + 1, z, subtract=op == "sub")
            self.operand(x + 1, z - 1, S, b)
            self.x += 2
        elif op == "max":
            self.cmp(x + 1, z)
            self.operand(x + 2, z - 1, S, b)
            self.x += 2
        elif op in ("add", "ge", "invert"):
            self.cmp(x + 1, z)
            if op == "ge":
                self.operand(x + 2, z - 1, S, b)
            else:
                self.put(x + 2, z - 1, "redstone_block")
            self.cmp(x + 2, z, S, subtract=True)
            self.block(x + 2, z + 1)
            if op == "ge":
                self.put(x + 3, z + 1, "redstone_wall_torch[facing=east]")
                self.cmp(x + 4, z + 1)
                self.x, self.z = x + 5, z + 1
            elif op == "invert":
                self.cmp(x + 2, z + 2, S)
                self.block(x + 2, z + 3)
                self.cmp(x + 3, z + 3)
                self.x, self.z = x + 4, z + 3
            else:
                self.cmp(x + 2, z + 2, S, subtract=True)
                self.operand(x + 3, z + 2, W, b)
                if type(b) is int and (b == 7 or b >= 9):
                    # A reference block beside the next output comparator
                    # would force its side port high. Turn two blocks later.
                    self.block(x + 2, z + 3)
                    self.cmp(x + 2, z + 4, S)
                    z += 2
                self.cmp(x + 2, z + 3, E, subtract=True)
                self.put(x + 1, z + 3, "redstone_block")
                self.x, self.z = x + 3, z + 3
        elif op == "latch":
            self.store(x + 2, z, stage["enable"])
        elif op in ("decode", "mux16"):
            self.selector(x, z, stage.get("data"))
            return
        self.block(self.x, self.z)
        self.taps.append((self.x, 72, self.z))

    def store(self, x, z, enable):
        # Two conductors merge through max(D-WRITE_N, stored-WRITE).
        # WRITE_N arrives last, avoiding a low bubble in the closed loop.
        write = self.cmp(x - 1, z, E, subtract=True)
        feedback = self.cmp(x + 1, z, W, subtract=True)
        q = self.block(x, z)
        self.connect(x, z, N, 4)
        self.block(x, z - 4)
        self.cmp(x + 1, z - 4, E)
        self.block(x + 2, z - 4)
        self.connect(x + 2, z - 4, S, 4)
        self.block(x + 2, z)
        # Lower control rail, two independently restored polarities.
        self.block(x - 1, z - 2, -2)
        self.inputs[enable] = self.put(x - 2, z - 2, "lever[face=wall,facing=west]", -2)
        self.put(x - 1, z - 2, "redstone_torch", -1)
        self.block(x - 1, z - 2)
        self.put(x, z - 2, "redstone_wall_torch[facing=east]", -2)
        # The support of the center comparator is a separate conductor.
        self.block(x, z - 2, -1)
        self.put(x + 1, z - 2, "redstone_wall_torch[facing=east]", -1)
        self.block(x + 1, z - 2)
        self.cmp(x - 1, z - 1, S, delay=4)
        self.cmp(x + 1, z - 1, S, delay=1)
        self.latch = dict(
            held=(x + 2, 72, z - 1), output=q, write=write, feedback=feedback, enable=enable
        )
        self.cmp(x, z + 1, S)
        self.x, self.z = x, z + 2

    def selector(self, x, z, data):
        # At each tap i>0 the horizontal bus carries max(0,s-(i-1)).
        # Restore nonzero to 15 and subtract the next tap's nonzero flag.
        # Exactly one output is 15. The data option selects one of 16 live
        # barrel inputs as 15 - (15 - data_i), without an output converter.
        result = []
        for i in range(16):
            u = x + 6 * i
            if i == 0:
                self.put(u, z + 4, "redstone_block")
                self.connect(u, z, E, 6)
            else:
                self.block(u, z)
                self.cmp(u, z + 1, S)
                self.block(u, z + 2)
                self.cmp(u, z + 3, S, delay=1)
                self.block(u, z + 4)
                self.connect(u, z + 4, W, 4)
                self.block(u - 4, z + 4)
                self.cmp(u - 4, z + 5, S, delay=1)
                self.block(u - 4, z + 6)
                self.cmp(u - 5, z + 6, W)
                if i < 15:
                    self.cmp(u + 1, z, E, subtract=True)
                    self.operand(u + 1, z - 1, S, 1)
                    self.block(u + 2, z)
                    self.connect(u + 2, z, E, 4)
            self.cmp(u, z + 5, S)
            result.append(self.cmp(u, z + 6, S, subtract=i < 15))
            if data:
                self.block(u, z + 7)
                self.cmp(u, z + 8, S)
                self.cmp(u, z + 9, S, subtract=True)
                self.cmp(u + 1, z + 9, W, subtract=True)
                self.put(u + 2, z + 9, "redstone_block")
                self.operand(u + 1, z + 8, S, data[i])
                self.block(u, z + 10)
                if i < 15:
                    self.connect(u, z + 10, E, 6)
        if data:
            self.x, self.z = u, z + 10
            self.taps.append((u, 72, z + 10))
        else:
            self.decoded = result


def build(spec):
    pins = ports(spec)
    t = Track()
    t.barrel(-2, 0, spec["input"])
    t.cmp(-1, 0)
    t.block(0, 0)
    for stage in spec["stages"]:
        t.step(stage)
    if hasattr(t, "decoded"):
        ends = t.decoded
    else:
        t.kind = "output"
        ends = [t.cmp(t.x + 1, t.z)]
    require(list(pins) == list(t.inputs), "external input order differs")
    low = tuple(map(min, zip(*t.cells)))
    high = tuple(map(max, zip(*t.cells)))
    return dict(
        format="minechip/hex-layout-1",
        top=spec["top"],
        brand="MineChip",
        spawn=(-4, 59, 0),
        pitch=-60,
        yaw=-90,
        low=low,
        high=high,
        size=[b - a + 1 for a, b in zip(low, high)],
        inputs=t.inputs,
        outputs=dict(zip(outputs(spec), ends, strict=True)),
        latch=t.latch,
        taps=t.taps,
        blocks=[[*p, raw, tag, "hex"] for p, (raw, tag) in t.cells.items()],
    )
