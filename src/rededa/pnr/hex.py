"""Dust-free 0..15 datapath. Every stage transports a level, never a bit bus."""

from __future__ import annotations

from collections import Counter

from ..frontend.hex import ports, outputs, require
from ..frontend import hexflow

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


_BRANCH = object()


class Fork(Track):
    """A planar subtree. Compare-mode buffers isolate each outgoing arm."""

    def __init__(self):
        super().__init__()
        self.ends = {}
        self.latches = {}
        self.block(0, 0)

    def step(self, stage):
        op = stage["op"]
        if op not in hexflow.MODULAR:
            return super().step(stage)
        # ~(~a - b mod 16) is a+b mod 16. Keep carry truncation
        # physically distinct from the much smaller saturating adder.
        if op == "wrap_add":
            super().step({"op": "invert"})
        self.difference(stage["arg"])
        if op == "wrap_add":
            super().step({"op": "invert"})

    def difference(self, operand):
        """Compute unsigned (a-b) mod 16 from two directional differences."""
        self.kind = "wrap_sub"
        self.pad(6)
        x, z = self.x, self.z
        self.operand(x + 9, z, W, operand)
        self.block(x + 8, z)
        # A and B drive opposite corners of a planar diamond. North carries
        # P=max(a-b,0), south N=max(b-a,0). They cannot both be positive.
        for side, d, across in ((x, N, E), (x + 8, S, W)):
            v = d[1]
            self.connect(side, z, d, 3)
            self.block(side, z + 3 * v)
            self.connect(side, z + 3 * v, across, 4)
            self.block(x + 4, z + 3 * v)
            other = side + 8 * across[0]
            self.connect(other, z, d, 4)
            self.block(other, z + 4 * v)
            self.connect(other, z + 4 * v, (-across[0], 0), 4)
            self.cmp(x + 4, z + 4 * v, d, subtract=True)
            self.block(x + 4, z + 5 * v)

        self.connect(x + 4, z - 5, N, 8)
        self.block(x + 4, z - 13)
        self.connect(x + 4, z + 5, E, 8)
        self.x, self.z = x + 12, z + 5
        self.block(self.x, self.z)
        # A zero maps to zero. Nonzero N maps to 15 - (N - 1).
        left, right = Fork(), Fork()
        left.step({"op": "ge", "arg": 1})
        right.step({"op": "sub", "arg": 1})
        self.join(left, right, {"op": "sub"})
        self.step({"op": "max", "arg": _BRANCH})
        tx, tz = self.inlet
        self.connect(x + 4, z - 13, E, tx - (x + 4))
        self.block(tx, z - 13)
        self.connect(tx, z - 13, S, tz - (z - 13))

    def operand(self, x, z, d, arg):
        if arg is not _BRANCH:
            return super().operand(x, z, d, arg)
        self.cmp(x, z, d)
        self.inlet = (x - d[0], z - d[1])
        self.block(*self.inlet)

    def append(self, child):
        self.merge(child, 0)
        self.x += child.x
        self.z += child.z

    def join(self, left, right, stage):
        # Both arms see the same strongly powered junction. The secondary
        # arm passes above the main one in plan view, then turns south into
        # the operand diode. No two conducting spans share a block.
        self.kind = "split"
        self.pad(6)
        distance = max(
            8,
            max(p[2] for p in right.cells) - min(p[2] for p in left.cells) + 7,
        )
        self.connect(self.x, self.z, N, distance)
        self.merge(right, distance)
        sx, sz = self.x + right.x, self.z + right.z - distance
        self.append(left)
        if sx > self.x:
            self.pad(max(2, sx - self.x))
        self.step({**stage, "arg": _BRANCH})
        tx, tz = self.inlet
        self.kind = "join"
        self.connect(sx, sz, E, tx - sx)
        self.block(tx, sz)
        self.connect(tx, sz, S, tz - sz)

    def merge(self, child, distance):
        dx, dz = self.x, self.z - distance

        def point(p):
            return (dx + p[0], p[1], dz + p[2])

        for pos, cell in child.cells.items():
            if not distance and pos == (0, 72, 0):
                continue
            target = point(pos)
            require(target not in self.cells, f"branch overlap at {target}")
            self.cells[target] = cell
        self.taps.extend(point(p) for p in child.taps)
        require(not self.inputs.keys() & child.inputs.keys(), "cannot cross a shared operand rail")
        self.inputs.update({name: point(p) for name, p in child.inputs.items()})
        self.ends.update({name: point(p) for name, p in child.ends.items()})
        for name, latch in child.latches.items():
            self.latches[name] = {k: p if k == "enable" else point(p) for k, p in latch.items()}

    def parallel(self, children, shared):
        """Drive several parallel operators with two shared operands.

        The main input turns south onto one rail. A single barrel on the north
        rail feeds each side input. Results and any subsequent stages fit into
        disjoint rectangles between the two rails.
        """
        self.kind = "split"
        north = self.z + min(p[2] for arm in children for p in arm.cells) - 6
        south = self.z + max(p[2] for arm in children for p in arm.cells) + 6
        self.pad(6)
        self.connect(self.x, self.z, S, south - self.z)
        self.block(self.x, south)
        self.barrel(self.x - 2, north, shared)
        self.cmp(self.x - 1, north)
        self.block(self.x, north)
        top = bottom = self.x
        offset = self.x + 6
        for arm in children:
            # Replace the side barrel with a driver fed from the common rail.
            side = arm.inputs.pop(shared, None)
            if side is not None:
                u, y, v = side
                require(y == 72, "a strength rail cannot replace a latch enable")
                arm.cells[side] = ("cyan_concrete", "split")
                self.connect(top, north, E, offset + u - top)
                top = offset + u
                self.block(top, north)
                self.connect(top, north, S, self.z + v - north)
            self.connect(bottom, south, E, offset - bottom)
            bottom = offset
            self.block(bottom, south)
            self.connect(bottom, south, N, south - self.z)
            self.x = offset
            self.block(self.x, self.z)
            self.merge(arm, 0)
            offset += max(p[0] for p in arm.cells) + 6

    def fork(self, children):
        used = Counter(k for child in children for k in child.inputs)
        common = [k for k, n in used.items() if n > 1]
        if common:
            require(len(common) == 1, "parallel operators may share one side rail")
            self.parallel(children, common[0])
            return
        # A northbound branch must clear all more easterly siblings.
        # Place the final arm in line and pack the others in reverse order.
        ceiling = 0
        spans = []
        for child in reversed(children):
            low = min(p[2] for p in child.cells)
            high = max(p[2] for p in child.cells)
            distance = max(8, high - ceiling + 5) if spans else 0
            spans.append(distance)
            ceiling = low - distance
        self.kind = "split"
        for child, distance in zip(children, reversed(spans), strict=True):
            if len(children) > 1:
                self.pad(6)
            if distance:
                self.connect(self.x, self.z, N, distance)
            self.merge(child, distance)


