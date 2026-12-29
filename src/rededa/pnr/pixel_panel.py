"""Static, powder-free lamp matrices for registered display words.

The small panel uses twelve banks. For the sixteen-row panels, one
register column serves each visible column. Neighbouring screen rows
share two independent northbound lanes with staggered bends. No scan
clock, sticky display state or per-tick software refresh.
"""

from ..clocktree import NORTH, pad, straight
from .layout import LAMP, TORCH
from .breakout import lift, replace


SIZES = {"4x6": (4, 6), "8x16": (8, 16), "16x16": (16, 16)}
DEEP = ("8x16", "16x16")


def north_edge(panel):
    """Keep the old console positions and minimize the new square escape.

    At 16 columns the last odd row bends at -34. A single isolated
    repeater at -35 drives the lamp at -36. The adjacent even row bends
    three blocks earlier, leaving enough room for its polarity torch.
    """
    return {"4x6": -18, "8x16": -28, "16x16": -36}[panel]


def bank_order(c, names, nc, panel="4x6"):
    if panel in DEEP:
        width, rows = SIZES[panel]
        total = width * rows
        # Each column carries an entire vertical slice of the display.
        # Within each pair, the nearer row takes the shorter turn off Q.
        states = {v: k for k, v in c.state.items()}
        bits = list(c.outputs.values())
        if len(bits) != total or len(set(bits)) != total or not set(bits) <= states.keys():
            raise ValueError(
                f"{panel} panel requires {total} unique direct register outputs in row-major order"
            )
        start = (nc - width) // 2
        if nc < width or len(names) < nc * (rows - 1) + start + width:
            raise ValueError(f"{panel} panel needs {rows} rows of {width} register columns")
        if len(names) != len(c.state) or set(names) != c.state.keys():
            raise ValueError("invalid register permutation")
        slots = {
            start + width - 1 - col + row * nc: states[bits[row * width + col]]
            for row in range(rows)
            for col in range(width)
        }
        if getattr(c, "program", None):
            if len(c.program["address"]) != 6 or not set(c.program["address"]) <= c.state.keys():
                raise ValueError("expected six physical instruction address registers")
            for i, name in enumerate(c.program["address"]):
                index = i * nc + nc - 1
                if index in slots or name in slots.values() or index >= len(names):
                    raise ValueError("no independent column available for the instruction address")
                slots[index] = name
        occupied = set(slots.values())
        rest = iter(n for n in names if n not in occupied)
        return [slots[i] if i in slots else next(rest) for i in range(len(names))]
    if panel != "4x6":
        raise ValueError("unknown panel geometry")
    if nc < 12 or len(names) < 2 * nc:
        raise ValueError("4x6 panel needs two complete rows of at least 12 register columns")
    states = {v: k for k, v in c.state.items()}
    bits = list(c.outputs.values())
    if len(set(bits)) != 24 or len(bits) != 24 or not set(bits) <= states.keys():
        raise ValueError("4x6 panel requires 24 unique direct register outputs in row-major order")
    # Face north. Seen from the control deck, +X points left.
    slots = {}
    left = (nc - 12) // 2
    for n in range(24):
        col = n // 6
        row = n % 6 if col < 2 else 5 - n % 6
        slots[left + n // 2 + (1 - n % 2) * nc] = states[bits[row * 4 + 3 - col]]
    occupied = set(slots.values())
    rest = iter(n for n in names if n not in occupied)
    return [slots[i] if i in slots else next(rest) for i in range(len(names))]


def switch_sites(pack, nx, nz):
    """Reserve short landing tracks under the first data layer."""
    inputs = pack.plan.c.inputs
    taken = {z // 2 for _, z in pack.sites.values()}
    lanes = [i for i in range(8, nz) if i not in taken]
    if len(lanes) < len(inputs) or len(inputs) > 8:
        raise ValueError("lamp panel requires at most eight data switches and free input rows")
    avoid = {t for x, z in pack.sites.values() for t in (x // 2, x // 2 + 1)}
    if getattr(pack, "lamp_panel", None) in DEEP:
        # The deeper receivers return through x+4. Keep power-up columns
        # clear of the extended Q and the two northbound escape lanes.
        avoid.update(x // 2 + 2 for x, _ in pack.sites.values())
    safe = [t for t in range(nx) if t not in avoid]
    selected = []
    for t in sorted(safe, key=lambda t: abs(t - nx // 2)):
        if all(abs(t - q) >= 2 for q in selected):
            selected.append(t)
        if len(selected) >= len(inputs):
            break
    if len(selected) < len(inputs):
        raise ValueError("insufficient switch terminals")
    for i, v in enumerate(inputs.values()):
        key = 0, v
        pack.fixed[key] = lanes[i]
        pack.left[key] = sorted(selected, reverse=True)[i]
    if getattr(pack.plan.c, "program", None):
        from .program_bus import reserve

        reserve(pack, nx, nz)


def attach(p):
    c = p.plan.c
    edge = p.oscillator["run"][2]
    large = p.pack.lamp_panel in DEEP
    width, height_rows = SIZES[p.pack.lamp_panel]
    level = p.base - 12 - (32 if large else 0)
    # Fan eight programming inputs into a two-block-pitch front strip.
    # Lanes nearest the centre turn last in the direction of signal flow.
    taps = [2 * p.pack.spans[0, v].launch for v in c.inputs.values()]
    compact = len(taps) == 8 and all(a - b >= 4 for a, b in zip(taps, taps[1:]))
    if compact:
        pivot = (taps[3] + taps[4]) // 2
        pivot += pivot % 2 - 1
    for i, (name, v) in enumerate(c.inputs.items()):
        x, z = 2 * p.pack.spans[0, v].launch, 2 * p.pack.coord[0, v]
        p.tag = "IN." + name
        p.role = "pad_in"
        dest = pivot + 7 - 2 * i if compact else x
        contact = dest, level, edge
        socket = dest, level, edge + 1
        start = x, level, z
        p.solid(socket, "input")
        p.put(contact, "lever[face=wall,facing=north]")
        p.solid(start, "input")
        if dest != x:
            join = -2 - 3 * min(abs(i - 3), abs(i - 4))
            near, far = (dest, level, join), (x, level, join)
            p.solid(near, "input")
            p.solid(far, "input")
            straight(p, socket, near, "input", "support_io")
            straight(p, near, far, "input", "support_io")
            straight(p, far, start, "input", "support_io")
        else:
            straight(p, socket, start, "input", "support_io")
        lift(p, start, p.base - 2, "input")
        p.put((x, p.base - 1, z), TORCH)
        p.inputs[name] = contact
        pad(p, name, "input", contact, socket, "north")
    state = {v: k for k, v in c.state.items()}
    front = min(z for _, z in p.pack.sites.values())
    lanes = []
    bits = list(c.outputs.values())
    if (
        len(bits) != width * height_rows
        or len(set(bits)) != len(bits)
        or not set(bits) <= state.keys()
    ):
        raise ValueError("display requires distinct register outputs")
    for index, (name, v) in enumerate(c.outputs.items()):
        x, y, z = p.registers[state[v]]["q"]
        near = index // width % 2 == 0 if large else z == front + 1
        tx = x - (2 if near else 4)
        lanes.append((tx, x, y, z, index, name))
    ordered = sorted(lanes)
    half = len(ordered) // 2
    center = (ordered[half - 1][0] + ordered[half][0]) // 2
    for tx, x, y, z, index, name in lanes:
        row, col = divmod(index, width)
        p.tag = "OUT." + name
        p.role = "pad_out"
        replace(p, (x, y, z), "register")
        turn = (tx, y, z)
        p.solid(turn, "register")
        straight(p, (x, y, z), turn, "register", "support_register")
        # Inner pair folds first. Taller lifts start farther from the center.
        if large:
            # Inner columns turn closest to the chip. Lower rows in
            # each pair travel past the neighbouring torch before turning.
            depth = max(width // 2 - 1 - col, col - width // 2)
            bend = -10 - 3 * (depth + row % 2)
        else:
            bend = -13 if col in (0, 3) else -10
        bottom = tx, y, bend
        p.solid(bottom, "register")
        straight(p, turn, bottom, "register", "support_register")
        if row % 2 if large else z != front + 1:
            # The outer lead may graze the neighbouring bank's copper bulb.
            # A through-diode isolates the bulb from a powered solid on that row.
            if large:
                above = bits[index - width]
                point = tx, y, p.registers[state[above]]["q"][2]
            else:
                point = tx, y, front + 1
            if p.blocks.get(point) == p.palette["register"]:
                del p.blocks[point]
                p.diode(point, NORTH, "support_register")
        steps = (1 - row % 2) if large else 6 - row
        height = y + 2 * steps
        upper = lift(p, bottom, height, "register")
        target = center + width - 1 - 2 * col
        tip = target, height, bend
        p.solid(tip, "register")
        straight(p, upper, tip, "register", "support_register")
        if steps % 2:
            tip = target, height, bend - 1
            p.wall_torch(tip, NORTH)
        lamp = target, height, edge
        p.put(lamp, LAMP)
        straight(p, tip, lamp, "register", "support_register")
        pad(p, name, "output", lamp, lamp, "north")
        p.outputs[name] = lamp
    # A flush, non-emissive surround is part of the verified package.
    # Include these solids in LVS so hidden strong power can never go unnoticed.
    p.tag = "PANEL"
    p.role = "pad_trim"
    low = min(p.outputs[name][1] for name in c.outputs)
    extent = width + 2
    reach = height_rows + 2
    for x in range(center - extent, center + extent + 1):
        for y in range(low - 3, low + height_rows * 2 + 2):
            q = x, y, edge
            if q in p.blocks:
                continue
            across = abs(x - center)
            along = abs(y - low - height_rows + 1)
            if across == extent and along == reach:
                continue
            body = "black_concrete"
            if across == extent or along == reach:
                body = "polished_deepslate"
            elif across == extent - 1 or along == reach - 1:
                body = "cyan_terracotta"
            if across == extent - 1 and along in (reach - 2, reach - 1):
                body = "yellow_terracotta"
            if along == reach - 1 and across <= 1:
                body = "orange_concrete"
            p.put(q, body)
    for pin in p.pads:
        if pin["kind"] == "output":
            continue
        x, y, z = pin["contact"]
        color = {"run": "lime_concrete", "clock": "red_concrete", "input": "cyan_concrete"}[
            pin["kind"]
        ]
        if pin["name"] in ("reset", "prog"):
            color = "orange_concrete"
        p.blocks[pin["socket"]] = color
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (-1, 1), (1, 1), (-1, -1), (1, -1)):
            q = x + dx, y + dy, z
            if q not in p.blocks:
                p.put(q, "polished_deepslate" if dy else "black_concrete")
    p.pads.sort(key=lambda t: ("input", "clock", "run", "output").index(t["kind"]))
