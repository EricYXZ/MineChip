"""A compact operator deck with a clear sight line to the entire physical display."""

from collections import Counter
from ..export.showcase import (
    _Stage,
    _bounds,
    _distance,
    _look,
    _shot,
    CERAMIC,
    EDGE,
    IVORY,
    COPPER,
    DARK,
    LIGHT,
    ETCH,
    CLK,
    IN,
    AUX,
    X,
    Z,
)


def deck_bounds(pads):
    points = [p["contact"] for p in pads]
    low, high = _bounds(points)
    large = len({p["contact"][1] for p in pads if p["kind"] == "output"}) > 8
    return low[0] - 6, high[0] + 6, low[2] - (35 if large else 22), low[2] - 2


def archived_labels(scene, commands):
    """Recover only passive sign contents, offsets and anchor colours.

    Older signed layouts kept these in the display archive. Re-emission
    still constructs and checks every support and terminal from geometry.
    No archived command is copied into an export.
    """
    terms = scene["terminals"]
    outputs = [item["pin"][0] for item in terms["outputs"]]
    center = (min(outputs) + max(outputs)) // 2
    signs = {tuple(item["pos"]): item["lines"] for item in scene["annotations"]}
    anchors = {}
    inputs = {}
    for item in terms["inputs"]:
        x, y, z = item["sign"]
        lines = signs.pop((x, y, z))
        if item["kind"] == "input":
            inputs[item["name"]] = lines
            anchors[x, y, z + 1] = item["name"]
    colors = {}
    for cmd in commands:
        prefix, _, material = cmd.partition(" minecraft:")
        if material not in (AUX, X, Z):
            continue
        op, *args = prefix.split()
        if op not in ("setblock", "fill") or len(args) not in (3, 6):
            raise ValueError("invalid panel support command")
        lo, hi = tuple(map(int, args[:3])), tuple(map(int, args[-3:]))
        for q, name in anchors.items():
            if all(a <= b <= c for a, b, c in zip(lo, q, hi, strict=True)):
                colors[name] = material
    if set(colors) != set(inputs):
        raise ValueError("missing archived panel support")
    return dict(title=scene["title"], inputs=inputs, colors=colors,
                offsets=[x - center for x, _, _ in signs], cards=list(signs.values()))


def _stand(stage, pin):
    """Find a supported two-block opening facing the north wall lever."""
    x, y, z = pin

    def clear(height, column):
        point = (x, height, column)
        return point not in stage.cells and point not in stage.signs

    # Keep the familiar four-block approach, including under a landing.
    # A high stair can put the lever out of reach. In that case, use the
    # nearer ledge on the same centreline rather than changing the platform.
    for gap in (4, 3, 2):
        column = z - gap
        levels = sorted(
            h + 1
            for (a, h, b), block in stage.cells.items()
            if a == x and b == column and not block.partition("[")[0].endswith(("_sign", "_slab"))
        )
        for feet in levels:
            if not (clear(feet, column) and clear(feet + 1, column)):
                continue
            # Standing eye at the block centre, aiming at the lever base
            # three quarters of the way into the block on the north wall.
            if (gap + 0.25) ** 2 + (feet + 1.62 - (y + 0.5)) ** 2 > 4.5**2:
                continue
            low, high = sorted((feet + 1, y))
            if all(clear(h, d) for d in range(column + 1, z) for h in range(low, high + 1)):
                return [x, feet, column]
    raise ValueError(f"no clear standing position in front of lever {pin}")


