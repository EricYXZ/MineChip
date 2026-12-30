"""Connect two physical grids and the translated, gated memory tiles.

Only post-slave transitions enter a return column. An independent DC
ladder in the other odd/odd opening of a tile restores its upper level.
All combinational pins stay level-coded on the way to and from storage.
"""

from __future__ import annotations

from copy import copy

from . import fast_trunk, near_bank
from .clocktree import straight
from .layout import LAMP, TORCH


def _contact(p, name, socket, *, logic):
    """Install a physically isolated output diode at a gate or state contact.

    Reserve the free block immediately in front of each port too. An additional
    output must not consume it, even when the same net feeds several ports.
    """
    from .clocktree import pad

    blocked = set()
    directions = {"south": (0, 1), "north": (0, -1), "east": (1, 0), "west": (-1, 0)}
    for pin in p.pads:
        x, y, z = pin["contact"]
        dx, dz = directions[pin["facing"]]
        blocked.add((x + dx, y, z + dz))
    x, y, z = socket
    for face, (dx, dz) in directions.items():
        pin = x + dx, y, z + dz
        opening = x + 2 * dx, y, z + 2 * dz
        support = x + dx, y - 1, z + dz
        if any(q in p.blocks or q in blocked for q in (pin, opening)):
            continue
        if support in blocked or (support in p.blocks and p.blocks[support] != p.palette["gate"]):
            continue
        p.diode(pin, (dx, dz), "support_io" if logic else "support_register")
        pad(p, name, "output", pin, socket, face)
        if logic:
            p.pads[-1]["source"] = "logic"
        p.outputs[name] = pin
        return
    raise ValueError(f"no isolated output contact at {socket}")


def die_ports(p):
    """Expose registered Q taps and independently scheduled logic terminals."""
    from .breakout import lift
    from .clocktree import pad
    from .pixel_panel import _switch_pair

    c = p.plan.c
    p.switch_taps = {}
    for i, (name, node) in enumerate(c.inputs.items()):
        x, z = 2 * p.pack.spans[0, node].launch, 2 * p.pack.coord[0, node]
        p.tag, p.role = "IN." + name, "pad_in"
        base = x, p.base - 12, z
        p.solid(base, "input")
        pin, socket = _switch_pair(
            p, name, x, i, p.oscillator["run"][2], base, p.pack.switch_level
        )
        lift(p, base, p.base - 2, "input")
        p.put((x, p.base - 1, z), TORCH)
        p.inputs[name] = pin
        pad(p, name, "input", pin, socket, "north")
    states = {node: name for name, node in c.state.items()}
    for name, node in c.outputs.items():
        p.tag, p.role = "OUT." + name, "pad_out"
        if node in states:
            reg = p.registers[states[node]]
            _contact(p, name, reg.get("branch", reg.get("feedback", reg["q"])), logic=False)
        else:
            if node not in p.pins:
                raise ValueError(f"missing routed output landing for {name}")
            _contact(p, name, p.pins[node], logic=True)
    p.pads.sort(key=lambda t: ("input", "clock", "run", "output").index(t["kind"]))


def _rise(p, pos, y, *, existing=False):
    x, h, z = pos
    if y < h or (y - h) % 2:
        raise ValueError("incompatible memory tap elevation")
    for level in range(h, y, 2):
        p.put((x, level + 1, z), TORCH)
        if not existing or level + 2 < y:
            p.solid((x, level + 2, z), "register")
    return x, y, z


def tap_compute(p, tap, high, visible, *, side=-1):
    """A positive copy of a registered contact above the entire ingress deck."""
    x, y, z = tap
    if (high - y) % 4 != 2:
        raise ValueError("register branch polarity")
    p.wall_torch((x + side, y, z), (side, 0))
    p.solid((x + side, y + 1, z), "register")
    _rise(p, (x + side, y + 1, z), high - 5)
    p.wall_torch((x, high - 5, z), (-side, 0))
    p.solid((x, high - 4, z), "register")
    _rise(p, (x, high - 4, z), high, existing=True)
    point = x, high, z
    if visible:
        p.put(point, LAMP)
    else:
        p.solid(point, "register")
    p.wall_torch((x, high, z - 1), (0, -1))
    p.solid((x, high + 1, z - 1), "register")
    _rise(p, (x, high + 1, z - 1), p.base, existing=True)
    return point


