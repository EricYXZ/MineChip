"""Stacked orthogonal switch matrices. Coordinates are world X,Y,Z.
Each layer distributes toward -u and collects toward +v, then swaps axes.
"""

from collections import Counter, defaultdict
from functools import cache
from math import prod

DUST = "redstone_wire"
LAMP = "redstone_lamp"
TORCH = "redstone_torch"
SOLID = "orange_concrete"
GLASS = "light_blue_stained_glass"
VIA = "yellow_stained_glass"
BUS = "cyan_stained_glass"
DIR = {"west": (1, 0, 0), "east": (-1, 0, 0), "north": (0, 0, 1), "south": (0, 0, -1)}


def schedule(nl, pitch, order):
    @cache
    def level(i):
        if i not in nl.cells:
            return 0
        return 1 + max(level(abs(p)) for p in nl.cells[i][0])

    depth = max(level(i) for i in nl.outputs.values())
    last = {i: depth for i in nl.outputs.values()}
    demand = Counter()
    for i, (pins, inv) in nl.cells.items():
        for v in pins:
            last[abs(v)] = max(level(i) - 1, last.get(abs(v), 0))
            demand[abs(v)] += 1
    rows = [dict.fromkeys([*nl.inputs.values(), *nl.constants])]
    for d in range(1, depth + 1):
        layer = {
            i: (nl.cells[i] if level(i) == d else ([i], False))
            for i in last
            if level(i) <= d <= last[i]
        }
        idx = list(rows[-1])

        def rank(i):
            pins = layer[i][0]
            fan = len(pins) + demand[i]
            reach = sum(idx.index(abs(p)) for p in pins) / len(pins)
            return (-fan, reach, i) if order == 0 else (reach, -fan, i)

        keys = sorted(layer, key=rank)
        if d == depth:
            keys = list(dict.fromkeys(nl.outputs.values()))
        rows.append({i: layer[i] for i in keys})
    return rows