def design(layout):
    lo, hi = _bounds(tuple(row[:3]) for row in layout["blocks"])
    stage = _Stage(lo, hi)
    pads = layout["pads"]
    lamps = [p["contact"] for p in pads if p["kind"] == "output"]
    (lx, ly, z), (rx, ry, _) = _bounds(lamps)
    center = (lx + rx) // 2
    # Derive the panel from actual, populated pin rows. A declared shape is
    # an additional assertion, never an instruction to adjust the geometry.
    width = len({p[0] for p in lamps})
    height = len({p[1] for p in lamps})
    expected = {(lx + 2 * col, ly + 2 * row, z) for col in range(width) for row in range(height)}
    if (len(lamps) != width * height or set(map(tuple, lamps)) != expected
            or layout.get("lamp_panel") not in (None, f"{width}x{height}")):
        raise ValueError("operator deck requires one complete, planar lamp matrix")
    large = height > 8
    labels = layout.get("panel_labels", {})
    left, right, back, front = deck_bounds(pads)
    deck = min(p["contact"][1] for p in pads) - 2
    # A small deck, leaving the rest of the machine and its clocks visible.
    for x in range(left, right + 1):
        for d in range(back, front + 1):
            trim = x in (left, right) or d in (back, front)
            seam = x in (left + 1, right - 1) or d == back + 1
            mat = EDGE if trim else ETCH if seam else CERAMIC
            if trim and (x + d) % 5 == 0:
                mat = LIGHT
            elif d in (front - 4, back + 4):
                mat = COPPER if abs(x - center) <= 3 else DARK
            elif abs(x - center) == 4 and back + 1 < d < front - 4:
                mat = IVORY
            stage.put(x, deck, d, mat)
    for x in (left, right):
        for d in (back, front - 2):
            for y in range(59, deck):
                stage.put(x, y, d, EDGE)
    records = []
    helpers = labels.get("inputs", {})
    for i, pad in enumerate(pads):
        x, y, pz = pad["contact"]
        kind = pad["kind"]
        name = pad["name"]
        rec = dict(
            name=name,
            kind=kind,
            pin=list(pad["contact"]),
            socket=list(pad["socket"]),
            facing="north",
            id=f"P{i:02}",
            flight=False,
        )
        if kind != "output":
            if kind in ("run", "clock"):
                h = y + 2
                mat = IN if kind == "run" else CLK
                lines = (
                    ["RUN", "板钟运行", "先关单步", "拨回停钟"]
                    if kind == "run"
                    else ["STEP", "单步时钟", "先关 RUN", "上升沿写入"]
                )
                # Stand on these steps to reach the manual clock and RUN.
                for j in range(-1, 2):
                    for k in (4, 5):
                        stage.put(x + j, y - 2, pz - k, EDGE if j else LIGHT)
            else:
                h = y - 1
                mat = labels.get("colors", {}).get(name, X)
                if mat not in (AUX, X, Z):
                    raise ValueError("invalid passive sign support")
                lines = helpers.get(name, [name[:10].upper(), "输入", f"P{i:02}", ""])
            anchor = x, h, pz - 2
            sign = x, h, pz - 3
            stage.put(*anchor, mat)
            stage.label(*sign, lines, "north", wood="warped" if kind == "input" else "dark_oak")
            rec["sign"] = list(sign)
        records.append(rec)
    if large:
        # Two independent stairways keep the middle open. Operators can
        # reach both high levers on foot and walk under the landings.
        for pad in pads:
            if pad["kind"] not in ("clock", "run"):
                continue
            x, y, pz = pad["contact"]
            side = 1 if pad["kind"] == "run" else -1
            for level in range(1, y - deck - 1):
                for distance in (4, 5):
                    step_x = x + side * (y - deck - level)
                    stage.put(step_x, deck + level, pz - distance, COPPER)
    # Thin vertical accents beyond the screen, never across a lamp.
    for side in (-1, 1):
        col = center + side * (width + 4)
        for h in range(ly - 2, ry + 3):
            mat = LIGHT if h in (ly - 2, ry + 2) else COPPER if h % 2 == ly % 2 else EDGE
            stage.put(col, h, z - 2, mat)
    text = labels.get("title", ["MINECHIP", "灯阵", "LAMP PANEL", f"{width} × {height}"])
    cards = labels.get("cards", [
        text,
        ["MINECHIP", "原版红石", "板钟周期", str(layout["oscillator"]["period_gt"]) + " GT"],
        ["操作步骤", "停钟后设值", "单步开再关", "等信号稳定"],
    ])
    # User-supplied information cards are presentational only. Keep a gap
    # on both sides of the central card, respecting the real panel width.
    if not cards or len(cards) % 2 != 1:
        raise ValueError("expected an odd number of panel cards")
    pitch = max(2, min(6, (width - 1) // max(1, len(cards) // 2)))
    offsets = labels.get("offsets", [(len(cards) // 2 - i) * pitch for i in range(len(cards))])
    if any(type(k) is not int or not left <= center + k <= right for k in offsets):
        raise ValueError("information card outside the operator deck")
    signs = [(center + offset, lines) for offset, lines in zip(offsets, cards, strict=True)]
    for x, lines in signs:
        stage.put(x, ly - 4, z - 2, EDGE)
        stage.label(x, ly - 4, z - 3, lines, "north")
    # Metadata only. Inspect the finished deck after both stairs and signs
    # have been placed. Do not change the certified commands or geometry.
    for rec in records:
        if rec["kind"] != "output":
            rec["stand"] = _stand(stage, rec["pin"])
    spawn = [center, deck + 1, back + 2]
    overview = _shot(lo, hi, (0.7, 0.65, -1))
    aim = (center + 0.5, (ly + ry) / 2 + 0.5, z)
    views = dict(
        overview=overview,
        iso=_shot(lo, hi, (-0.65, 0.7, -1)),
        top=_shot(lo, hi, (0, 1, 0.01)),
        outputs=_look((center + 0.5, aim[1], z - 14.5), aim),
        pins=_look((center + 0.5, deck + 4.6, z - 13), (center + 0.5, deck + 3, z)),
        console=_look((center + 0.5, deck + 10, z - 23), (center + 0.5, deck + 12, z)),
        spawn=_look((center + 0.5, deck + 2.62, back + 2.5), (center + 0.5, deck + 11, z)),
    )
    if large:
        views.update(
            outputs=_look((center + 0.5, aim[1], z - 28.0), aim),
            console=_look((center + 0.5, deck + 18.5, z - 39), (center + 0.5, deck + 23, z)),
            spawn=_look((center + 0.5, deck + 2.62, back + 2.5), (center + 0.5, deck + 19, z)),
        )
    commands = stage.emit()
    totals = Counter(b.split("[")[0] for d in (stage.cells, stage.signs) for b in d.values())
    bounds = _bounds((*stage.cells, *stage.signs))
    return dict(
        commands=commands,
        spawn=spawn,
        yaw=views["spawn"][3],
        pitch=views["spawn"][4],
        views=views,
        box=[list(q) for q in bounds],
        deck_y=deck,
        stats=dict(
            blocks=sum(totals.values()),
            footprint=len({(x, z) for x, y, z in (*stage.cells, *stage.signs)}),
            materials=dict(totals),
            signs=len(stage.signs),
            commands=len(commands),
            clearance=min(_distance(p, lo, hi) - 1 for p in (*stage.cells, *stage.signs)),
        ),
        terminals=dict(
            inputs=[r for r in records if r["kind"] != "output"],
            outputs=[r for r in records if r["kind"] == "output"],
        ),
        annotations=stage.annotations,
        markers=records,
        legend=[],
        title=text,
    )
