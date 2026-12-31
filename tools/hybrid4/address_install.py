"""Isolated in-place installation of the staggered, guarded single-write bank.

The input and output cuts are recovered from physical electrodes. A moved
gate is serviced entirely by the former memory volume; any crossing with
the retained processor, ROM service area or another memory is a rejection.
This experiment never writes into an existing project or invokes a router.
"""
from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

from rededa.pnr import forest, near_bank
from rededa.pnr.clocktree import straight
from rededa.pnr.die import Geometry
from rededa.pnr.layout import TORCH
from rededa.pnr.sram import port
from rededa.verify import lvs

from .short_bank_proof import check


def point(q, offset):
    return tuple(a + b for a, b in zip(q, offset, strict=True))


@dataclass(frozen=True)
class Escape:
    """The last old driver is removed. Its successor still reads the same socket."""

    origin: tuple
    cut: tuple
    old_driver: tuple
    first_user: tuple
    old_delay_rt: int
    old_path: tuple
    retired: tuple


def _loads(e):
    consumers = defaultdict(set)
    for p, sources in e.inputs_by_device.items():
        for q in sources:
            consumers[q].add(p)
    for p, q in e.locks.items():
        consumers[q].add(p)
    for r in e.reg.values():
        if "d" in r:
            consumers[r["d"]].add(r.get("master", r["q"]))
        if "gate" in r:
            consumers[r["gate"]].add(r["q"])
    for q in e.outputs.values():
        consumers[q].add(None)
    return consumers


def recover_escape(e, loads, socket, level):
    """Stop at a preserved positive-phase cut in the existing vertical corridor."""
    check(level > socket[1] and (level - socket[1]) % 4 == 0, "no positive escape phase")
    feed, = e.driven[socket]
    active, retired = [], set()
    here = socket
    while here[1] != level:
        check(len(loads[feed]) == 1, "read prefix branches before the proposed cut")
        cell, = loads[feed]
        check(cell is not None and cell not in active and cell not in e.locks
              and e.kind(cell) in {"redstone_torch", "repeater"}
              and e.pin(cell) == (feed,) and e.delay[cell] == 1,
              "nonprivate, retimed or non-unary output prefix")
        rear = lvs.shift(cell, e.dirs[cell])
        end = lvs.shift(cell, e.dirs[cell], -1)
        check(rear == here and end[0] == socket[0] and end[1] <= level
              and lvs.conductor(e.kind(end)) and e.driven[end] == [cell],
              "read prefix changes axis or has another real driver")
        if e.kind(cell) == "repeater":
            bed = lvs.shift(cell, lvs.DOWN)
            check(lvs.glass(e.kind(bed)), "output diode rests on a shared conductor")
            # An observer or wall touching a retired support can create
            # a loading event even without a normal signal arc.
            check(not any(e.kind(lvs.shift(bed, d)) in {lvs.WALL, "observer", lvs.RAIL}
                          for d in (*lvs.SIDE.values(), lvs.DOWN)),
                  "old diode support is an active mechanical boundary")
            retired.add(bed)
        active.append(cell)
        retired.add(cell)
        if end[1] != level:
            retired.add(end)
        here, feed = end, cell
    check(len(loads[feed]) == 1 and None not in loads[feed], "ambiguous live routing cut")
    user, = loads[feed]
    check(lvs.shift(user, e.dirs[user]) == here and e.pin(user) == (feed,),
          "the preserved load does not read the cut directly")
    check(sum(e.kind(q) in lvs.TORCH for q in active) % 2 == 0,
          "a negative-polarity old wire may not be spliced")
    return Escape(socket, here, feed, user, len(active), tuple(active), tuple(sorted(retired)))


def _rise(board, start, end, *, existing):
    """Connect real positive-phase contacts without hiding turns or supports."""
    x, y, z = start
    check((x, z) == (end[0], end[2]) and end[1] >= y and (end[1] - y) % 4 == 0,
          "impossible vertical polarity or orientation")
    for h in range(y + 2, end[1] + 1, 2):
        board.put((x, h - 1, z), TORCH)
        if h != end[1] or not existing:
            board.solid((x, h, z), "register")
    return (end[1] - y) // 2


