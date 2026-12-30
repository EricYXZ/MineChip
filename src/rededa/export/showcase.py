"""A passive Java Edition instrument stand, kept outside the electrical envelope.

The plate and rulers are generated from the measured silicon, not a fixed
demo. All new blocks are outside the chip's one-block guard band. Sign text
is literal, and the emitted commands can only place inert blocks.
"""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from itertools import chain, product

# Graphite ceramic, pale quartz, waxed copper contacts, daylight-white light.
DARK = "black_concrete"
CERAMIC = "gray_concrete"
ETCH = "cyan_terracotta"
EDGE = "polished_deepslate"
IVORY = "smooth_quartz"
COPPER = "waxed_cut_copper"
LIGHT = "sea_lantern"
WINDOW = "light_gray_stained_glass"
IN = "lime_concrete"
OUT = "ochre_froglight"
CLK = "red_concrete"
Q = "magenta_concrete"
X = "cyan_concrete"
Z = "blue_concrete"
AUX = "orange_concrete"
NODE = "yellow_concrete"
FACE = {"north": (0, 0, -1), "south": (0, 0, 1), "west": (-1, 0, 0), "east": (1, 0, 0)}
# No redstone-producing, observing, ticking or inventory blocks.
INERT = {
    DARK,
    CERAMIC,
    ETCH,
    EDGE,
    IVORY,
    COPPER,
    LIGHT,
    WINDOW,
    IN,
    OUT,
    CLK,
    Q,
    X,
    Z,
    AUX,
    NODE,
    "gray_stained_glass",
    "lime_stained_glass",
    "yellow_stained_glass",
    "red_stained_glass",
    "light_gray_concrete",
    "smooth_quartz_slab",
    "polished_deepslate_slab",
    "dark_oak_wall_sign",
    "warped_wall_sign",
    "dark_oak_sign",
}


def _bounds(positions):
    points = iter(positions)
    first = next(points, None)
    if first is None:
        raise ValueError("cannot exhibit an empty layout")
    lo = list(first)
    hi = lo.copy()
    for pt in points:
        for j, a in enumerate(pt):
            lo[j] = min(lo[j], a)
            hi[j] = max(hi[j], a)
    return tuple(lo), tuple(hi)


def _fmt(p):
    return " ".join(str(v) for v in p)


def _distance(p, lo, hi):
    return max(max(a - v, v - b, 0) for a, v, b in zip(lo, p, hi, strict=True))


def _add(a, b):
    return tuple(x + y for x, y in zip(a, b, strict=True))


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def _unit(v):
    k = math.sqrt(_dot(v, v))
    return tuple(x / k for x in v)


def _look(eye, at):
    dx, dy, dz = (a - b for a, b in zip(at, eye, strict=True))
    yaw = math.degrees(math.atan2(-dx, dz))
    pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))
    return [round(v, 3) for v in (eye[0], eye[1] - 1.62, eye[2], yaw, pitch)]


def _shot(low, high, direction, fill=0.88):
    """Perspective fit of all eight block corners at FOV 70°, 16:10."""
    center = tuple((a + b + 1) / 2 for a, b in zip(low, high))
    half = tuple((b - a + 1) / 2 for a, b in zip(low, high))
    out = _unit(direction)
    right = _unit((out[2], 0, -out[0]))
    up = (out[1] * right[2], out[2] * right[0] - out[0] * right[2], -out[1] * right[0])
    tangent = math.tan(math.radians(35)) * fill
    radius = 0
    for signs in product((-1, 1), repeat=3):
        corner = tuple(h * s for h, s in zip(half, signs))
        radius = max(
            radius,
            _dot(corner, out)
            + max(abs(_dot(corner, right)) / 1.6, abs(_dot(corner, up))) / tangent,
        )
    eye = _add(center, tuple(v * (radius + 0.5) for v in out))
    return _look(eye, center)


def _profile(stage, layout):
    """Only span ends can support a perspective frustum plane.

    Preserve empty space inside sparse chips by retaining two values per
    Y/Z scanline instead of a cuboid that includes unoccupied upper corners.
    """
    rows = {}
    for x, y, z in chain(stage.cells, stage.signs, (v[:3] for v in layout["blocks"])):
        span = rows.setdefault((y, z), [x, x])
        span[0] = min(x, span[0])
        span[1] = max(x, span[1])
    return [(x + 0.5, y + 0.5, z + 0.5) for (y, z), xs in rows.items() for x in xs]


def _frame(points, direction, fill=0.88):
    """Fit the actual stack to all four planes and center the projection."""
    out = _unit(direction)
    right = _unit((out[2], 0, -out[0]))
    up = (out[1] * right[2], out[2] * right[0] - out[0] * right[2], -out[1] * right[0])
    tangent = math.tan(math.radians(35)) * fill

    def extent(axis, half):
        # For each axis R of the viewport, enforce both
        # +/- R.(P-C) <= (distance - out.P) * half, at every block corner.
        def support(sign):
            a, b, c = (half * v + sign * w for v, w in zip(out, axis))
            return max(a * x + b * y + c * z for x, y, z in points) + 0.5 * (
                abs(a) + abs(b) + abs(c)
            )

        a, b = support(1), support(-1)
        return (a - b) / 2, (a + b) / (2 * half)

    cx, dx = extent(right, 1.6 * tangent)
    cy, dy = extent(up, tangent)
    center = tuple(cx * a + cy * b for a, b in zip(right, up))
    eye = _add(center, tuple(v * (max(dx, dy) + 0.5) for v in out))
    # A point on the plane through the origin might be behind the camera
    # for worlds at negative coordinates. Look along the optical axis.
    return _look(eye, tuple(a - b for a, b in zip(eye, out)))


