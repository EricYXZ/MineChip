"""Portable views for a single MineChip hard memory macro.

Coordinates remain inclusive Minecraft XYZ in the abstract. LEF carries an
east/north planar projection per vertical level. Liberty uses the nominal
wall time of a redstone tick, with no electrical or silicon characterization.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import itertools
import json
import math
import re
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

_FORMAT = "rededa/abstract-1"
_FACE = {"north": (2, 0), "south": (2, 1), "west": (0, 0), "east": (0, 1)}
_TIMES = ("read_rt", "setup_rt", "hold_rt", "period_rt", "clock_to_q_rt")
_NS_PER_RT = 100_000_000


def _check(ok, reason):
    if not ok:
        raise ValueError(reason)


def _point(p):
    _check(
        isinstance(p, (tuple, list)) and len(p) == 3 and all(type(k) is int for k in p),
        f"expected integer Minecraft XYZ, got {p!r}",
    )
    return tuple(p)


def _bounds(box):
    a, b = _point(box["low"]), _point(box["high"])
    _check(all(x <= y for x, y in zip(a, b, strict=True)), "inverted bounding box")
    return a, b


def _inside(p, bounds):
    return all(a <= v <= b for a, b, v in zip(*bounds, p, strict=True))


def _ports(m):
    w = m["width"]
    if m["kind"]=="sram_2r1w":
        return [
            ("clk",1,"input","clock"), ("we",1,"input","control"),
            ("waddr",m["address_bits"],"input","address"), ("din",w,"input","data"),
            ("raddr0",m["address_bits"],"input","address"), ("raddr1",m["address_bits"],"input","address"),
            ("dout0",w,"output","data"), ("dout1",w,"output","data"),
        ]
    if m["kind"]=="sram_1r1w":
        return [
            ("clk",1,"input","clock"), ("we",1,"input","control"),
            ("waddr",m["address_bits"],"input","address"),
            ("din",w,"input","data"), ("raddr",m["address_bits"],"input","address"),
            ("dout",w,"output","data"),
        ]
    if m["kind"] == "sram":
        return [
            ("clk", 1, "input", "clock"),
            ("we", 1, "input", "control"),
            ("addr", m["address_bits"], "input", "address"),
            ("din", w, "input", "data"),
            ("dout", w, "output", "data"),
        ]
    return [
        ("addr", m["address_bits"], "input", "address"),
        ("data", w, "output", "data"),
    ]


def _bus(name, width):
    return [name] if width == 1 else [f"{name}[{i}]" for i in range(width)]


def _material(token):
    root = token.removeprefix("minecraft:").partition("[")[0]
    _check(
        re.fullmatch("[a-z0-9_]+", root)
        and root not in {"air", "cave_air", "void_air"},
        f"invalid material name {token!r}",
    )
    return root


def _validated(out):
    m = json.loads((out / "abstract.json").read_text(encoding="utf-8-sig"))
    _check(
        m["format"] == _FORMAT and m["kind"] in ("rom", "sram","sram_1r1w","sram_2r1w"),
        "expected a single hard memory abstract",
    )
    _check(
        re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", m["name"]), "invalid macro identifier"
    )
    bounds = _bounds(m)
    size = tuple(b - a + 1 for a, b in zip(*bounds, strict=True))
    _check(
        _point(m["size"]) == size and size[1] <= 384,
        "abstract size disagrees with inclusive bounds or Java height",
    )
    for k in ("depth", "width", "address_bits"):
        _check(type(m[k]) is int and m[k] > 0, f"invalid {k}")
    _check(
        m["address_bits"] == max(1, (m["depth"] - 1).bit_length()),
        "invalid address width",
    )
    _check(
        m["width"] <= len(m["pins"]) and m["address_bits"] <= len(m["pins"]),
        "declared bus cannot fit in the pin list",
    )
    for box in [m["core"], m["die"], *m["obstructions"]]:
        _check(all(_inside(p, bounds) for p in _bounds(box)), "box outside macro")
    expected = {
        p: (direction, use)
        for bus, n, direction, use in _ports(m)
        for p in _bus(bus, n)
    }
    names = set()
    sites, sockets = set(), set()
    for pin in m["pins"]:
        k = pin["name"]
        pos = _point(pin["position"])
        socket = _point(pin["socket"])
        _check(
            k not in names and pos not in sites and socket not in sockets,
            f"duplicate pin or location {k}",
        )
        names.add(k)
        sites.add(pos)
        sockets.add(socket)
        _check(
            expected.get(k) == (pin["direction"], pin["use"]),
            f"unknown pin or wrong direction/use {k}",
        )
        _check(
            pin["face"] in _FACE and _inside(pos, bounds) and _inside(socket, bounds),
            f"bad pin position or facing {k}",
        )
        axis, side = _FACE[pin["face"]]
        _check(
            pos[axis] == bounds[side][axis], f"pin {k} must lie on the declared face"
        )
    _check(
        names == expected.keys(),
        f"incomplete pin set, missing {sorted(expected.keys() - names)}",
    )
    for field in _TIMES if m["kind"] != "rom" else _TIMES[:1]:
        v = m["timing"][field]
        _check(
            type(v) in (int, float)
            and math.isfinite(v)
            and v >= 0
            and (field != "period_rt" or v > 0),
            f"invalid {field}",
        )
    counts = Counter()
    for item, count in m["materials"].items():
        material = _material(item)
        _check(type(count) is int and count >= 0, f"invalid quantity for {item}")
        if count:
            counts[material] += count
    _check(0 < sum(counts.values()) <= math.prod(size), "unphysical material total")
    for field, value in (
        ("blocks", sum(counts.values())),
        ("volume", math.prod(size)),
        ("area", size[0] * size[2]),
    ):
        if field in m:
            _check(m[field] == value, f"incorrect abstract {field}")
    blocks = {}
    layout = out / "layout.json"
    if layout.is_file():
        raw = json.loads(layout.read_text(encoding="utf-8-sig"))
        for x, y, z, token, *_ in raw["blocks"]:
            p = _point((x, y, z))
            _check(
                _inside(p, bounds) and p not in blocks,
                f"invalid or duplicate placed voxel {p}",
            )
            blocks[p] = _material(token)
        _check(
            Counter(blocks.values()) == counts,
            "abstract and layout material counts differ",
        )
        from ..lvs import conductor

        for p in sockets:
            _check(
                conductor(blocks.get(p, "air")), f"missing conductive pin socket at {p}"
            )
    return m, counts, blocks


def _fmt(value):
    s = format(Decimal(str(value)), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _ns(rt):
    decimal = Decimal(str(rt)) * _NS_PER_RT
    return _fmt(decimal) if decimal % 1 else f"{decimal:.1f}"


def _brand(m):
    return 'MineChip' if m.get('brand')=='MineChip' else 'RedstoneEDA'


def _verilog(m):
    def port(bus, n, direction, _):
        width = f"[{n - 1}:0] " if n > 1 else ""
        return f"    {direction} wire {width}{bus}"

    pins = ",\n".join(port(*p) for p in _ports(m))
    return (
        f"// {_brand(m)} {m['kind'].upper()} {m['depth']} x {m['width']}. Interface only.\n"
        f"(* blackbox *) module {m['name']} (\n{pins}\n);\nendmodule\n"
    )


def _liberty(m):
    name, tm = m["name"], m["timing"]
    mem = m["kind"] != "rom"
    lines = [
        f"/* {_brand(m)}. Discrete event model for Minecraft at nominal 20 GT/s.",
        "   1 RT = 2 GT = 0.1 s = 100000000 ns. Ideal step transitions.",
        "   No load, voltage, process corner or CMOS characterization is implied. */",
        f"library (rededa_{name}) {{",
        '  time_unit : "1ns";',
        "  delay_model : table_lookup;",
        '  bus_naming_style : "%s[%d]";',
    ]
    for edge in ("rise", "fall"):
        for target, percent in (
            ("input_threshold", 50),
            ("output_threshold", 50),
            ("slew_lower_threshold", 20),
            ("slew_upper_threshold", 80),
        ):
            lines.append(f"  {target}_pct_{edge} : {percent}.0;")
    for width in sorted({n for _, n, _, _ in _ports(m) if n > 1}):
        lines.extend(
            [
                f"  type (bits_{width}) {{",
                "    base_type : array;",
                "    data_type : bit;",
                f"    bit_width : {width};",
                f"    bit_from : {width - 1};",
                "    bit_to : 0;",
                "    downto : true;",
                "  }",
            ]
        )
    lines.extend(
        [
            f"  cell ({name}) {{",
            "    dont_use : true;",
            "    /* area is a count of projected Minecraft block squares. */",
            f"    area : {m['size'][0] * m['size'][2]}.0;",
        ]
    )

    def arc(indent, source, kind, key, condition=None):
        ns = _ns(tm[key])
        lines.extend(
            [
                f"{indent}timing () {{",
                f'{indent}  related_pin : "{source}";',
                f"{indent}  timing_type : {kind};",
                f"{indent}  /* {key} = {_fmt(tm[key])} RT */",
            ]
        )
        if condition:
            lines.append(f'{indent}  when : "{condition}";')
        if kind in ("setup_rising", "hold_rising", "minimum_period"):
            for transition in (
                ("rise",) if kind == "minimum_period" else ("rise", "fall")
            ):
                lines.append(
                    f'{indent}  {transition}_constraint (scalar) {{ values ("{ns}"); }}'
                )
        else:
            lines.append(f"{indent}  timing_sense : non_unate;")
            for transition in ("rise", "fall"):
                lines.extend(
                    [
                        f'{indent}  cell_{transition} (scalar) {{ values ("{ns}"); }}',
                        f'{indent}  {transition}_transition (scalar) {{ values ("0.0"); }}',
                    ]
                )
        lines.append(indent + "}")

    for bus, n, direction, use in _ports(m):
        indent = "    "
        if n > 1:
            lines.extend(
                [
                    f"    bus ({bus}) {{",
                    f"      bus_type : bits_{n};",
                    f"      direction : {direction};",
                ]
            )
            indent += "  "
        for pname in _bus(bus, n):
            lines.extend(
                [f'{indent}pin ("{pname}") {{', f"{indent}  direction : {direction};"]
            )
            if use == "clock":
                lines.append(f"{indent}  clock : true;")
                arc(indent + "  ", "clk", "minimum_period", "period_rt")
            elif direction == "input" and mem and not bus.startswith("raddr"):
                condition = None if bus == "we" else "we"
                arc(indent + "  ", "clk", "setup_rising", "setup_rt", condition)
                arc(indent + "  ", "clk", "hold_rising", "hold_rt", condition)
            elif direction == "output":
                source={"sram_1r1w":"raddr","sram_2r1w":"raddr"+bus[-1]}.get(m["kind"],"addr")
                for address in _bus(source, m["address_bits"]):
                    arc(indent + "  ", address, "combinational", "read_rt")
                if mem:
                    arc(indent + "  ", "clk", "rising_edge", "clock_to_q_rt", "we")
            lines.append(indent + "}")
        if n > 1:
            lines.append("    }")
    return "\n".join([*lines, "  }", "}", ""])


def _stripes(rects, holes):
    """Union of half-open rectangles minus exposed sockets, no voxel expansion."""
    cuts = sorted({v for rect in [*rects, *holes] for v in (rect[0], rect[2])})
    runs = {}
    for x, x1 in itertools.pairwise(cuts):
        changes = Counter()
        for blocks, delta in ((rects, 1), (holes, -len(rects) - 1)):
            for left, low, right, high in blocks:
                if left <= x < right:
                    changes[low] += delta
                    changes[high] -= delta
        level = 0
        spans = set()
        for z, count in sorted(changes.items()):
            if level <= 0 < level + count:
                start = z
            if level > 0 >= level + count:
                spans.add((start, z))
            level += count
        for key in sorted(runs.keys() - spans):
            yield runs.pop(key), key[0], x, key[1]
        for key in sorted(spans):
            runs.setdefault(key, x)
    for (low, high), x in sorted(runs.items()):
        yield x, low, cuts[-1], high


def _lef(m):
    name = m["name"]
    sx, sy, sz = m["size"]
    x0, y0, _ = m["low"]
    z1 = m["high"][2]

    def rect(a, b):
        return (a[0] - x0, z1 - b[2], b[0] - x0 + 1, z1 - a[2] + 1)

    def text(values):
        return " ".join(map(str, values))

    lines = [
        "# Minecraft projection only. One LEF display unit represents one block.",
        "# Local X = east, local Y = north. MCYk means Minecraft Y = low_y + k.",
        "# Layer directions are exchange placeholders, not electrical design rules.",
        f"# Original MC bounds: {text(m['low'])} to {text(m['high'])}, inclusive.",
        "VERSION 5.8 ;",
        'BUSBITCHARS "[]" ;',
        'DIVIDERCHAR "/" ;',
        "UNITS",
        "  DATABASE MICRONS 1000 ;",
        "END UNITS",
    ]
    for layer in range(sy):
        lines.extend(
            [
                f"LAYER MCY{layer}",
                "  TYPE ROUTING ;",
                "  DIRECTION "
                + ("HORIZONTAL" if layer % 2 == 0 else "VERTICAL")
                + " ;",
                "  PITCH 1 ;",
                "  WIDTH 1 ;",
                "  SPACING 0 ;",
                f"END MCY{layer}",
            ]
        )
    lines.extend(
        [f"MACRO {name}", "  CLASS BLOCK ;", "  ORIGIN 0 0 ;", f"  SIZE {sx} BY {sz} ;"]
    )
    placement = m.get("placement", {})
    if "MY" in placement.get("orientations", []):
        lines.append("  SYMMETRY Y ;")
    if "halo" in placement:
        halo = placement["halo"]
        _check(type(halo) is int and halo >= 0, "invalid placement halo")
        lines.append(f"  # Minecraft placement halo = {halo} blocks outside SIZE.")
    holes = defaultdict(list)
    for p in m["pins"]:
        a = p["position"]
        r = rect(a, a)
        k = a[1] - y0
        holes[k].append(r)
        lines.extend(
            [
                f"  PIN {p['name']}",
                f"    # XYZ {text(a)} / socket {text(p['socket'])} / {p['face']}",
                f"    DIRECTION {p['direction'].upper()} ;",
                "    USE " + ("CLOCK" if p["use"] == "clock" else "SIGNAL") + " ;",
                "    PORT",
                f"      LAYER MCY{k} ;",
                f"      RECT {text(r)} ;",
                "    END",
                f"  END {p['name']}",
            ]
        )
    occupied = defaultdict(list)
    for ob in m["obstructions"]:
        a, b = _bounds(ob)
        for k in range(a[1] - y0, b[1] - y0 + 1):
            occupied[k].append(rect(a, b))
    obs = []
    for k, rs in sorted(occupied.items()):
        rectangles = list(_stripes(rs, holes[k]))
        if rectangles:
            obs.append(f"    LAYER MCY{k} ;")
            obs.extend(f"      RECT {text(r)} ;" for r in rectangles)
    if obs:
        lines.extend(["  OBS", *obs, "  END"])
    return "\n".join([*lines, f"END {name}", "END LIBRARY", ""])


def _bom(counts):
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(("material", "count", "share_percent"))
    total = sum(counts.values())
    for item, n in sorted(counts.items(), key=lambda row: (-row[1], row[0])):
        writer.writerow((item, n, f"{100 * n / total:.4f}"))
    return buf.getvalue()


_PIN_COLORS = {
    "address": "#4074c5",
    "clock": "#d15444",
    "control": "#924f9d",
    "input": "#087d6a",
    "output": "#b46b0f",
}


def _pin_color(use, direction):
    return _PIN_COLORS[direction if use == "data" else use]


def _color(material):
    if "torch" in material:
        return "#f3ac57"
    if "repeater" in material or "comparator" in material:
        return "#e8ebe5"
    for token, hue in (
        ("cyan", "#269ca0"),
        ("blue", "#437ac3"),
        ("lime", "#92c46b"),
        ("red_", "#cd5e4b"),
        ("yellow", "#ebbf51"),
        ("magenta", "#b879ba"),
        ("orange", "#de8647"),
        ("glass", "#628b99"),
    ):
        if token in material:
            return hue
    return "#869397"


def _pixels(blocks, low, axis):
    """Topmost XZ and easternmost YZ surfaces as horizontal runs."""
    image = {}
    for p, material in blocks.items():
        key = p[2] - low[2], p[axis] - low[axis]
        d = p[1 - axis]
        if key not in image or d > image[key][0]:
            image[key] = d, _color(material)
    paths = defaultdict(list)
    for (z, x), (_, color) in sorted(image.items()):
        spans = paths[color]
        if spans and spans[-1][0] == z and spans[-1][2] == x:
            spans[-1][2] += 1
        else:
            spans.append([z, x, x + 1])
    for color, rows in sorted(paths.items()):
        yield color, "".join(f"M{a} {z}H{b}v1H{a}Z" for z, a, b in rows)


def _svg(m, counts, blocks):
    """Dimensioned orthographic plate. Side view shares the same Z and scale."""
    name = m["name"]
    sx, sy, sz = m["size"]
    low = m["low"]
    ink = "#142e3b"
    mute = "#506671"
    line = "#a8b7b8"
    paper = "#f7f8f4"
    W, H = 1440, 1060
    fmt = lambda v: _fmt(round(v, 3))
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-labelledby="title desc">',
        f'<title id="title">{name} | {sx} x {sy} x {sz} MC blocks</title>',
        f'<desc id="desc">Minecraft {m["kind"].upper()} macro, {m["depth"]} words of {m["width"]} bits. North is up. Left is XZ. Right is YZ. Pin coordinates in the titles are absolute.</desc>',
        '<style>text{font-family:Arial,"DejaVu Sans",sans-serif} .mono{font-family:Consolas,"DejaVu Sans Mono",monospace;font-variant-numeric:tabular-nums} .cap{font-weight:700;letter-spacing:1.8px}</style>',
        f'<rect width="{W}" height="{H}" fill="{paper}"/>',
    ]
    add = parts.append

    def rect(x, y, w, h, fill, extra=""):
        add(
            f'<rect x="{fmt(x)}" y="{fmt(y)}" width="{fmt(w)}" height="{fmt(h)}" fill="{fill}" {extra}/>'
        )

    def text(x, y, label, size=15, color=ink, anchor="start", cls="", angle=0):
        at = f' transform="rotate({angle} {fmt(x)} {fmt(y)})"' if angle else ""
        add(
            f'<text x="{fmt(x)}" y="{fmt(y)}" text-anchor="{anchor}" fill="{color}" font-size="{size}" class="{cls}"{at}>{html.escape(str(label))}</text>'
        )

    def path(d, color=line, width=1, extra=""):
        add(
            f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}" {extra}/>'
        )

    def rule(y, x=1040, x1=1392):
        path(f"M{x} {y}H{x1}")

    def dimension(x, x1, y, label):
        path(
            f"M{fmt(x)} {y}H{fmt(x1)}M{fmt(x - 4)} {y + 5}l8 -10M{fmt(x1 - 4)} {y + 5}l8 -10",
            mute,
        )
        text((x + x1) / 2, y + 25, label, 16, ink, "middle", "mono")

    rect(0, 0, W, 8, ink)
    for i, c in enumerate(("#269ca0", "#427bc5", "#cd5e4b")):
        rect(48 + 13 * i, 34, 10, 17, c)
    text(98, 49, "MINECHIP" if _brand(m) == "MineChip" else "REDSTONE EDA", 15, ink, cls="cap")
    title = name if len(name) <= 50 else name[:46] + "..."
    text(46, 105, title, min(44, round(1440 / max(len(title), 1))), ink, cls="mono")
    text(1392, 49, "HARD MEMORY   /   XZ + YZ", 14, mute, "end", "cap")
    text(
        1392,
        101,
        f"{m['kind'].upper()}   {m['depth']:,} × {m['width']} BIT",
        28,
        ink,
        "end",
        "mono",
    )
    rule(130, 48)
    rule(990, 48)
    path("M1008 149V970")
    text(48, 168, "01   PLAN", 14, mute, cls="cap")
    text(986, 168, "02   HEIGHT PROFILE", 14, mute, "end", "cap")
    # Both projections are orthographic. Every marker uses the center of its block.
    scale = min(790 / (sx + sy), 548 / sz)
    x0 = 522 - (scale * (sx + sy) + 80) / 2
    z0 = 543 - sz * scale / 2
    x1 = x0 + sx * scale
    z1 = z0 + sz * scale
    profile = x1 + 80
    side = profile + sy * scale
    for axis, x, w in ((0, x0, sx), (1, profile, sy)):
        add(
            f'<g id="{"plan" if not axis else "profile"}" transform="translate({fmt(x)} {fmt(z0)}) scale({scale:.9g})">'
        )
        rect(0, 0, w, sz, "#183744")
        if blocks:
            for color, d in _pixels(blocks, low, axis):
                add(f'<path fill="{color}" d="{d}"/>')
        else:
            for box in m["obstructions"]:
                a, b = _bounds(box)
                rect(
                    a[axis] - low[axis],
                    a[2] - low[2],
                    b[axis] - a[axis] + 1,
                    b[2] - a[2] + 1,
                    "#406273",
                )
        step = max(1, math.ceil(4 / scale))
        grid = "".join(f"M{k} 0V{sz}" for k in range(step, w, step))
        grid += "".join(f"M0 {k}H{w}" for k in range(step, sz, step))
        if grid:
            path(grid, "#c2daea", 0.5 / scale, 'opacity=".26"')
        for kind, hue in (("die", "#95bfc4"), ("core", "#fff4bf")):
            a, b = _bounds(m[kind])
            rect(
                a[axis] - low[axis],
                a[2] - low[2],
                b[axis] - a[axis] + 1,
                b[2] - a[2] + 1,
                "none",
                f'stroke="{hue}" stroke-width="{1.5 / scale:.6g}" stroke-dasharray="{6 / scale:.6g} {4 / scale:.6g}"',
            )
        add("</g>")
        rect(x, z0, w * scale, sz * scale, "none", f'stroke="{ink}" stroke-width="1.4"')
        for k in (x, x + w * scale):
            path(f"M{fmt(k)} {fmt(z1 + 5)}V937", line, 1, 'stroke-dasharray="3 5"')
    # North arrow and z-dimension bracket.
    xx = x0 - 32
    path(
        f"M{fmt(x0 - 5)} {fmt(z0)}H{fmt(xx - 6)}M{fmt(x0 - 5)} {fmt(z1)}H{fmt(xx - 6)}M{fmt(xx)} {fmt(z0)}V{fmt(z1)}",
        mute,
    )
    text(xx - 12, (z0 + z1) / 2, f"Z  {sz}", 16, ink, "middle", "mono", -90)
    path("M65 251V215M59 223L65 214L71 223", ink, 2)
    text(65, 203, "N", 14, ink, "middle", "cap")
    dimension(x0, x1, 943, f"X  {sx}")
    dimension(profile, side, 943, f"Y  {sy}")
    contacts = defaultdict(list)
    for i, p in enumerate(m["pins"]):
        x, y, z = p["position"]
        hue = _pin_color(p["use"], p["direction"])
        u = x0 + (x - low[0] + 0.5) * scale
        v = z0 + (z - low[2] + 0.5) * scale
        contacts[p["face"]].append((u, v, p["name"], hue))
        add(
            f'<g id="contact_{i}"><title>{p["name"]} | {p["direction"]} | {p["face"]} | MC {x} {y} {z} | socket {" ".join(map(str, p["socket"]))}</title>'
        )
        radius = max(1.7, min(scale * 0.49, 7.5))
        for point in (u, profile + (y - low[1] + 0.5) * scale):
            rect(
                point - radius,
                v - radius,
                2 * radius,
                2 * radius,
                hue,
                'stroke="white" stroke-width=".9"',
            )
        add("</g>")
    for direction, sign, z in (("north", -1, z0), ("south", 1, z1)):
        members = sorted(contacts[direction])
        if not members:
            continue
        stride = max(1, math.ceil(len(members) / 34))
        shown = [
            p for i, p in enumerate(members) if i % stride == 0 or i == len(members) - 1
        ]
        direct = all(b[0] - a[0] >= 23 for a, b in itertools.pairwise(shown))
        a, b = shown[0][0], shown[-1][0]
        width = min(745, max(b - a, (len(shown) - 1) * 27))
        left = min(max(142, (a + b - width) / 2), 940 - width)
        for i, (u, v, label, hue) in enumerate(shown):
            tx = u if direct else left + width * i / (len(shown) - 1)
            path(
                f"M{fmt(u)} {fmt(z)}v{sign * 9}L{fmt(tx)} {fmt(z + sign * 30)}v{sign * 6}",
                hue,
                1.1,
            )
            text(
                tx,
                z + sign * 43 + 4,
                label,
                14,
                hue,
                "start" if sign < 0 else "end",
                "mono",
                -54,
            )
    # Source-derived dimensions, grouped terminals, timing and material count.
    text(1040, 168, "03   GEOMETRY", 14, mute, cls="cap")
    for j, (key, value) in enumerate(
        zip(("X   WIDTH", "Y   HEIGHT", "Z   DEPTH"), (sx, sy, sz), strict=True)
    ):
        x = 1040 + 123 * j
        text(x, 205, key, 12, mute, cls="cap")
        text(x, 245, f"{value:,}", 31, ink, cls="mono")
    rule(270)
    text(1040, 304, "04   INTERFACE", 14, mute, cls="cap")
    text(1392, 304, f"{len(m['pins'])} PINS", 14, mute, "end", "mono")
    for j, (bus, n, dr, usage) in enumerate(_ports(m)):
        y = 342 + j * 31
        rect(1040, y - 12, 11, 11, _pin_color(usage, dr))
        text(1065, y, bus + (f"[{n - 1}:0]" if n > 1 else ""), 16, ink, cls="mono")
        text(1392, y, dr.upper(), 13, mute, "end", "mono")
    rule(493)
    text(1040, 527, "05   TIMING", 14, mute, cls="cap")
    for x, unit in ((1256, "RT"), (1322, "GT"), (1392, "SEC")):
        text(x, 527, unit, 13, mute, "end", "mono")
    for j, (key, label) in enumerate(
        zip(
            _TIMES,
            ("Address read", "Setup", "Hold", "Min. period", "Clock to output"),
            strict=True,
        )
    ):
        y = 568 + j * 31
        if key != "read_rt" and m["kind"] == "rom":
            continue
        rt = Decimal(str(m["timing"][key]))
        text(1040, y, label, 16)
        for x, v in ((1256, rt), (1322, 2 * rt), (1392, rt / 10)):
            text(x, y, _fmt(v), 15, ink, "end", "mono")
    if m["kind"] == "rom":
        text(1040, 621, "Asynchronous read", 18, ink)
        text(1040, 650, "No write or clock pins", 15, mute)
    text(1040, 727, "Nominal wall time at 20 GT/s", 14, mute)
    rule(750)
    total = sum(counts.values())
    text(1040, 785, "06   MATERIALS", 14, mute, cls="cap")
    text(1392, 785, f"{total:,} BLOCKS", 14, mute, "end", "mono")
    ordered = sorted(counts.items(), key=lambda p: (-p[1], p[0]))
    top = ordered[:5]
    if len(ordered) > 5:
        top += [("other", sum(n for _, n in ordered[5:]))]
    for i, (kind, num) in enumerate(top):
        y = 820 + i * 27
        rect(1040, y - 11, 10, 10, _color(kind), f'stroke="{line}" stroke-width=".7"')
        text(1064, y, kind.replace("_", " "), 14)
        text(1392, y, f"{num:,}", 15, ink, "end", "mono")
    bounds = "   /   ".join(" ".join(map(str, p)) for p in (low, m["high"]))
    text(48, 1027, f"MC   {bounds}", 15, ink, cls="mono")
    text(
        1392,
        1027,
        ("PLACED VOXELS" if blocks else "ABSTRACT ONLY")
        + "   ·   BLOCK UNITS   ·   NO CMOS MODEL",
        12,
        mute,
        "end",
        "cap",
    )
    return "\n".join([*parts, "</svg>", ""])


def render(out: Path) -> dict:
    """Emit all five synchronized interface views from abstract.json."""
    out = Path(out)
    try:
        model, counts, blocks = _validated(out)
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError) as exc:
        raise ValueError(f"invalid macro abstract: {exc}") from exc
    name = model["name"]
    views = {
        name + ".lef": _lef(model),
        name + ".lib": _liberty(model),
        name + ".blackbox.v": _verilog(model),
        name + ".svg": _svg(model, counts, blocks),
        "bom.csv": _bom(counts),
    }
    hashes = {}
    for file, text in views.items():
        data = text.encode("utf8")
        (out / file).write_bytes(data)
        hashes[file] = hashlib.sha256(data).hexdigest()
    return {
        "name": name,
        "kind": model["kind"],
        "files": list(views),
        "sha256": hashes,
        "pins": len(model["pins"]),
        "blocks": sum(counts.values()),
        "layout_checked": bool(blocks),
        "layers": model["size"][1],
        "units": {"blocks_per_lef_unit": 1, "ns_per_rt": _NS_PER_RT, "gt_per_rt": 2},
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("directory", type=Path)
    print(json.dumps(render(cli.parse_args().directory), ensure_ascii=False, indent=2))
