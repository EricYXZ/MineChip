"""Procedural, texture-free parts for the routed PicoRV32 board.

The visual language of the earlier core study is retained for the physical
palette. Each modeled component is built from the observed block properties.
Coordinates are in block units. Dimensions smaller than a voxel describe
real components such as torch posts, repeater beds and trapdoor bars.
"""

from itertools import product, combinations
from math import sin, cos, pi, radians
from collections import Counter
import re

# Bases, polished edges, optics and contacts. Values are sRGB swatches.
SWATCHES = {
    "cyan": ("118094", 0.13, 0.39),
    "blue": ("304f99", 0.14, 0.41),
    "orange": ("de762b", 0.15, 0.36),
    "yellow": ("ecae37", 0.12, 0.36),
    "red": ("bc302b", 0.17, 0.34),
    "magenta": ("b43779", 0.12, 0.39),
    "black": ("403538", 0.12, 0.57),
    "lime": ("8cbb3c", 0.09, 0.39),
    "white": ("e1cebc", 0.11, 0.45),
    "lime_G": ("659e35", 0.18, 0.23),
    "lime_E": ("b8d576", 0.39, 0.21),
    "lamp": ("a35a25", 0.17, 0.35),
    "basalt": ("4b535e", 0.12, 0.42),
    "trim": ("283139", 0.18, 0.36),
    "cyan_G": ("288499", 0.18, 0.23),
    "cyan_E": ("62bdc5", 0.39, 0.21),
    "blue_G": ("355882", 0.22, 0.25),
    "blue_E": ("6584b1", 0.38, 0.21),
    "red_G": ("9c3132", 0.15, 0.24),
    "red_E": ("e0604c", 0.34, 0.23),
    "gray_G": ("515665", 0.30, 0.26),
    "gray_E": ("7c8992", 0.27, 0.23),
    "magenta_G": ("853f6b", 0.16, 0.27),
    "magenta_E": ("c87399", 0.35, 0.22),
    "porcelain": ("ced3d1", 0.10, 0.42),
    "slab": ("949e9e", 0.23, 0.41),
    "insulator": ("fbf1d5", 0.16, 0.39),
    "shaft": ("976139", 0.14, 0.45),
    "shaftLight": ("c18144", 0.17, 0.40),
    "ruby": ("b20f14", 0.16, 0.28),
    "ember": ("ff2d16", 0.18, 0.28),
    "hot": ("ffe2a1", 0.10, 0.29),
    "garnet": ("650e19", 0.10, 0.28),
    "lineOff": ("722123", 0.15, 0.41),
    "lineOn": ("fa2c1e", 0.13, 0.36),
    "iron": ("9098a0", 0.63, 0.37),
    "tin": ("d6d8d2", 0.52, 0.32),
    "anodized": ("4e5660", 0.47, 0.43),
    "steel": ("656d73", 0.46, 0.40),
    "seam": ("333943", 0.40, 0.42),
    "void": ("191e26", 0.25, 0.48),
    "copper": ("c37e49", 0.49, 0.34),
    "patina": ("557b71", 0.27, 0.46),
    "inset": ("483228", 0.32, 0.42),
    "brick": ("565563", 0.17, 0.55),
}


# Precompute a watertight 24-vertex, single-baseline chamfered cuboid.
def topology(beveled):
    desc = []
    for signs in product((-1, 1), repeat=3):
        for idx in range(3) if beveled else [-1]:
            desc.append((signs, idx))
    faces = []
    pv = [
        tuple(signs[j] * (1 if (i == j or i == -1) else 0.811) for j in range(3))
        for signs, i in desc
    ]

    def face(ids, edge):
        from math import atan2

        center = [sum(pv[i][j] for i in ids) / len(ids) for j in range(3)]
        a = tuple(pv[ids[0]][j] - center[j] for j in range(3))
        b = tuple(
            center[(j + 1) % 3] * a[(j + 2) % 3] - center[(j + 2) % 3] * a[(j + 1) % 3]
            for j in range(3)
        )

        def turn(i):
            r = [pv[i][j] - center[j] for j in range(3)]
            return atan2(sum(u * v for u, v in zip(r, b)), sum(u * v for u, v in zip(r, a)))

        faces.append((tuple(sorted(ids, key=turn)), edge))

    for axis in range(3):
        for s in [-1, 1]:
            face([j for j, (sg, i) in enumerate(desc) if sg[axis] == s and i in (axis, -1)], False)
    if beveled:
        for ax, bx in combinations(range(3), 2):
            for aa, bb in product((-1, 1), repeat=2):
                face(
                    [
                        j
                        for j, (sg, i) in enumerate(desc)
                        if i in (ax, bx) and sg[ax] == aa and sg[bx] == bb
                    ],
                    True,
                )
        for start in range(0, len(desc), 3):
            face([start, start + 1, start + 2], True)
    edges = Counter(tuple(sorted((f[i - 1], f[i]))) for f, _ in faces for i in range(len(f)))
    assert set(edges.values()) == {2}
    return desc, faces


TOPO = [topology(False), topology(True)]