def _deck(p):
    """Emit the lower combinational grid into the same collision map."""
    q = copy(p)
    q.pack = pack = p.pack.ingress
    q.plan = pack.plan
    q.base = p.pack.switch_level
    q.gaps = {}
    q.stages = []
    # Every output drives a physical conductor, never a lamp.
    q.depth = -1
    for name, node in q.plan.c.inputs.items():
        key = 0, node
        pos = 2 * pack.spans[key].launch, q.base, 2 * pack.coord[key]
        if pos not in p.blocks or pos != (
            p.pack.lower_pins[name][0], q.base, p.pack.lower_pins[name][1]
        ):
            raise ValueError(f"missing lower-grid terminal {name} at {pos}")
    start = len(p.cells)
    first_via = len(p.vias)
    for d, row in enumerate(q.plan.rows):
        q.stages.append(dict(stage=d, y=q.base + 4 * d, axis="Z" if d % 2 else "X", nets=list(row)))
        q.layer(d, row)
    for cell in p.cells[start:]:
        cell["deck"] = "ingress"
    for via in p.vias[first_via:]:
        via["deck"] = "ingress"
    p.ingress_stages = q.stages
    return q.stages[-1]["y"]


def _write(p, start, end):
    """Two diagonal turns match a 2 mod 4 level difference and avoid CLK."""
    x, y, z = start
    a, h, b = end
    if (h - y) % 4 != 2 or abs(a - x) not in (0, 2) or start not in p.blocks:
        raise ValueError(f"unreachable write landing {start} -> {end}")
    _rise(p, start, h - 2)
    dx, dz = ((a - x) // 2, 0) if a != x else (0, 1)
    for i in range(2):
        x += dx
        z += dz
        p.wall_torch((x, h - 2 + i, z), (dx, dz))
        p.solid((x, h - 1 + i, z), "register")
    straight(p, (x, h, z), (a, h, b), "register", "support_register")


def _read(p, name, start):
    x, h, z = start
    a, b = p.pack.read_lanes[name]
    y = max(p.base - 16, h + 4)
    if a != x or (p.base - h) % 4:
        raise ValueError("readout lane mismatch")
    src = _rise(p, start, y)
    if z != b:
        dst = x, y, b
        p.solid(dst, "register")
        straight(p, src, dst, "register", "support_register")
        src = dst
    _rise(p, src, p.base, existing=True)


def _paste(p, tile, name, offset, rename):
    def point(pt):
        return tuple(a + b for a, b in zip(pt, offset, strict=True))

    for pos, block in tile.blocks.items():
        p.tag = name + "." + tile.tags[pos]
        p.role = tile.classes[pos]
        p.put(point(pos), block)
    for key, reg in tile.registers.items():
        p.registers[rename[key]] = {
            k: point(v) if isinstance(v, tuple) else v for k, v in reg.items()
        }
    p.cells.extend(dict(cell, pos=point(cell["pos"]), deck=name) for cell in tile.cells)
    meta = dict(
        offset=offset, names=rename, tag_prefix=name + ".",
        inputs={key: point(pos) for key, pos in tile.inputs.items()},
        outputs={key: point(pos) for key, pos in tile.outputs.items()},
        blocks=len(tile.blocks), clock_delay_rt=tile.clock_delay_rt,
    )
    p.near_banks[name] = meta
    p.bank_masters[name] = tile
    return meta


def _clock(p, socket, delay):
    """Keep the active rail away from all standing Q copies and data risers."""
    x, y, z = socket
    shafts = {p.pack.sites[key][0] + 3 for key in p.pack.lower_pins if key in p.pack.sites}
    blocked = {k + i for k in shafts for i in (-1, 1)}
    if not p.pack.fast_trunk or x not in blocked:
        fast_trunk.connect_port(p, socket, delay_rt=delay, rail=p.pack.fast_trunk)
        return
    # Turn in the clear strip between the last data lift and the socket.
    for delta in (-2, 2, -4, 4, -6, 6):
        lane = x + delta
        if lane in blocked or any((lane, y, at) in p.blocks for at in range(-5, z - 3)):
            continue
        end, corner = (lane, y, z - 4), (x, y, z - 4)
        p.tag, p.role = "CLK.BANK", "clock"
        p.solid(end, "clock")
        p.solid(corner, "clock")
        straight(p, end, corner)
        straight(p, corner, socket)
        fast_trunk.connect_port(p, end, delay_rt=delay - abs(delta) // 2 - 2, rail=True)
        return
    raise ValueError(f"no protected access lane for bank clock {socket}")


def _toggle(p, name, y):
    from ..synth import storage_cut
    from . import toggle_copy
    from .near_place import toggle_lift, toggle_position

    index = p.plan.c.partition.toggles.index(name)
    x, dy, z = toggle_position(p.pack, index)
    dy += toggle_lift(p.pack)
    z = p.pack.toggle_rows[name]
    tile = near_bank.make_toggle(q_y=40, process=p.pdk)
    region = storage_cut.sense(name)
    bank = _paste(p, tile, region, (x, p.base + dy - 40, z), {"q": name})
    bank.update(width=1, groups=1, storage="copper_bulb")
    p.tag, p.role = storage_cut.enable(name), "register"
    a, b = p.pack.lower_targets[p.tag]
    _write(p, (a, y, b), bank["inputs"]["toggle"])
    p.tag, p.role = region, "register"
    tap = toggle_copy.attach(p, bank["outputs"]["dout"], p.pack.switch_level - 3)
    u, h, v = tap
    p.wall_torch((u, h, v - 1), (0, -1))
    p.solid((u, h + 1, v - 1), "register")
    terminal = _rise(p, (u, h + 1, v - 1), p.pack.switch_level, existing=True)
    if terminal != (a, p.pack.switch_level, p.pack.toggle_rows[name] + 9):
        raise ValueError("copper feedback misses its reserved input")
    if region in p.plan.c.read_pins:
        tap_compute(p, tap, p.base - 3, False, side=1)
    # Taller copper stacks need positive-phase taps above the first
    # compute fork. Continue the same two-inversion stem, not the clock
    # arm itself, and include that travel in the insertion budget.
    root, high = p.clock_stem
    height = bank["inputs"]["clk"][1]-high[1]
    if height>0:
        from .forest import rise
        if height % 4:
            raise ValueError("misphased copper clock tap")
        p.tag, p.role = "CLK.BANK", "clock"
        p.clock_stem = root, rise(p, high, height//2)
    _clock(p, bank["inputs"]["clk"], p.clock_schedule["insertion_rt"] - tile.clock_delay_rt)


def attach(p):
    p.near_banks, p.bank_masters = {}, {}
    partition = p.plan.c.partition
    # The lower grid receives Q *and* generates its T excitation. Reserve
    # the return terminal first, then wire it to the physical readout.
    for name in partition.toggles:
        x, z = p.pack.lower_pins[name]
        p.tag, p.role = "COPY." + name, "return"
        p.solid((x, p.pack.switch_level, z), "register")
    y = _deck(p)
    for b in partition.banks:
        area = p.pack.areas[b.name]
        tile = near_bank.make(b.rows, b.width, len(b.we), q_y=40, process=p.pdk)
        names = {f"mem[{r}][{j}]": name
                 for r, bits in zip(b.rows, b.cells, strict=True) for j, name in enumerate(bits)}
        from .near_place import macro_lift
        lift = macro_lift(p.pack, area)
        bank = _paste(p, tile, b.name, (area.x, p.base + area.y - 40 + lift, area.z), names)
        bank.update(rows=list(b.rows), width=b.width, groups=len(b.we), storage="locked_repeater")
        p.role = "register"
        for pin, end in bank["inputs"].items():
            if pin != "clk":
                p.tag = b.pin(pin)
                x, z = p.pack.lower_targets[p.tag]
                _write(p, (x, y, z), end)
        for pin, start in bank["outputs"].items():
            p.tag = b.pin(pin)
            _read(p, p.tag, start)
        delay = p.clock_schedule["insertion_rt"] - tile.clock_delay_rt
        _clock(p, bank["inputs"]["clk"], delay)
    for name in partition.toggles:
        _toggle(p, name, y)
    p.registers = {k: p.registers[k] for k in partition.state_order}