def _clock(board, start, end, extension):
    """A single nested U carries transformed levels before the native one-shot."""
    x, y, z = start
    check(end == (x, y + 4, z) and extension >= 4, "clock extension needs four real levels")
    for span in range(2, extension, 2):
        if not span <= extension - 2 <= 4 * span:
            continue
        for sign in (1, -1):
            far = x + sign * span
            if any((u, h, z) in board.blocks for u in range(min(far, x), max(far, x)+1)
                   for h in range(y-1, y+3) if (u, h, z) != start):
                continue
            near = x, y + 2, z
            reach = far, y, z
            delay = (extension - 2) // 2
            forest.segment(board, start, reach, delay)
            high = forest.rise(board, reach)
            forest.segment(board, high, near, extension - delay - 2)
            board.put((x, y + 3, z), TORCH)
            return dict(span=span, sign=sign, extra_rt=extension, launch=start, end=end)
    raise ValueError("no isolated pre-shot return with this delay budget")


def _read(board, start, target):
    x, h, z = start
    u, y, w = target
    check(x == u and y >= h + 4 and (y-h) % 4 == 0 and (w-z) % 2 == 0,
          "read landing is not a positive-phase same-bit route")
    turn = x, y, z
    first = _rise(board, start, turn, existing=(turn == target))
    if turn != target:
        straight(board, turn, target, "register", "support_register")
    return first + abs(z-w)//2


def _frame(master, info):
    """Determine optional reflection from actual inlet coordinates, not a bank name."""
    offset = tuple(info["offset"])
    desc = info["inputs"]
    check(desc.keys() == master.inputs.keys() and info["outputs"].keys() == master.outputs.keys(),
          "incompatible macro ports")
    direct = all(desc[n][0] == master.inputs[n][0] + offset[0] for n in master.inputs)
    if direct:
        return None
    axes = {desc[n][0] - offset[0] + master.inputs[n][0] for n in master.inputs}
    check(len(axes) == 1, "no common horizontal reflection")
    return axes.pop()


def select(layout, projection):
    matches = []
    for name, info in layout["near_banks"].items():
        if (info.get("rows") != projection["rows"] or info.get("width") != projection["width"]
                or info.get("groups") != 1):
            continue
        keys = [port("raddr", i, len(projection["pins"])) for i in range(len(projection["pins"]))]
        if [tuple(info["inputs"][k]) for k in keys] == list(map(tuple, projection["terminals"])):
            matches.append(name)
    check(len(matches) == 1, "the physical address projection does not identify one bank")
    return matches[0]


