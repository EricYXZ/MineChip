"""A compact operator deck with a clear sight line to the entire physical display."""

from collections import Counter
from .pixel_panel import SIZES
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
    large = sum(p["kind"] == "output" for p in pads) in (128, 256)
    return low[0] - 6, high[0] + 6, low[2] - (35 if large else 22), low[2] - 2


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
    size = layout.get("lamp_panel")
    if size is None:
        # Legacy direct callers only supplied the pads and oscillator.
        size = next((name for name, (w, h) in SIZES.items() if w * h == len(lamps)), None)
    if size not in SIZES:
        raise ValueError("operator deck requires a supported lamp panel")
    width, height = SIZES[size]
    expected = {(lx + 2 * col, ly + 2 * row, z) for col in range(width) for row in range(height)}
    if len(lamps) != width * height or set(map(tuple, lamps)) != expected:
        raise ValueError("operator deck requires one complete, planar lamp matrix")
    large = height == 16
    square = width == height
    is_game = layout["top"] in (
        "serv_falling",
        "serv_falling_compact",
        "serv_well8",
        "vex_well8",
        "vex_rom8",
        "vex_flash8",
    )
    snake = layout["top"] == "vex_snake"
    pico = layout["top"] == "pico_board" and size == "4x6"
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
    helpers = {
        "reset": ["RESET", "同步复位", "写入时开", "运行时关"],
        "prog": ["WRITE", "改写指令", "与复位同开", "写完关闭"],
        "slot[0]": ["S0 · 1", "行选择", "0 上  1 下", "低位"],
        "slot[1]": ["S1 · 2", "拼块选择", "0 A  1 B", "高位"],
    }
    if large and is_game:
        helpers["prog"] = ["WRITE", "复位时编程", "运行时镜像", "选择 S0/S1"]
        helpers["slot[0]"] = ["S0 · 1", "编程选行", "0 上  1 下", "镜像 A"]
        helpers["slot[1]"] = ["S1 · 2", "编程选井", "0 A  1 B", "镜像 B"]
    for i in range(4):
        helpers[f"nibble[{i}]"] = [f"D{i} · {1 << i}", f"第 {i + 1} 列", "1 亮  0 暗", "从左往右"]
    if pico:
        helpers.update({
            "reset": ["RESET", "同步复位", "保持一拍", "保留 RAM"],
            "prog": ["WRITE", "复位时写入", "每拍四位", "关闭归零地址"],
            "boot_ram": ["BOOT", "复位时选择", "开  RAM", "关  ROM"],
            "stall": ["STALL", "等待访存", "开启时暂停", "总线应答"],
        })
        for i in range(4):
            helpers[f"nibble[{i}]"] = [f"D{i} · {1 << i}", "四位输入", "低位组先写", "8 拍一字"]
    if snake:
        helpers.update(
            {
                "reset": ["RESET", "重新开局", "保持一拍", "随后关掉"],
                "pause": ["PAUSE", "暂停移动", "开为暂停", "关为继续"],
                "up": ["UP", "向上", "一次只开", "一个方向"],
                "right": ["RIGHT", "向右", "转向后", "可以关闭"],
                "down": ["DOWN", "向下", "禁止直接", "掉头"],
                "left": ["LEFT", "向左", "停钟等待", "信号稳定"],
                "wrap": ["WRAP", "穿墙模式", "开局前选", "关闭会撞墙"],
                "seed": ["SEED", "食物序列", "开局前选", "两种起点"],
            }
        )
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
                mat = AUX if name in ("reset", "prog") else Z if name.startswith("slot") else X
                lines = helpers.get(name, [name[:12], "输入", "", ""])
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
    text = [
        "MINECHIP",
        "贪吃蛇" if snake else "余烬井" if is_game else "灯阵",
        "SNAKE" if snake else "EMBER WELL" if is_game else "LAMP PANEL",
        f"{width} × {height}",
    ]
    signs = [
        (center + 3, text),
        (
            center,
            [
                "VexRiscv"
                if layout["top"] in ("vex_well8", "vex_rom8", "vex_flash8")
                else "RV32I · SERV"
                if is_game
                else "MINECHIP",
                "原版红石",
                "板钟周期",
                str(layout["oscillator"]["period_gt"]) + " GT",
            ],
        ),
        (center - 3, ["编程步骤", "停钟后设值", "单步开再关", "等信号稳定"]),
    ]
    if snake:
        offset, outer = (6, 12) if square else (3, 7)
        signs = [
            (center + outer, ["SNAKE", "贪吃蛇", f"{width} × {height}", "红石灯阵"]),
            (
                center + offset,
                [
                    "VexRiscv",
                    "原版红石",
                    "板钟周期",
                    str(layout["oscillator"]["period_gt"]) + " GT",
                ],
            ),
            (center, ["先开 RUN", "初始长度 3", "吃果加长", "长度达32胜"]),
            (center - offset, ["操作说明", "方向选一个", "关闭将直行", "禁止反向"]),
            (center - outer, ["重新开局", "RESET 打开", "保持一拍", "再关闭"]),
        ]
    if large and is_game:
        signs += [
            (center + 7, ["左井 A", "上行 1100", "下行 1111", "落底等 B"]),
            (center - 7, ["右井 B", "上行 0011", "下行 1111", "满八格消行"]),
        ]
    if pico:
        text = ["MINECHIP", "32 位红石处理器", "PicoRV32", "4 × 6"]
        signs = [
            (center + 6, ["MINECHIP", "PicoRV32", "32 位处理器", "原版红石"]),
            (center + 3, ["全部拨杆关", "只开 RUN", "首次写灯", "第 13 拍"]),
            (center, ["首行从左起", "异常  RAM", "运行  取指", "次行取指字号"]),
            (center - 3, ["下四行", "十六位输出", "高位在左上", "低位在右下"]),
            (center - 6, ["板钟周期", f"{layout['oscillator']['period_gt']} GT", "启动示例", "00A5 → 005A"]),
        ]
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