class Part:
    def __init__(self):
        self.v = []
        self.f = []
        self.m = []

    def box(self, c, s, mat, bevel=0, edge=None, rotate=None):
        if any(v <= 0 for v in s):
            raise ValueError((c, s, mat))
        offset = len(self.v)
        desc, faces = TOPO[int(bevel > 0)]
        x, y, z = c
        hx, hy, hz = s[0] * 0.5, s[1] * 0.5, s[2] * 0.5
        bevel = min(bevel, 0.92 * min(hx, hy, hz))
        for (a, b, w), axis in desc:
            p = (
                x + a * (hx - (bevel if axis != 0 else 0)),
                y + b * (hy - (bevel if axis != 1 else 0)),
                z + w * (hz - (bevel if axis != 2 else 0)),
            )
            if rotate:
                p = rotate(*p)
            self.v.append(p)
        for ids, ed in faces:
            self.f.append(tuple(offset + i for i in ids))
            self.m.append((edge or mat) if ed else mat)

    def add(self, src, delta=(0.0, 0.0, 0.0)):
        i = len(self.v)
        x, y, z = delta
        self.v.extend((a + x, b + y, c + z) for a, b, c in src.v)
        self.f.extend(tuple(k + i for k in f) for f in src.f)
        self.m.extend(src.m)

    def rotate_z(self, ang):
        u, v = round(cos(ang), 7), round(sin(ang), 7)
        self.v = [(x * u - y * v, x * v + y * u, z) for x, y, z in self.v]

    def bounds(self):
        return [(min(r), max(r)) for r in zip(*self.v)]


