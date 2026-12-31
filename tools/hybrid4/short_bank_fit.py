"""Exercise the native Region, pin wiring and installed bank proof in isolation.

The experiment supplies a real gate-level harness to the production
installation and cross-boundary checks. No release option or geometry
fallback is changed. A 1R1W instance on the top memory tier keeps its
upper Q plane and exposes the same ordered external contacts.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from rededa.pnr import forest, near_bank, near_bank_lvs, near_emit, near_place
from rededa.pnr.clocktree import SOUTH
from rededa.pnr.die import Geometry
from rededa.synth import near_flow
from rededa.verify import lvs

from . import short_bank
from .bank_guard_study import _file
from .short_bank_proof import check


class Region(near_place.Region):
    @property
    def back(self):
        return self.z + self.spec.extent_z

    @property
    def top(self):
        return self.plane + short_bank.STAGGER


def replan(region, *, taps=()):
    """Choose a new physical deck without altering a frozen native plan."""
    old = region.spec
    check(
        region.tier == 0 and old.south_read and not old.south_data and old.groups == 1,
        "requires an independent top-tier, north-write, one-group region",
    )
    spec = short_bank.plan(
        old.rows, old.width, q_y=old.q_y - short_bank.STAGGER,
        clock_pad_rt=old.clock_pad_rt, read_taps=taps,
    )
    next_area = Region(
        region.name, region.x, region.y - short_bank.STAGGER, region.z, spec,
        region.plane - short_bank.STAGGER, region.tier, region.reflect_x,
    )
    check(next_area.top == region.plane, "the upper Q contacts moved")
    for family in ("inputs", "outputs"):
        before, after = getattr(old, family), getattr(spec, family)
        check(before.keys() == after.keys(), "changed external interface")
        for name, (x, y, z) in before.items():
            u, v, w = after[name]
            check(x == u and (v-y) % 4 == 0 and (w-z) % 2 == 0, "off-lattice contact")
    return next_area


def clearance(spec, *, packed=True):
    """Rebuild the real obstructions. Never reuse the old rectangular cache."""
    tile = short_bank.Array(replace(spec, q_y=0), packed=packed)
    depth = [0] * (max(spec.extent_z, tile.high[2]) + 1)
    holes = set()
    for x, y, z in tile.blocks:
        depth[z] = min(depth[z], y)
        if x % 2 and z % 2:
            holes.add((x, z))
    for z in range(len(depth) - 2, -1, -1):
        depth[z] = min(depth[z], depth[z+1])
    floor = near_place.signal_floor(tile)
    basement = tuple(q for q in tile.blocks if q[1] <= floor - 2)
    return tuple(depth), frozenset(holes), basement


def build(master, *, offset=(12, 8, 16), mirror=False, lead_rt=12,
          exits=None, base=None):
    """Wire native ingress turns, actual clock heights and actual output rises."""
    tile = deepcopy(master) if mirror else master
    if mirror:
        near_bank.reflect(tile, tile.low[0] + tile.high[0])
    board = Geometry(clock=tile.clock, base=tile.high[1] + offset[1] + 20 if base is None else base)
    board.near_banks, board.bank_masters = {}, {}
    names = {name: f"state_{i}" for i, name in enumerate(tile.registers)}
    instance = near_emit._paste(board, tile, "boundary", offset, names)
    board.pack = SimpleNamespace(read_lanes={}, read_turns={}, grid=(128, 128))
    if exits is not None:
        check(set(exits) == set(instance["outputs"]), "a physical escape is missing or aliased")
    for i, (name, start) in enumerate(instance["outputs"].items()):
        x, _, z = start
        turn, target, level = (z, z, -10) if exits is None else exits[name]
        board.tag, board.role = f"read_{i}", "register"
        board.pack.read_lanes[name] = x, target
        board.pack.read_turns[name] = turn, level
        board.solid((x, board.base, target), "register")
        near_emit._read(board, name, start)
        pin = x, board.base, target + 1
        board.diode(pin, SOUTH, "support_register")
        board.outputs[name] = pin
    for i, (name, end) in enumerate(instance["inputs"].items()):
        if name == tile.clock:
            continue
        x, y, z = end
        board.tag, board.role = f"write_{i}", "register"
        start = x, y - 6, z - 4
        board.solid(start, "register")
        near_emit._write(board, start, end)
        lever = x, y - 6, z - 5
        board.put(lever, "lever[face=wall,facing=north]")
        board.inputs[name] = lever
    board.tag, board.role = "aperture", "clock"
    x, y, z = socket = instance["inputs"][tile.clock]
    bottom = x + 2, y - 4, z - 6
    lever = bottom[0], bottom[1], z - 7
    board.solid(bottom, "clock")
    board.put(lever, "lever[face=wall,facing=north]")
    board.inputs[board.clock] = lever
    board.clock_stem = bottom, forest.rise(board, bottom, 2)
    near_emit._clock(board, socket, lead_rt)
    board.refresh()
    layout = board.layout("bank_screen")
    layout.update(near_banks=board.near_banks, distributed_io=True)
    e = lvs.Extractor(layout)
    phy = e.extract()
    cts = phy.stats["cts"]
    for name, socket in instance["outputs"].items():
        _check_escape(e, socket, board.outputs[name], board.pack.read_lanes[name],
                      board.pack.read_turns[name][0], board.base)
    check(
        cts["skew_rt"] == 0 and cts["insertion_rt"] == master.clock_delay_rt + lead_rt
        and cts["sinks"] == len(tile.registers)
        and all(r["close_rt"] - r["open_rt"] == 4 for r in e.reg.values()),
        "physical write timing changed across the fixture",
    )
    return layout, board.bank_masters, e, phy


def _check_escape(e, socket, endpoint, destination, turn, base):
    """Recover the actual contact-to-grid sign, delay and final output diode."""
    start, = e.driven[socket]
    x, y, z = socket
    u, target = destination
    check(u == x and endpoint == (x, base, target + 1), "displaced readout")
    expected = (abs(z - turn) + abs(turn - target) + base - y) // 2 + 1
    point, total, odd = endpoint, 0, False
    seen = set()
    while point != start:
        check(point not in seen and point not in e.locks
              and e.kind(point) in lvs.TORCH | {"repeater"},
              "readout path has another source, state or loop")
        seen.add(point)
        prev, = e.pin(point)
        total += int(e.prop(point, "delay", "1"))
        odd ^= e.kind(point) in lvs.TORCH
        point = prev
    check(not odd and total == expected, "incorrect sign or delay at readout endpoint")
    return total - 1


def exercise(folder, master, *, replay=False, mirror=False, lead_rt=12):
    """Re-open the installed archive using only the native one-copy schema."""
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    layout, masters, e, phy = build(master, mirror=mirror, lead_rt=lead_rt)
    digest = _file(folder / "layout.json", layout, replay)
    proof = near_flow.boundaries(
        folder, layout, extractor=e, masters=None if replay else masters, timeout_ms=180000,
    )
    if not replay:
        other = near_flow.boundaries(folder, layout, extractor=e, timeout_ms=180000)
        check(other == proof, "installed master replay differs")
    summary = dict(
        format="minechip/short-bank-install-1", status="PROVED",
        aperture=phy.stats["cts"], layout_sha256=digest, proofs=proof,
        standalone=near_bank_lvs.interface(master),
    )
    _file(folder / "receipt.json", summary, replay)
    return summary