def _split(name):
    """Bound each component to 14 Latin cells or 7 CJK glyphs."""
    text = "".join(c if c.isprintable() else " " for c in str(name))
    if not text:
        return [""]
    chunks = []
    buf = ""
    size = 0
    for c in text:
        width = 2 if ord(c) > 127 else 1
        if size + width > 14:
            chunks.append(buf)
            buf = ""
            size = 0
        buf += c
        size += width
    chunks.append(buf)
    return chunks


def _sign(lines, facing=None, hue="white", wood="dark_oak"):
    if len(lines) > 4:
        raise ValueError("too many sign lines")
    msg = json.dumps(
        [str(x) for x in lines] + [""] * (4 - len(lines)),
        ensure_ascii=False,
        separators=(",", ":"),
    )
    text = "{messages:" + msg + ',color:"' + hue + '",has_glowing_text:1b}'
    block = (
        wood + "_wall_sign[facing=" + facing + "]"
        if facing
        else wood + "_sign[rotation=0]"
    )
    return (
        block
        + "{is_waxed:1b,front_text:"
        + text
        + (",back_text:" + text if not facing else "")
        + "}"
    )


def _runs(cells):
    """Partition each layer into non-overlapping XZ rectangles."""
    by_level = defaultdict(dict)
    for (x, y, z), block in cells.items():
        by_level[y][x, z] = block
    for y, row in sorted(by_level.items()):
        for x, z in sorted(row, key=lambda p: (p[1], p[0])):
            block = row.pop((x, z), None)
            if block is None:
                continue
            right = x
            while right - x < 255 and row.get((right + 1, z)) == block:
                right += 1
                del row[right, z]
            depth = 32768 // (right - x + 1)
            back = z
            while back - z + 1 < depth and all(
                row.get((a, back + 1)) == block for a in range(x, right + 1)
            ):
                back += 1
                for a in range(x, right + 1):
                    del row[a, back]
            yield (x, y, z), (right, y, back), block


class _Stage:
    def __init__(self, lo, hi):
        self.lo, self.hi = lo, hi
        self.cells = {}
        self.signs = {}
        self.annotations = []

    def put(self, x, y, z, b):
        p = x, y, z
        if not -64 <= y <= 319 or _distance(p, self.lo, self.hi) < 2:
            raise ValueError(f"stage violates electrical clearance at {p}")
        if p in self.signs or b.split("[")[0] not in INERT:
            raise ValueError(f"non-passive or reserved placement at {p}")
        self.cells[p] = b

    def label(self, x, y, z, lines, face=None, hue="white", wood="dark_oak"):
        p = x, y, z
        if p in self.cells or p in self.signs or _distance(p, self.lo, self.hi) < 2:
            raise ValueError(f"label collision at {p}")
        if (
            not -64 <= y <= 319
            or len(lines) > 4
            or any(len(_split(s)) > 1 for s in lines)
        ):
            raise ValueError(f"invalid sign at {p}: {lines}")
        anchor = (
            (x, y - 1, z) if not face else tuple(a - b for a, b in zip(p, FACE[face]))
        )
        if anchor not in self.cells:
            raise ValueError(f"unsupported sign {p} on {anchor}")
        self.signs[p] = _sign(lines, face, hue, wood)
        self.annotations.append(
            {"pos": list(p), "lines": list(lines), "face": face or "south+north"}
        )

    def emit(self):
        commands = []
        for a, b, kind in _runs(self.cells):
            head = (
                "setblock " + _fmt(a) if a == b else "fill " + _fmt(a) + " " + _fmt(b)
            )
            commands.append(head + " minecraft:" + kind)
        for p, kind in self.signs.items():
            commands.append("setblock " + _fmt(p) + " minecraft:" + kind)
        return commands


def _legend(layout):
    materials = {
        b[3].split("[", 1)[0].removeprefix("minecraft:") for b in layout["blocks"]
    }
    # Older ROM placements used cyan bitlines with no mask markings.
    # Keep their legend reproducible when auditing an existing world.
    rom = AUX in materials and any(
        c.get("kind") == "BITLINE" for c in layout.get("cells", [])
    )
    choices = [
        (IN, "输入", "拨动拉杆"),
        (X, "青 · X", "沿 X 分发"),
        (Z, "蓝 · Z", "沿 Z 分发"),
        (AUX, "橙 · 译码", "地址接点") if rom else (AUX, "橙 · 汇合", "多路接点"),
        (NODE, "黄 · 掩模", "阵内写入 1") if rom else (NODE, "黄 · 逻辑", "门输出"),
        (Q, "品红 · 存储", "寄存器"),
        (CLK, "红 · 时钟", "上升沿写入"),
    ]
    return [(b, a, c) for b, a, c in choices if b in materials]