def shape(desc):
    p = Part()
    B = p.box
    kind = desc.split("[", 1)[0]
    data = dict(re.findall(r"(\w+)=([a-z0-9]+)", desc))
    c = kind.split("_")[0]
    facing = data.get("facing", "north")
    on = data.get("lit", data.get("powered")) == "true"
    locked = data.get("locked") == "true"
    delay = int(data.get("delay", 1))
    line = "lineOn" if on else "lineOff"
    # Positive Y points towards Minecraft north.
    if kind.endswith("_concrete") or kind.endswith("_terracotta"):
        B((0, 0, 0), (0.997, 0.997, 0.997), c, 0.023)
    elif kind.endswith("_stained_glass"):
        B((0, 0, 0), (0.994, 0.994, 0.994), c + "_G", 0.034, c + "_E")
    elif kind in ("repeater", "comparator"):
        # Redstone repeater, broad quartz pad and two ruby contacts. In
        # Minecraft the state facing points towards the signal source.
        B((0, 0, -0.439), (0.993, 0.993, 0.122), "porcelain", 0.017, "slab")
        B((0, 0.01, -0.372), (0.063, 0.945, 0.012), line)

        def post(x, y, lit=True):
            B((x, y, -0.261), (0.113, 0.113, 0.210), "shaftLight", 0.007)
            B((x, y, -0.172), (0.133, 0.133, 0.041), "garnet")
            B((x, y, -0.117), (0.185, 0.185, 0.095), "ember" if lit else "ruby", 0.011)
            B((x, y, -0.061), (0.123, 0.123, 0.019), "hot" if lit else "garnet", 0.004)

        if kind == "repeater":
            # Direction marker in the ceramic and a stepped delay track.
            B((0, 0.145, -0.372), (0.246, 0.061, 0.013), line)
            for k in (-1, 1):
                B((k * 0.093, 0.084, -0.372), (0.06, 0.068, 0.013), line)
                B((k * 0.104, -0.166, -0.373), (0.023, 0.430, 0.010), "slab")
                for j in range(4):
                    B((k * 0.161, 0.017 - 0.121 * j, -0.372), (0.067, 0.028, 0.012), "slab")
            post(0, 0.323, on)
            if not locked:
                post(0, 0.017 - 0.121 * (delay - 1), on)
            else:
                B((0, 0.016, -0.270), (0.776, 0.157, 0.207), "seam", 0.016)
                B((0, 0.016, -0.156), (0.645, 0.134, 0.024), "steel", 0.008)
        else:
            B((0, -0.15, -0.370), (0.575, 0.058, 0.013), line)
            for k in (-1, 1):
                B((k * 0.252, -0.074, -0.373), (0.058, 0.25, 0.011), line)
                post(k * 0.252, -0.231, on)
            post(0, 0.295, on)
        p.rotate_z({"south": 0, "north": pi, "east": pi / 2, "west": -pi / 2}[facing])
    elif kind in ("redstone_torch", "redstone_wall_torch"):
        wall = kind == "redstone_wall_torch"
        ang = radians(22.5)

        def tilt(x, y, z):
            h = z + 0.50
            return (x, y * cos(ang) + h * sin(ang) - 0.431, h * cos(ang) - y * sin(ang) - 0.212)

        rot = tilt if wall else None
        B((0, 0, -0.225), (0.135, 0.135, 0.55), "shaft", 0.009, rotate=rot)
        B((0, 0, -0.060), (0.151, 0.151, 0.045), "shaftLight", rotate=rot)
        B((0, 0, 0.022), (0.154, 0.154, 0.123), "garnet", 0.006, rotate=rot)
        B((0, 0, 0.112), (0.222, 0.222, 0.160), "ember" if on else "ruby", 0.016, rotate=rot)
        B((0, 0, 0.210), (0.145, 0.145, 0.048), "hot" if on else "garnet", 0.008, rotate=rot)
        if wall:
            p.rotate_z({"north": 0, "south": pi, "east": -pi / 2, "west": pi / 2}[facing])
    elif kind == "observer":
        # A continuous return riser seen on the outer side of the stack.
        B((0, 0, 0), (0.985, 0.985, 0.996), "steel", 0.026, "seam")
        for side in range(4):
            one = Part()
            one.box((0, -0.494, 0.010), (0.713, 0.009, 0.554), "anodized")
            one.box((0, -0.501, 0.028), (0.074, 0.009, 0.310), "iron")
            for s in (-1, 1):
                one.box((s * 0.069, -0.501, -0.049), (0.062, 0.010, 0.074), "iron")
            one.box((0, -0.497, 0.331), (0.84, 0.010, 0.051), "seam")
            one.rotate_z(side * pi / 2)
            p.add(one)
        for sign in (-1, 1):
            B((sign * 0.19, 0, 0.499), (0.105, 0.104, 0.005), "void")
        B((0, 0.20, 0.499), (0.305, 0.09, 0.005), "seam")
        B((0, 0, -0.499), (0.174, 0.174, 0.006), "garnet")
        if facing != "up":
            # The sensing face of the prototype points along local +Z.
            rotate = {
                "down": lambda x, y, z: (x, -y, -z),
                "north": lambda x, y, z: (x, z, -y),
                "south": lambda x, y, z: (x, -z, y),
                "east": lambda x, y, z: (z, y, -x),
                "west": lambda x, y, z: (-z, y, x),
            }[facing]
            p.v = [rotate(*v) for v in p.v]
    elif kind == "iron_trapdoor":
        for side in (-1, 1):
            B((side * 0.41, 0, -0.409), (0.174, 0.991, 0.182), "iron", 0.012, "tin")
            B((0, side * 0.41, -0.409), (0.645, 0.174, 0.182), "iron", 0.012, "tin")
        B((0, 0, -0.409), (0.132, 0.644, 0.182), "iron", 0.010)
        for side in (-1, 1):
            B((side * 0.194, 0, -0.409), (0.254, 0.132, 0.182), "iron", 0.010)
        if data["open"] == "true":
            p.v = [(x, z, -y) for x, y, z in p.v]
            p.rotate_z({"north": 0, "south": pi, "east": -pi / 2, "west": pi / 2}[facing])
        elif data["half"] == "top":
            p.v = [(x, -y, -z) for x, y, z in p.v]
    elif kind == "waxed_copper_bulb":
        B((0, 0, 0), (0.956, 0.956, 0.956), "hot" if on else "inset", 0.024)
        for panel in range(3):
            for i, j in product((-1, 1), repeat=2):
                pos = [i * 0.44, j * 0.44]
                size = [0.111, 0.111]
                pos.insert(panel, 0)
                size.insert(panel, 0.994 if panel == 2 else 0.769)
                B(pos, size, "copper" if panel == 2 else "patina", 0.010)
        for k in range(4):
            one = Part()
            one.box((0, -0.482, 0), (0.17, 0.03, 0.72), "copper")
            one.box((0, -0.482, 0), (0.72, 0.031, 0.17), "copper")
            one.box((0, -0.497, 0), (0.210, 0.015, 0.210), "garnet")
            one.rotate_z(k * pi / 2)
            p.add(one)
    elif kind == "deepslate_brick_wall":
        B((0, 0, 0), (0.400, 0.400, 1.0), "brick", 0.018)
        for k, direction in enumerate(["south", "east", "north", "west"]):
            if data[direction] == "none":
                continue
            h = 0.875 if data[direction] == "low" else 1.0
            one = Part()
            one.box((0, -0.349, -0.5 + h * 0.5), (0.385, 0.299, h), "brick", 0.013)
            one.rotate_z(k * pi / 2)
            p.add(one)
    else:
        raise ValueError(desc)
    assert all(mat in SWATCHES for mat in p.m)
    return p


def build_master(key, templates):
    obj = Part()
    for x, y, z, k in key:
        obj.add(templates[k], (x, -z, y))
    return obj


def preview_master(master):
    # A deliberately cheap viewport proxy per group. A separate GN branch
    # renders the full set of placed cells with detailed powered components.
    proxy = Part()
    counts = Counter(master.m)
    priority = [
        "red",
        "magenta",
        "cyan",
        "blue",
        "orange",
        "yellow",
        "red_G",
        "magenta_G",
        "cyan_G",
        "blue_G",
        "steel",
        "porcelain",
        "ember",
    ]
    mat = next((m for m in priority if m in counts), counts.most_common(1)[0][0])
    bounds = master.bounds()
    proxy.box(tuple((u + v) / 2 for u, v in bounds), tuple(v - u for u, v in bounds), mat)
    return proxy