def build(e, bank, original, trial, *, pdk=None, lift=4, move_clock=False, brace=False):
    """Plan and emit a closed overlay. No source dictionaries are modified."""
    check(type(lift) is int and lift >= 4 and lift % 4 == 0, "bad output gallery level")
    layout = e.layout.copy()
    info = deepcopy(layout["near_banks"][bank])
    old = lvs.layout_blocks(original)
    offset = tuple(info["offset"])
    rename = info["names"]
    body = {point(p, offset): raw for p, raw in old.items()}
    check(len(body) == info["blocks"] and all(e.b.get(p) == v for p, v in body.items()),
          "the old proof footprint is not the actual installed body")
    check(set(rename) == set(original["registers"]) == set(trial.registers)
          and len(set(rename.values())) == len(trial.registers)
          and all(e.reg[rename[k]]["q"] == point(r["q"], offset)
                  for k, r in original["registers"].items()), "non-bijective old storage binding")
    for role in ("inputs", "outputs"):
        check({k: point(p, offset) for k, p in original[role].items()}
              == {k: tuple(p) for k, p in info[role].items()}, "stale macro translation")
    axis = _frame(trial, info)
    tile = trial
    if axis is not None:
        tile = deepcopy(trial)
        near_bank.reflect(tile, axis)
    arrivals = {k: point(p, offset) for k, p in tile.inputs.items()}
    outlets = {k: point(p, offset) for k, p in tile.outputs.items()}
    check(all(p[::2] == tuple(info["inputs"][k])[::2] for k, p in arrivals.items()),
          "a new input moved horizontally")
    loads = _loads(e)
    routes, prefix = {}, set()
    for pin, loc in outlets.items():
        old_socket = tuple(info["outputs"][pin])
        escape = recover_escape(e, loads, old_socket, loc[1] + lift)
        check(not prefix.intersection(escape.retired) and not set(body).intersection(escape.retired),
              "shared or internal read escape")
        prefix.update(escape.retired)
        routes[pin] = escape
    released = set(body) | prefix
    retained = e.b.keys() - released
    placement = {point(p, offset): raw for p, raw in tile.blocks.items()}
    collision = sorted(retained.intersection(placement))
    relocated, replacement = None, {}
    if move_clock and collision:
        from .address_install_spacing import relocate

        removed, replacement, relocated = relocate(e, collision, loads)
        check(not removed.intersection(released), "clock lift overlaps another retired route")
        released.update(removed)
        retained.difference_update(removed)
        collision = sorted((retained | replacement.keys()).intersection(placement))
    del loads
    check(not collision, f"protected processor socket occupies the new macro: {collision[:4]}")
    board = Geometry(clock=e.clock, base=0, pdk=pdk)
    board.blocks = {p: e.b[p] for p in retained}
    board.blocks.update(placement)
    board.blocks.update(replacement)
    board.tags = defaultdict(lambda: "retained")
    requests, inputs = {}, {}
    for key, end in arrivals.items():
        start = tuple(info["inputs"][key])
        trigger, = e.driven[start]
        check(trigger not in released and e.kind(trigger) in lvs.TORCH | {"repeater"},
              "a caller does not supply a unique external level")
        board.tag = "service"
        board.role = "clock" if key == tile.clock else "register"
        if start != end:
            board.put(start, body[start])
            if key == tile.clock:
                delay = info["clock_delay_rt"] - tile.clock_delay_rt
                requests = _clock(board, start, end, delay)
            else:
                delay = _rise(board, start, end, existing=True)
        else:
            check(key != tile.clock or info["clock_delay_rt"] == tile.clock_delay_rt,
                  "the aperture moved without a real compensation route")
            delay = 0
        inputs[key] = dict(start=start, end=end, upstream=trigger, delay_rt=delay)
    outputs = {}
    for key, route in routes.items():
        board.tag, board.role = "escape", "register"
        delay = _read(board, outlets[key], route.cut)
        outputs[key] = dict(
            start=outlets[key], end=route.cut, old=route.origin, load=route.first_user,
            former_driver=route.old_driver, retired=route.old_path, old_rt=route.old_delay_rt, delay_rt=delay,
            delta_rt=delay - route.old_delay_rt,
        )
    layout["registers"] = e.layout["registers"].copy()
    updated = {}
    for key, reg in tile.registers.items():
        updated[rename[key]] = {k: point(v, offset) if isinstance(v, tuple) else v
                                for k, v in reg.items()}
    layout["registers"].update(updated)
    info.update(inputs=arrivals, outputs=outlets, blocks=len(tile.blocks),
                clock_delay_rt=tile.clock_delay_rt)
    layout["near_banks"] = dict(e.layout["near_banks"])
    layout["near_banks"][bank] = info
    check(all(board.blocks[p] == e.b[p] for p in retained), "unrelated CPU hardware was changed")
    check(all(board.blocks[point(p, offset)] == raw for p, raw in tile.blocks.items()),
          "the aperture or new bank was modified by service wiring")
    added, marked = set(), set()
    if brace:
        from .address_install_spacing import restore_braces

        added, marked = restore_braces(e, board.blocks)
        check(not (marked | added).intersection(placement), "new wall arm entered the memory")
    service = board.classes.keys() | replacement.keys() | added | marked
    patch = [[*p, e.b.get(p), board.blocks.get(p)] for p in sorted(
        released | placement.keys() | service) if e.b.get(p) != board.blocks.get(p)]
    return layout, board.blocks, dict(
        format="minechip/address-install-1", offset=offset, reflection=axis,
        before=len(e.b), after=len(board.blocks), old_master=len(body), new_master=len(placement),
        retired_service=len(prefix), clock=requests, inputs=inputs, outputs=outputs,
        service=sorted(service), relocated=relocated,
        **(dict(braces=dict(added=sorted(added), changed=sorted(marked))) if brace else {}),
        overlay=patch, mapped_registers=updated,
    )
