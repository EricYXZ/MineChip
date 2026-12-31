"""Directed block primitives, with integer x,z coordinates on a chosen y plane."""

from __future__ import annotations

from rededa.pnr.hex import E, N, REAR, S, W
from tools.weave3_micro.meter import require

OPPOSITE = {E: W, W: E, N: S, S: N}
SOLID = "cyan_concrete"
BASE = 48


class Tiles:
    def __init__(self):
        self.blocks = {}
        self.late = []
        self.y = BASE
        self.pins = {}
        self.probes = {}

    def point(self, x, z, h=0):
        return x, self.y + h, z

    def put(self, x, z, raw, h=0, *, late=False):
        p = self.point(x, z, h)
        if p in self.blocks:
            raise ValueError(f"overlap at {p}: {raw} vs {self.blocks[p]}")
        self.blocks[p] = raw
        if late:
            self.late.append(p)
        return p

    def block(self, x, z, h=0):
        return self.put(x, z, SOLID, h)

    def ref(self, x, z, level=15, h=0):
        require(level in (1, 2, 3, 4, 5, 6, 8, 15), "unstable reference")
        raw = "redstone_block" if level == 15 else f"composter[level={level}]"
        return self.put(x, z, raw, h, late=True)

    def diode(self, x, z, d, h=0, *, delay=0, sub=False, late=False):
        require(d in REAR and 0 <= delay <= 4 and not (delay and sub), "invalid diode")
        self.put(x, z, "glass", h - 1)
        op = f"repeater[delay={delay}" if delay else (
            "comparator[mode=subtract" if sub else "comparator[mode=compare")
        return self.put(x, z, op + ",facing=" + REAR[d] + "]", h, late=late)

    def wire(self, x, z, d, length, h=0, *, bit=False, end=True, extra=0):
        """Travel from a solid. For a side lead, the last diode faces the target."""
        require(length >= 2 and (not extra or bit), "invalid span")
        for j in range(1, length):
            u, v = x + d[0]*j, z + d[1]*j
            if j % 2 or j + 1 == length:
                inc = min(extra, 3)
                self.diode(u, v, d, h, delay=(1+inc if bit else 0))
                extra -= inc
            else:
                self.block(u, v, h)
        require(not extra, "delay outside span capacity")
        if end:
            return self.block(x + d[0]*length, z + d[1]*length, h)
        return self.point(u, v, h)

    def line(self, points, h=0, *, bit=False, end=True):
        for j, ((x, z), (tx, tz)) in enumerate(zip(points, points[1:])):
            n = abs(tx-x) + abs(tz-z)
            require(n >= 2 and (x == tx or z == tz), "axis-aligned walk required")
            p = self.wire(x, z, ((tx-x)//n, (tz-z)//n), n, h,
                          bit=bit, end=end or j+2 < len(points))
        return p

    def rise(self, x, z, h, height):
        require(height >= 2 and not height % 2, "integer torch elevation")
        for t in range(h, h + height, 2):
            self.put(x, z, "redstone_torch", t+1)
            p = self.block(x, z, t+2)
        return p

    def bend_up(self, x, z, d, h):
        """An inverting step to a solid one layer up and one site aside."""
        u, v = x+d[0], z+d[1]
        self.put(u, v, "redstone_wall_torch[facing=" + REAR[OPPOSITE[d]] + "]", h)
        return self.block(u, v, h+1)

    def pin(self, key, x, z, h=0, side=None):
        require(key not in self.pins, "duplicate pin")
        if side:
            p = self.put(x+side[0], z+side[1],
                         "lever[face=wall,facing=" + REAR[OPPOSITE[side]] + "]", h)
        else:
            p = self.put(x, z, "lever[face=floor,facing=north]", h+1)
        self.pins[key] = p
        return p

    def tap(self, key, p):
        require(key not in self.probes and p in self.blocks, "unbound or duplicate tap")
        self.probes[key] = p
        return p

    def dac(self, x, z, direction, port, offset):
        """Four digital pins into a strength by subtracting disabled weights."""
        dx, _ = direction
        self.ref(x-dx*16, z)
        for i in range(4):
            a = x + dx*(4*i - 15)
            self.block(a-2*dx, z+1)
            self.pin((port, offset+i), a-2*dx, z+1)
            self.diode(a-dx, z+1, direction, delay=1)
            self.ref(a, z+2, 1 << i)
            self.tap(("weight",port,offset+i), self.diode(a, z+1, N, sub=True))
            self.diode(a, z, direction, sub=True)
            self.block(a+dx, z)
            self.diode(a+2*dx, z, direction)
            self.block(a+3*dx, z)

    def diamond(self, x, z, span=4, depth=2, h=0):
        """Opposing rear/side connections give P=max(a-b,0), Q=max(b-a,0)."""
        require(span >= 4 and span % 2 == 0, "diamond needs an even span")
        c = x + span//2
        result = []
        for u, v, d in ((x, x+span, -1), (x+span, x, 1)):
            t = z + d*depth
            self.line([(u,z),(u,t),(c,t)],h)
            self.line([(v,z),(v,t+d),(c,t+d)],h,end=False)
            result.append(self.diode(c,t+d,(0,d),h,sub=True))
            self.block(c,t+2*d,h)
        return result

    def xor_pair(self, x, z, h=0, *, span=4, left=True):
        """Two restored binary inputs. The two differences are mutually exclusive."""
        self.diamond(x,z,span,2,h)
        dest = x-4 if left else x+span+4
        self.line([(x+span//2,z-4),(dest,z-4),(dest,z)], h,bit=True)
        self.line([(x+span//2,z+4),(dest,z+4),(dest,z)], h,bit=True,end=False)
        return self.point(dest,z,h)