class Layout:
    def __init__(self, nl, pdk, order=0, panel=False, base=60):
        self.nl, self.pdk, self.base = nl, pdk, base
        self.blocks, self.tags, self.inputs, self.outputs = {}, {}, {}, {}
        self.cells, self.vias, self.stages = [], [], []
        self.panel = panel
        pitch = pdk["pitch"]
        rows = schedule(nl, pitch, order)
        depth = len(rows) - 1
        if base - 1 < pdk["min_y"] or base + depth * 6 > pdk["max_y"]:
            raise ValueError(f"{depth} stages outside build height at Y={base}")
        if panel and (depth != 2 or not all(inv for pins, inv in rows[-1].values())):
            raise ValueError(
                "front panel requires two stages and inverting final cells"
            )
        for d, layer in enumerate(rows):
            self.stages.append(
                {
                    "stage": d,
                    "y": base + 6 * d,
                    "axis": "Z" if d % 2 else "X",
                    "nets": list(layer),
                }
            )
        self.tag = "IO"
        for j, i in enumerate(rows[0]):
            z = -j * pitch
            self.wire((4, base, z), GLASS)
            if i in nl.constants:
                self.put((5, base, z), "redstone_block" if nl.constants[i] else "glass")
                continue
            x = 16 if panel else 5
            pos = x, base, z
            self.device(pos, "lever[face=floor,facing=west]", "white_concrete")
            for name, v in nl.inputs.items():
                if v == i:
                    self.inputs[name] = pos
            if panel:
                self.rep((15, base, z), "east")
                for a in range(5, 15):
                    self.wire((a, base, z), GLASS)
        for d, (src, dst) in enumerate(zip(rows, rows[1:])):
            self.matrix(d, src, dst)
        self.tag = "OUT"
        for j, i in enumerate(rows[-1]):
            names = [n for n, v in nl.outputs.items() if v == i]
            if not names:
                continue
            y = base + depth * 6
            b = -j * pitch
            if panel:
                self.rep((5, y, b), "west")
                for x in range(6, 16):
                    self.wire((x, y - (x - 6), b), "smooth_quartz")
                lamp = 16, y - 9, b
            else:
                self.rep(
                    (b, y, 3) if depth % 2 else (3, y, b),
                    "south" if depth % 2 else "east",
                )
                lamp = (b, y, 2) if depth % 2 else (2, y, b)
            self.put(lamp, LAMP)
            for name in names:
                self.outputs[name] = lamp
        # Routing groups aliases onto a shared lamp. Restore RTL order before
        # serializing observations, including non-adjacent aliases and ties.
        self.outputs = {name: self.outputs[name] for name in nl.outputs}
        self.size = [max(a) - min(a) + 1 for a in zip(*self.blocks)]
        w = pdk["weights"]
        self.score = len(self.blocks) * w["block"] + prod(self.size) * w["volume"]

    def put(self, p, b):
        if p in self.blocks:
            raise ValueError(f"collision {p} {b} vs {self.blocks[p]}")
        self.blocks[p] = b
        self.tags[p] = self.tag

    def device(self, p, b, support):
        x, y, z = p
        self.put((x, y - 1, z), support)
        self.put(p, b)

    def wire(self, p, material):
        self.device(p, DUST, material)

    def rep(self, p, facing):
        self.device(p, f"repeater[facing={facing},delay=1]", "light_gray_stained_glass")

    def matrix(self, d, src, dst):
        y = self.base + d * 6
        pitch = self.pdk["pitch"]

        def pt(u, v, h):
            return (v, y + h, u) if d % 2 else (u, y + h, v)

        dist, collect = ("south", "west") if d % 2 else ("east", "north")
        lanes = {n: -pitch * j for j, n in enumerate(src)}
        taps = defaultdict(list)
        for j, (net, (pins, inv)) in enumerate(dst.items()):
            if len(pins) > self.pdk["max_fanin"]:
                raise ValueError("cell exceeds PDK fan-in")
            x = -pitch * j
            self.tag = f"L{d + 1}.{net}"
            joins = []
            for pin in pins:
                z = lanes[abs(pin)]
                taps[abs(pin)].append(x - 2)
                if pin < 0:
                    self.rep(pt(x - 2, z + 1, 0), collect)
                    self.inverter(pt, x - 2, z + 2, 0)
                    self.wire(pt(x - 1, z + 2, 3), VIA)
                    joins.append(z + 2)
                else:
                    self.wire(pt(x - 2, z + 1, 1), VIA)
                    self.wire(pt(x - 1, z + 1, 2), VIA)
                    joins.append(z + 1)
                self.vias.append(
                    dict(
                        stage=d + 1,
                        src=abs(pin),
                        dst=net,
                        kind="INV_UP3" if pin < 0 else "UP3",
                        start=pt(x - 2, z, 0),
                        end=pt(x, joins[-1], 3),
                    )
                )
            # Every branch gets a restoring repeater after the join.
            # A long empty span needs its own periodic boosters.
            count = 0
            for z in range(min(joins), 4):
                if (
                    z == 3
                    or z - 1 in joins
                    or count == 15
                    or (count == 14 and z + 1 in joins)
                ):
                    if z in joins:
                        raise ValueError("collector repeater at tap")
                    self.rep(pt(x, z, 3), collect)
                    count = 0
                else:
                    self.wire(pt(x, z, 3), BUS)
                    count += 1
            if inv:
                self.inverter(pt, x, 4, 3)
            else:
                for v, h in [(4, 3), (5, 4), (6, 5), (5, 6), (4, 6)]:
                    self.wire(pt(x, v, h), VIA)
            self.cells.append(
                dict(
                    stage=d + 1,
                    id=net,
                    pins=pins,
                    kind="NOR" if inv else "OR",
                    pos=pt(x, 4, 6),
                    bypass=net in src,
                )
            )
        for net, branch in taps.items():
            self.tag = f"L{d}.{net}"
            for u in range(3, min(branch) - 1, -1):
                p = pt(u, lanes[net], 0)
                if (3 - u) % 12 == 0:
                    self.rep(p, dist)
                else:
                    self.wire(p, GLASS)

    def inverter(self, pt, x, z, h):
        self.put(pt(x, z, h), SOLID)
        self.put(pt(x, z, h + 1), TORCH)
        self.put(pt(x, z, h + 2), SOLID)
        self.put(pt(x, z, h + 3), DUST)