def _plate(stage, box, deck):
    x0, z0, x1, z1 = box
    xlow, _, zlow = stage.lo
    xhigh, _, zhigh = stage.hi
    # Clip corners to form a ceramic package with a narrow metal bezel.
    for z in range(z0 - 1, z1 + 2):
        for x in range(x0 - 1, x1 + 2):
            a = min(x - x0, x1 - x)
            b = min(z - z0, z1 - z)
            d = min(a, b, a + b - 3)
            if d < -1:
                continue
            if d == -1:
                stage.put(x, 58, z, EDGE)
                continue
            if d == 0:
                mat = IVORY
            elif d == 1:
                mat = DARK
            else:
                mat = CERAMIC
                # Reference marks are locked to the world grid.
                if x % 8 == 0 and z % 8 == 0:
                    stage.put(x, deck - 1, z, LIGHT)
                    mat = "gray_stained_glass"
                elif x % 4 == z % 4 == 0:
                    mat = ETCH
            stage.put(x, deck, z, mat)
    # Thin axis bars and four-block contact pitch are independent of net order.
    for a in range(x0 + 4, x1 - 3):
        stage.put(a, deck, z0 + 1, X if a % 4 else COPPER)
        if a % 4 == 0:
            stage.put(a, deck, z0, LIGHT if a % 16 == 0 else COPPER)
            stage.put(a, deck, z1 - 1, COPPER)
    for z in range(z0 + 4, z1 - 3):
        stage.put(x0 + 1, deck, z, Z if z % 4 else COPPER)
        for x in (x0, x1):
            if z % 4 == 0:
                stage.put(x, deck, z, LIGHT if z % 16 == 0 else COPPER)
    # Four corner fiducials. Luminaires are passive and sit below the shell.
    for a, sx in ((x0, 1), (x1, -1)):
        for b, sz in ((z0, 1), (z1, -1)):
            x, z = a + 2 * sx, b + 2 * sz
            stage.put(x, deck - 1, z, LIGHT)
            stage.put(x, deck, z, WINDOW)
            stage.put(x + sx, deck, z, COPPER)
            stage.put(x, deck, z + sz, COPPER)
    # Add exact tick positions projected from the electrical box.
    for x in range(xlow, xhigh + 1, 2):
        stage.put(
            x, deck, zlow - 2, LIGHT if (x - xlow) % 8 == 0 else "light_gray_concrete"
        )
    for z in range(zlow, zhigh + 1, 2):
        stage.put(
            xhigh + 2, deck, z, LIGHT if (z - zlow) % 8 == 0 else "light_gray_concrete"
        )
    # Orthogonal corner marks surround the *actual* die projection, which
    # need not be centered in the enclosure for very large terminal banks.
    for x, sx in ((xlow - 1, 1), (xhigh + 1, -1)):
        for z, sz in ((zlow - 1, 1), (zhigh + 1, -1)):
            stage.put(x, deck, z, IVORY)
            for j in range(1, min(4, (xhigh - xlow + 2) // 2)):
                stage.put(x + sx * j, deck, z, X)
            for j in range(1, min(4, (zhigh - zlow + 2) // 2)):
                stage.put(x, deck, z + sz * j, Z)


def _outline(stage, layout, deck):
    """Inlay the electrical die, core and macro projections in the ceramic.

    Coincident boundaries share a striped track. These markings never
    extend the dimensions of the electrical layout or drive a circuit.
    """
    tracks = defaultdict(list)
    objects = [(layout["die"], COPPER), (layout["core"], X)]
    objects += [(m, Q if m["kind"] != "rom" else NODE) for m in layout.get("instances", [])]
    for obj, material in objects:
        x0, _, z0 = obj["low"]
        x1, _, z1 = obj["high"]
        cells = {(x,z) for x in range(x0,x1+1) for z in (z0,z1)}
        cells.update((x,z) for x in (x0,x1) for z in range(z0,z1+1))
        for pos in sorted(cells):
            if material not in tracks[pos]:
                tracks[pos].append(material)
    for (x,z), materials in tracks.items():
        stage.put(x, deck, z, materials[(x+z) % len(materials)])
    x0, _, z0 = layout["die"]["low"]
    stage.put(x0, deck, z0, LIGHT)
    for i, (key, material, hue) in enumerate((("die", COPPER, "orange"), ("core", X, "cyan"))):
        item = layout[key]
        sx,sy,sz = (b-a+1 for a,b in zip(item["low"],item["high"]))
        x,z = x0 - 2, z0 + i*2
        stage.put(x,deck,z,material)
        stage.label(x,deck+1,z,[key.upper(), f"X {sx}  Z {sz}", f"Y {sy}", "1 / BLOCK"], hue=hue)


def _terminal_rows(layout, group):
    is_in = group == "inputs"
    rows = []
    for i, (name, xyz) in enumerate(layout[group].items()):
        x, y, z = xyz
        is_clk = name == layout.get("clock")
        code = ("I" if is_in else "O") + f"{i:02d}"
        role = "时钟" if is_clk else ("输入" if is_in else "输出")
        color = CLK if is_clk else (IN if is_in else OUT)
        chunks = _split(name)
        coords = _split(f"{x} {y} {z}")
        text = chunks + coords
        for j in range(0, len(text), 3):
            rows.append(
                {
                    "id": code,
                    "name": name,
                    "coord": [x, y, z],
                    "color": color,
                    "lines": [code + " " + (role if j == 0 else "续")]
                    + text[j : j + 3],
                }
            )
    return rows


def _terminal_strip(stage, rows, box, side):
    if not rows:
        return []
    x0, z0, x1, z1 = box
    x = x0 if side < 0 else x1
    face = "west" if side < 0 else "east"
    lanes = z1 - z0 - 7
    ncols = min(len(rows), lanes)
    pitch = max(1, min(2, (lanes - 1) // max(1, ncols - 1)))
    # Viewed from each console's outer side, bus indices grow to the right.
    start = (z0 + z1 + side * (ncols - 1) * pitch) // 2
    pads = []
    for i, r in enumerate(rows):
        z = start - side * (i % ncols) * pitch
        y = 60 - i // ncols
        if y < 59:
            raise ValueError("terminal strip would need more than two rows")
        if y == 60:
            stage.put(x, 59, z, DARK)
            stage.put(x, 60, z, EDGE)
            stage.put(x, 61, z, r["color"])
            if pitch > 1:
                stage.put(x, 59, z - side, IVORY)
        stage.label(x + side, y, z, r["lines"], face)
        pads.append(
            {
                "name": r["name"],
                "id": r["id"],
                "pin": r["coord"],
                "sign": [x + side, y, z],
            }
        )
    return pads


def _markers(stage, layout, pins, deck):
    """Project accessible levers and under-die lamps onto the work surface."""
    seen = set()
    pads = []
    for r in pins:
        x, y, z = r["pin"]
        if (x, z) in seen:
            continue
        seen.add((x, z))
        is_clock = r["name"] == layout.get("clock")
        is_output = r["id"].startswith("O")
        if y > deck + 12 and not is_clock:
            continue
        stage.put(x, deck - 1, z, OUT if is_output else LIGHT)
        color = "red" if is_clock else "yellow" if is_output else "lime"
        stage.put(x, deck, z, color + "_stained_glass")
        group = "outputs" if is_output else "inputs"
        if len(layout[group]) <= 20 and (x, deck + 1, z) not in stage.cells:
            stage.label(
                x,
                deck + 1,
                z,
                [r["id"], _split(r["name"])[0], "上方 Y" + str(y), ""],
                hue="white",
            )
        pads.append([x, deck, z])
    return pads


_PAD_COLOR = {"input": IN, "output": NODE, "clock": CLK, "run": COPPER}
_PAD_NAME = {"input": "输入", "output": "输出", "clock": "单步", "run": "连续"}
_PAD_ID = {"input": "I", "output": "O", "clock": "CLK", "run": "RUN"}
_FACE_TEXT = {"north": "北", "south": "南", "east": "东", "west": "西"}


def _pad_text(pad, code, period):
    kind = pad["kind"]
    head = "↑ " + code + " " + _PAD_NAME[kind]
    parts = _split(pad["name"])
    if kind == "run":
        if not period:
            raise ValueError("RUN pad has no nominal oscillator period")
        return [head, "先关手动杆", f"周期 {period} GT", f"{20 / period:.4g} Hz"]
    if kind == "clock":
        return [head, parts[0], "上升沿写入", "先关 RUN" if period else "拨回再触发"]
    # Preserve vector subscripts for identifiers longer than two lines.
    if len(parts) > 2:
        parts = [parts[0][:10] + "…", parts[-1]]
    address = _fmt(pad["socket"])
    return [head, *parts, *(["接线柱 X Y Z"] if len(parts) == 1 else []), address]


def _cabinet_title(stage, layout, records):
    """A passive, outward-facing pixel sign above a wide operator display."""
    if layout.get("brand") != "MineChip" or layout.get("console_version") != 3:
        return
    lamps = [r for r in records if r["kind"] == "output"]
    if not lamps or {r["facing"] for r in records} != {"north"}:
        return
    xs = [r["pin"][0] for r in lamps]
    y = max(r["pin"][1] for r in records)
    z = stage.lo[2] - 2
    # Horizontal text reads in decreasing X when seen from the north.
    # One blank column after every glyph except the last.
    font = {
        "M": ("10001", "11011", "10101", "10001", "10001"),
        "I": ("1", "1", "1", "1", "1"),
        "N": ("10001", "11001", "10101", "10011", "10001"),
        "E": ("111", "100", "110", "100", "111"),
        "C": ("111", "100", "100", "100", "111"),
        "H": ("101", "101", "111", "101", "101"),
        "P": ("111", "101", "111", "100", "100"),
    }
    rows = ["0".join(font[c][i] for c in "MINECHIP") for i in range(5)]
    width = len(rows[0])
    if max(xs) - min(xs) + 3 < width or y + 10 > 319:
        return
    right = (min(xs) + max(xs) + width - 1) // 2
    pixels = {}
    for i, line in enumerate(["0"*width, *rows, "0"*width]):
        for j, lit in enumerate(line):
            pixels[right-j, y+10-i, z] = (
                (LIGHT if j < 15 else OUT) if lit == "1" else
                EDGE if i in (0, 6) else DARK
            )
    if pixels.keys() & (stage.cells.keys() | stage.signs.keys()):
        return
    for pos, block in pixels.items():
        stage.put(*pos, block)


def _actual_pads(stage, layout):
    """A landing and a directly aligned label at every physical pad.

    The access aisle runs along the face, 4 blocks out from each contact.
    Reserve the sight lines first. Other tiers can leave holes over a
    lower row; a label never takes priority over an operable contact.
    """
    period = (layout.get("oscillator") or {}).get("period_gt")
    groups = defaultdict(list)
    serial = Counter()
    records = []
    if period is not None and (type(period) != int or period <= 0):
        raise ValueError("expected positive integer oscillator period")
    for pad in layout["pads"]:
        face = pad["facing"]
        kind = pad["kind"]
        if face not in FACE or kind not in _PAD_ID:
            raise ValueError(f"unsupported contact {pad}")
        x, y, z = pad["contact"]
        axis = 0 if FACE[face][0] else 2
        outward = FACE[face][axis]
        boundary = (stage.lo if outward < 0 else stage.hi)[axis]
        if pad["contact"][axis] != boundary:
            raise ValueError(f"contact is not on its external {face} face: {pad}")
        code = _PAD_ID[kind]
        if kind in ("input", "output"):
            code += f"{serial[kind]:02d}"
        serial[kind] += 1
        tangent = pad["contact"][2 - axis]
        end = {
            "name": pad["name"],
            "pin": list(pad["contact"]),
            "socket": list(pad["socket"]),
            "kind": kind,
            "id": code,
            "facing": face,
        }
        groups[face, y, boundary].append((tangent, end, _pad_text(pad, code, period)))
        records.append(end)
    protected = set()
    for rec in records:
        x, y, z = rec["pin"]
        dx, _, dz = FACE[rec["facing"]]
        for dist in range(1, 6):
            for level in (y, y + 1):
                protected.add((x + dist * dx, level, z + dist * dz))
        protected.add((x + 4 * dx, y - 1, z + 4 * dz))
    held = set()

    def optional(pos, mat):
        if pos not in protected and pos not in held:
            stage.put(*pos, mat)

    for (face, y, edge), entries in groups.items():
        dx, _, dz = FACE[face]
        upper = layout.get("operator_panel") and all(
            rec["kind"] == "output" for _, rec, _ in entries
        )

        def xyz(t, d, v, dx=dx, dz=dz, edge=edge):
            return (edge + d * dx, v, t) if dx else (t, v, edge + d * dz)

        entries.sort(key=lambda e: e[0])
        spans = []
        last = None
        for t, rec, lines in entries:
            if last is not None and t - last < 2:
                raise ValueError(f"contact pitch below two at {rec['pin']}")
            if last is None or t - last > 6:
                spans.append([t - 1, t + 1])
            else:
                spans[-1][1] = t + 1
            last = t
        for a, b in spans:
            if upper:
                if layout.get("console_version")==3 and y<=316:
                    # Continuous passive header above the sight line, with
                    # end posts outside the outermost sockets. The active
                    # lamps and switches retain five clear approach blocks.
                    base=min(pin["pin"][1] for pin in records)-2
                    for t in range(a,b+1):
                        optional(xyz(t,2,y+2),EDGE)
                        optional(xyz(t,2,y+3),COPPER if (t-a)%4==0 else CERAMIC)
                    for t in (a,b):
                        for level in range(base,y+3):
                            optional(xyz(t,2,level),LIGHT if (level-base)%5==0 else EDGE)
                        optional(xyz(t,3,base),EDGE)
                continue
            for t in range(a, b + 1):
                for depth in (2, 3, 4, 5):
                    exposed = t in (a, b)
                    mat = (
                        IVORY
                        if exposed
                        else EDGE
                        if depth == 5
                        else DARK
                        if depth == 2
                        else CERAMIC
                    )
                    optional(xyz(t, depth, y - 2), mat)
                optional(xyz(t, 2, y - 1), EDGE)
                # A low illuminated heel delineates the open flight deck.
                if t in (a, b):
                    optional(xyz(t, 5, y - 2), LIGHT)
                    optional(xyz(t, 5, y - 1), WINDOW)
                elif (t - a) % 4 == 0:
                    optional(xyz(t, 5, y - 2), IVORY)
        for t, rec, lines in entries:
            if not upper:
                optional(xyz(t, 3, y - 2), _PAD_COLOR[rec["kind"]])
                optional(
                    xyz(t, 4, y - 2), LIGHT if rec["kind"] in ("run", "clock") else ETCH
                )
            for height in ((y + 2, y + 3) if upper else (y - 1, y + 2, y - 2, y + 3, y - 3)):
                sign, anchor = xyz(t, 3, height), xyz(t, 2, height)
                if 60 <= height <= 319 and not {sign, anchor} & (held | protected):
                    break
            else:
                raise ValueError(f"no aligned label clearance at {rec['pin']}")
            if height > y:
                lines = [lines[0].replace("↑", "↓"), *lines[1:]]
            stage.cells.pop(sign, None)
            stage.put(*anchor, _PAD_COLOR[rec["kind"]])
            stage.label(
                *sign,
                lines,
                face,
                wood="warped" if rec["kind"] == "output" else "dark_oak",
            )
            held.update([sign, anchor])
            rec["sign"] = list(sign)
            rec["stand"] = list(xyz(t, 4, y - 1))
    _cabinet_title(stage, layout, records)
    for rec in records:
        x, y, z = rec["pin"]
        dx, _, dz = FACE[rec["facing"]]
        rec["flight"] = (x + 4 * dx, y - 2, z + 4 * dz) not in stage.cells
        for d in range(1, 6):
            for h in (y, y + 1):
                p = x + dx * d, h, z + dz * d
                if p in stage.cells or p in stage.signs:
                    raise ValueError(f"blocked approach to {rec['name']} at {p}")
    return records


def _pad_views(views, records):
    for category, kinds in (
        ("pins", {"input"}),
        ("outputs", {"output"}),
        ("clock", {"clock", "run"}),
    ):
        group = [r for r in records if r["kind"] in kinds]
        if not group:
            continue
        focus = group[len(group) // 2]
        face = focus["facing"]
        y = focus["pin"][1]
        row = [r["pin"] for r in group if r["facing"] == face and r["pin"][1] == y]
        lo, hi = _bounds(row)
        x, z = (lo[0] + hi[0] + 1) / 2, (lo[2] + hi[2] + 1) / 2
        dx, _, dz = FACE[face]
        # At 4.2 blocks, the lever itself is within creative reach and its
        # matching plate stays visible directly below the contact.
        views[category] = _look(
            (x + dx * 4.2, y + 0.66, z + dz * 4.2),
            (x + dx * 2.1, y + 0.05, z + dz * 2.1),
        )
        if len(row) > 2:
            distance = max(6.5, max(hi[0] - lo[0], hi[2] - lo[2]) * 0.54 + 4)
            views[category + "_bank"] = _look(
                (x + dx * distance, y + 2.35, z + dz * distance),
                (x + dx * 2, y, z + dz * 2),
            )
        for r in group:
            if r["kind"] in ("run", "clock"):
                u, v, w = r["pin"]
                a, _, b = FACE[r["facing"]]
                views[r["kind"] + "_contact"] = _look(
                    (u + 0.5 + a * 4.2, v + 0.66, w + 0.5 + b * 4.2),
                    (u + 0.5 + a * 2.1, v + 0.05, w + 0.5 + b * 2.1),
                )


def _front(stage, layout, box, mid, legend):
    _, _, _, z = box
    sx, sy, sz = (b - a + 1 for a, b in zip(stage.lo, stage.hi))
    nk = len(layout.get("registers", {}))
    n = len(layout["blocks"])
    levels = max(0, len(layout["stages"]) - 1)
    chip = str(layout["top"])
    names = _split(chip)
    title_sections = [names[i : i + 2] for i in range(0, len(names), 2)]
    labels = []
    for j, part in enumerate(title_sections):
        labels.append(
            [
                ("MineChip" if layout.get("brand")=="MineChip" else "RedstoneEDA") if j == 0 else "模块名续",
                *part,
                "裸晶展示" if j == 0 else "",
            ]
        )
    labels.extend(
        [
            [f"{levels} 逻辑层", f"{n} 方块", f"X {sx}  Z {sz}", f"高度 {sy}"],
            [
                "引脚坐标",
                f"西侧 输入 {len(layout['inputs'])}",
                f"东侧 输出 {len(layout['outputs'])}",
                "按 X Y Z 读",
            ],
            ["操作", "右键拨杆", "飞行看灯", "时钟上升沿" if nk else "等待信号稳定"],
        ]
    )
    if layout.get("pads"):

        def sides(kinds):
            return (
                "".join(
                    dict.fromkeys(
                        _FACE_TEXT[p["facing"]]
                        for p in layout["pads"]
                        if p["kind"] in kinds
                    )
                )
                or "无"
            )

        labels[-2] = [
            "接线区",
            sides({"input"}) + " 输入",
            sides({"output"}) + " 输出",
            sides({"clock", "run"}) + " 时钟"
            if layout.get("clock")
            else "按箭头找端子",
        ]
        labels[-1] = ["双击空格飞行", "站在灰色廊道", "上方为真引脚", "接线柱见坐标"]
        osc = layout.get("oscillator") or {}
        if osc:
            p = osc["period_gt"]
            labels.append(["自动时钟", f"周期 {p} GT", f"{20 / p:.4g} Hz", "按 20 TPS"])
    for i, lines in enumerate(labels):
        x = mid - len(labels) - 2 + i
        stage.put(x, 59, z, EDGE)
        stage.put(x, 60, z, DARK)
        stage.put(x, 61, z, LIGHT if i == 0 else IVORY)
        stage.label(
            x,
            60,
            z + 1,
            lines,
            "south",
            wood="warped" if i < len(title_sections) else "dark_oak",
        )
    for i, (mat, role, explain) in enumerate(legend):
        x = mid + 3 + i
        stage.put(x, 59, z, EDGE)
        stage.put(x, 60, z, DARK)
        stage.put(x, 61, z, mat)
        stage.label(x, 60, z + 1, ["", role, explain, ""], "south")
    for x in range(mid - 2, mid + 3):
        stage.put(x, 59, z, IVORY if x != mid else COPPER)
        stage.put(
            x,
            59,
            z + 1,
            "smooth_quartz_slab[type=bottom]"
            if x != mid
            else "polished_deepslate_slab[type=bottom]",
        )
    for x in (mid - 2, mid + 2):
        stage.put(x, 59, z - 1, LIGHT)
    return labels


def _ruler(stage, layout, box):
    x, z = box[2] - 2, box[1] + 2
    marker = {row["y"]: row for row in layout["stages"]}
    height = stage.hi[1]
    for y in range(59, height + 1):
        stage.put(x, y, z, EDGE)
        if y not in marker:
            continue
        row = marker[y]
        color = X if row["axis"] == "X" else Z
        # The rear light is behind the measuring bar, never part of the DUT.
        stage.put(x, y, z, LIGHT)
        stage.put(x - 1, y, z, color)
        stage.put(x + 1, y, z, IVORY if row["stage"] % 2 == 0 else COPPER)
        title = "输入层" if row["stage"] == 0 else f"第 {row['stage']} 层"
        stage.label(
            x - 1,
            y,
            z + 1,
            [title, f"Y {y}", f"{row['axis']} 向", f"{len(row['nets'])} 路"],
            "south",
        )
    if height > max(marker):
        stage.put(x, height, z, LIGHT)
        stage.put(x - 1, height, z, CLK)
        stage.label(
            x - 1,
            height,
            z + 1,
            [
                "时钟和寄存器",
                f"Y {height}",
                f"{len(layout.get('registers', {}))} 位",
                "",
            ],
            "south",
        )
    return x, z


def _views(stage, layout, box, spawn, rule):
    lo, hi = stage.lo, stage.hi
    x0, z0, x1, z1 = box
    _a, _b = (x0, 58, z0), (x1, hi[1], z1 + 1)
    mid = (x0 + x1) // 2
    mZ = (z0 + z1) / 2
    y = (lo[1] + hi[1]) / 2
    points = _profile(stage, layout)
    targets = {
        "overview": _frame(points, (0.73, 0.55, 1)),
        "iso": _frame(points, (-0.7, 0.8, 1)),
        "center": _shot(lo, hi, (0.01, 0.14, 1)),
        "top": _frame(points, (0, 1, 0.003)),
        "front": _frame(points, (0, 0.35, 1)),
        "pins": _look((x0 - 5.5, 61, mZ + 0.5), (x0 - 0.125, 60.4, mZ + 0.5)),
        "outputs": _look((x1 + 6.5, 61, mZ + 0.5), (x1 + 1.125, 60.4, mZ + 0.5)),
        "legend": _look((mid + 4.5, 61.5, z1 + 6), (mid + 5.5, 60.7, z1 + 1)),
        "title": _look((mid - 4.5, 61.1, z1 + 5), (mid - 4.5, 60.6, z1 + 1)),
        "entrance": _look((mid + 0.5, 61, z1 + 10), (mid + 0.5, 62, z1)),
        "levels": _look(
            (rule[0] + 0.5, lo[1] + 6, rule[1] + 8),
            (rule[0] - 0.5, lo[1] + 6, rule[1] + 1),
        ),
        "logic": _look((lo[0] - 6.5, y + 4, lo[2] + 2), (lo[0] + 4, y, lo[2] + 6)),
    }
    if layout.get("clock"):
        p = layout["inputs"][layout["clock"]]
        targets["clock"] = _look(
            (p[0] + 3, p[1] + 2.5, p[2] - 6), (p[0] + 0.5, p[1] + 0.5, p[2] + 0.5)
        )
    if layout.get("events"):
        x, y, z = layout["events"][0]["receiver"]
        targets["return"] = _look(
            (lo[0] - 6.5, y + 2.5, z + 3.5), (x + 0.5, y + 1, z + 0.5)
        )
    sx, sy, sz = spawn
    targets["spawn"] = _look((sx + 0.5, sy + 1.62, sz + 0.5), (mid + 0.5, 63, z1 - 1))
    return targets


def replay(out, layout):
    """Reconstruct published passive labels and recheck the full exhibit."""
    if (layout.get("lamp_panel") and "panel_labels" not in layout
            and (out / "showcase.json").is_file()
            and (out / "signoff.json").is_file()):
        import json
        from ..pnr.panel_stage import archived_labels
        from ..verify.closure import digest

        frozen = json.loads((out / "signoff.json").read_bytes())
        path = out / "place.mcfunction"
        if frozen["bindings"].get(path.name) != digest(path):
            raise ValueError("altered signed panel commands")
        scene = json.loads((out / "showcase.json").read_bytes())
        commands = path.read_text(encoding="utf-8-sig").splitlines()[:layout["display"]["commands"]]
        layout = dict(layout, panel_labels=archived_labels(scene, commands))
    return design(layout)


def design(layout: dict) -> dict:
    """Compile a freestanding exhibition from actual voxel and terminal positions."""
    if layout.get("lamp_panel"):
        from ..pnr.panel_stage import design as panel_stage
        return panel_stage(layout)
    lo, hi = _bounds(tuple(v[:3]) for v in layout["blocks"])
    if lo[1] < 61 or hi[1] > 319:
        raise ValueError(
            "the exhibition needs the Java flat platform at Y=58 and a chip at or above Y=61"
        )
    stage = _Stage(lo, hi)
    deck = min(59, lo[1] - 3)
    mid = (lo[0] + hi[0]) // 2
    legend = _legend(layout)
    ins, outs = (_terminal_rows(layout, k) for k in ("inputs", "outputs"))
    extent = max(11, 6 + len(legend), 8 + math.ceil(len(_split(layout["top"])) / 2))
    has_pads = bool(layout.get("pads"))
    margin = 8 if has_pads else 5
    left = min(lo[0] - margin, mid - extent)
    right = max(hi[0] + margin, mid + extent)
    back = lo[2] - margin
    front = hi[2] + margin
    length = 17 if has_pads else max(17, math.ceil(max(len(ins), len(outs)) / 2) + 7)
    if front - back < length:
        pad = length - (front - back)
        back -= pad // 2
        front += pad - pad // 2
    box = left, back, right, front
    _plate(stage, box, deck)
    if layout.get("chip_outline") == 1:
        _outline(stage, layout, deck)
    signrows = _front(stage, layout, box, mid, legend)
    if has_pads:
        records = _actual_pads(stage, layout)
        inputs = [r for r in records if r["kind"] != "output"]
        outputs = [r for r in records if r["kind"] == "output"]
        pads = []
    else:
        inputs = _terminal_strip(stage, ins, box, -1)
        outputs = _terminal_strip(stage, outs, box, 1)
        pads = _markers(stage, layout, [*inputs, *outputs], deck)
    rule = _ruler(stage, layout, box)
    spawn = [mid, 59, front + 10]
    if layout.get("operator_panel"):
        pins = [rec["pin"] for rec in records]
        x0, x1 = min(v[0] for v in pins) - 3, max(v[0] for v in pins) + 3
        z = lo[2]
        height = min(v[1] for v in pins) - 2
        upgraded=layout.get("console_version") in (2,3)
        depth=max(15, min(44, 7+(x1-x0)//2)) if upgraded else 15
        for x in range(x0, x1 + 1):
            for d in range(3,depth+1):
                loc = x, height, z - d
                if loc in stage.cells or loc in stage.signs:
                    continue
                trim = x in (x0, x1) or d == depth
                stage.put(*loc, LIGHT if trim and (x + d) % 6 == 0 else IVORY if trim else CERAMIC)
        # Side supports and the start of a short access path join the
        # working deck to the package. Keep the lamp sight line empty.
        for x in (x0, x1):
            for d in (4, depth-1):
                for h in range(59, height):
                    stage.put(x, h, z - d, EDGE)
        spawn = [(x0+x1)//2, height+1, z-(depth-2 if upgraded else 11)]
    for dy in (0, 1):
        p = _add(spawn, (0, dy, 0))
        if p in stage.cells or p in stage.signs:
            raise ValueError("obstructed spawn")
    views = _views(stage, layout, box, spawn, rule)
    if has_pads:
        _pad_views(views, records)
    if layout.get("operator_panel"):
        x,y,z = spawn
        views["spawn"] = views["console"] = _look(
            (x+0.5, y+1.62, z+0.5), (x+0.5, y+(5.6 if upgraded else 3.6), lo[2])
        )
    commands = stage.emit()
    totals = Counter(
        b.split("[")[0] for d in (stage.cells, stage.signs) for b in d.values()
    )
    low, high = _bounds((*stage.cells, *stage.signs))
    return {
        "commands": commands,
        "spawn": spawn,
        "yaw": views["spawn"][3],
        "pitch": views["spawn"][4],
        "views": views,
        "box": [list(low), list(high)],
        "deck_y": deck,
        "stats": {
            "blocks": sum(totals.values()),
            "footprint": len({(x, z) for x, y, z in (*stage.cells, *stage.signs)}),
            "materials": dict(totals),
            "signs": len(stage.signs),
            "commands": len(commands),
            "clearance": min(
                _distance(p, lo, hi) - 1 for p in (*stage.cells, *stage.signs)
            ),
        },
        "terminals": {"inputs": inputs, "outputs": outputs},
        "annotations": stage.annotations,
        "markers": pads,
        "legend": [list(item) for item in legend],
        "title": signrows,
    }


def _stored_labels(world, positions):
    """Read the sign entities themselves. A sign block can exist with blank text."""
    from .anvil import _chunk, _files

    keys = defaultdict(set)
    for x, _, z in positions:
        keys[x // 512, z // 512].add((x // 16, z // 16))
    with _files(world) as open_file:
        for (rx, rz), chunks in keys.items():
            with open_file(f"r.{rx}.{rz}.mca") as fp:
                header = fp.read(8192)
                for cx, cz in sorted(chunks):
                    chunk = _chunk(fp, header, cx, cz, open_file)
                    for tag in chunk.get("block_entities", []):
                        if str(tag["id"]).removeprefix("minecraft:") == "sign":
                            yield tuple(int(tag[k]) for k in ("x", "y", "z")), tag


def _message(tag):
    component = tag.get("messages", [])
    return [
        str(v.get("text", v.get("", ""))) if isinstance(v, dict) else str(v)
        for v in component
    ]


def audit(world, scene):
    """Check geometry and sign text in a closed save/ZIP, separately from LVS."""
    import nbtlib

    from .anvil import _parse, read_blocks

    blocks = read_blocks(world, *scene["box"], margin=0)
    seen = set()
    labels = {}
    differences = []
    for cmd in scene["commands"]:
        prefix, state = cmd.split(" minecraft:", 1)
        fields = prefix.split()
        op = fields[0]
        if op not in ("setblock", "fill") or len(fields) != (
            4 if op == "setblock" else 7
        ):
            raise ValueError(f"invalid showcase instruction {cmd!r}")
        lo = tuple(map(int, fields[1:4]))
        hi = lo if op == "setblock" else tuple(map(int, fields[4:]))
        design, _, tag = state.partition("{")
        name, attrs = _parse(design)
        if tag:
            if not name.endswith("_sign") or op != "setblock":
                raise ValueError(f"unexpected NBT at {lo}")
            labels[lo] = nbtlib.parse_nbt("{" + tag)
        for pt in product(*(range(a, b + 1) for a, b in zip(lo, hi))):
            if pt in seen:
                raise ValueError(f"overlapping exhibition commands at {pt}")
            seen.add(pt)
            actual = blocks.get(pt, "air")
            material, properties = _parse(actual)
            if name.endswith("_slab") and material == name:
                properties = {"type": "bottom", **properties}
            if material != name or any(
                properties.get(k) != v for k, v in attrs.items()
            ):
                differences.append(
                    {"pos": list(pt), "expected": design, "actual": actual}
                )
    entities = dict(_stored_labels(world, labels))
    for pt, wanted in labels.items():
        got = entities.get(pt, {})
        if bool(got.get("is_waxed")) != bool(wanted.get("is_waxed")):
            differences.append(
                {
                    "pos": list(pt),
                    "field": "is_waxed",
                    "actual": bool(got.get("is_waxed")),
                }
            )
        for side in ("front_text", "back_text"):
            if side not in wanted:
                continue
            a, b = wanted[side], got.get(side, {})
            if (
                _message(a) != _message(b)
                or bool(a.get("has_glowing_text")) != bool(b.get("has_glowing_text"))
                or str(a.get("color", "black")) != str(b.get("color", "black"))
            ):
                differences.append(
                    {
                        "pos": list(pt),
                        "field": side,
                        "expected": _message(a),
                        "actual": _message(b),
                        "colors": [str(t.get("color","black")) for t in (a,b)],
                        "glow": [bool(t.get("has_glowing_text")) for t in (a,b)],
                    }
                )
    if len(seen) != scene["stats"]["blocks"] or len(labels) != scene["stats"]["signs"]:
        raise ValueError("exhibition block/sign count mismatch")
    return {
        "status": "FAIL" if differences else "PASS",
        "blocks_checked": len(seen),
        "signs_checked": len(labels),
        "differences": differences,
    }