def _paths(spec):
    """Reduce nested series/parallel regions before routing outward fan-out."""
    shapes = {}
    outputs = spec["outputs"].copy()
    nodes = {spec["input"]} | {s["id"] for s in spec["stages"]}

    def ancestors(node):
        path = [node]
        while path[-1] != spec["input"]:
            require(path[-1] in shapes, f"cannot route crossing branches at {path[-1]}")
            path.append(shapes[path[-1]][0])
        return path

    def chain(nodes):
        path = Fork()
        for name in reversed(nodes):
            _, part = shapes.pop(name)
            path.append(part)
            for key in [k for k, v in outputs.items() if v == name]:
                # A strength probe may tap an arm without consuming the arm.
                path.kind = "output"
                path.pad(4)
                path.ends[key] = path.cmp(path.x, path.z + 1, S)
                del outputs[key]
        return path

    for stage in spec["stages"]:
        arm = Fork()
        parent, other = stage["from"], stage.get("arg")
        if other in nodes:
            first = ancestors(parent)
            second = ancestors(other)
            right = set(second)
            parent = next(k for k in first if k in right)
            left = chain(first[: first.index(parent)])
            right = chain(second[: second.index(parent)])
            arm.join(left, right, stage)
        else:
            arm.step(stage)
            if arm.latch:
                arm.latches[stage["id"]] = arm.latch
        shapes[stage["id"]] = (parent, arm)
    return shapes, outputs


def _flow(spec):
    shapes, outputs = _paths(spec)
    branches = {node: [] for node in (spec["input"], *shapes)}
    for name, node in outputs.items():
        tip = Fork()
        tip.kind = "output"
        tip.ends[name] = tip.cmp(1, 0)
        branches[node].append(tip)
    for name, (parent, arm) in reversed(shapes.items()):
        require(parent in branches, f"cannot route crossing branches at {parent}")
        arm.fork(branches.pop(name))
        branches[parent].append(arm)
    t = Fork()
    t.barrel(-2, 0, spec["input"])
    t.cmp(-1, 0)
    t.fork(branches[spec["input"]])
    return t


def build(spec):
    pins = ports(spec)
    extra = {}
    if hexflow.is_flow(spec):
        t = _flow(spec)
        t.inputs = {k: t.inputs[k] for k in pins}
        ends = [t.ends[k] for k in outputs(spec)]
        extra["latches"] = {k: t.latches[k] for k in hexflow.state(spec)}
        if spec.get("binary_outputs"):
            extra["binary_outputs"] = spec["binary_outputs"]
    else:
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
        **extra,
        blocks=[[*p, raw, tag, "hex"] for p, (raw, tag) in t.cells.items()],
    )
