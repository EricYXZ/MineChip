"""Scoped placement experiment for the real staggered memory macro.

Use `with enable():` outside the die-screen context. No generated release,
global option or checkpoint format is changed. The chosen slot is the
largest first-tier one-write-group bank in a physically stacked design.
Every installed body still goes through native memory proof and LVS.
"""

from __future__ import annotations

from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from functools import lru_cache
from types import SimpleNamespace
from unittest.mock import patch

from rededa.pnr import cluster_timing, memory_mesh, near_bank, near_emit, near_place
from rededa.pnr.sram import port
from . import short_bank, short_bank_fit
from .short_bank_proof import check


@dataclass(frozen=True)
class Placement(near_place.Region):
    """The upper Q plane is the tier position. The macro origin is low Q."""

    placed: bool = False

    def __post_init__(self):
        if isinstance(self.spec, short_bank.Plan) and not self.placed:
            check(self.tier == 0 and not self.spec.south_data, "unexpected lower bank substitution")
            object.__setattr__(self, "placed", True)
            object.__setattr__(self, "y", self.y - short_bank.STAGGER)
            object.__setattr__(self, "plane", self.plane - short_bank.STAGGER)
            object.__setattr__(self, "spec", replace(self.spec, q_y=self.y))

    @property
    def back(self):
        if self.placed:
            return self.z + self.spec.extent_z
        return super().back


def _signature(spec):
    return tuple(spec.rows), spec.width, spec.groups


def _spots(area, bank, pack, h, exits, drop, align):
    """Budget the actual reach of either electrode of the folded bitline."""
    a = area.spec
    lift = near_place.macro_lift(pack, area)
    arrivals = []
    for i in range(a.addr_bits):
        key = port("raddr", i, a.addr_bits)
        name = bank.pin(key)
        sub = pack.ingress.plan
        height = 4 * sub.output_layers[sub.c.outputs[name]] - drop if hasattr(sub, "output_layers") else h
        x, y, z = area.input(key)
        u, v = pack.lower_targets[name]
        check((y + lift - height) % 4 == 2 and abs(x-u) in (0, 2) and z-v >= 2,
              "address approach is not an admissible signed infeed")
        lead = (y + lift - height) // 2 + 1 + (z - v) // 2 - int(u == x)
        arrivals.append(exits[name] + lead + 2 * (a.addr_bits - 1 if align else i))
    latest = max(arrivals)
    for bit, name in enumerate(bank.outputs()):
        x, y, z = area.output(port("dout", bit, a.width))
        dest, target = pack.read_lanes[name]
        turn = pack.read_turns[name][0]
        check(x == dest and name not in getattr(pack, "read_shafts", {})
              and (y + lift) % 4 == 0 and (z-turn) % 2 == (target-turn) % 2 == 0,
              "unexpected through-shaft or misaligned short-bank outlet")
        leg = (abs(z-turn) + abs(turn-target) - y - lift) // 2
        address, q = a.read_bounds(bit)
        # Launching old Q on close costs the full 4 RT aperture and its
        # real storage repeater. Address legs and Q compete at the read arm.
        yield (0, pack.plan.c.read_pins[name]), max(latest + address, q + 5) + leg


def _lattice(c, grid, previous):
    """Use the available north and south rows before crossing the voltage plane."""
    nx, nz, nc = grid
    xs, default = previous(c, grid)
    program = getattr(c, "program", None) or {}
    if not program.get("hex") or not near_place._stack(c):
        return xs, default
    from rededa.pnr.program_rom import Shape

    shape = Shape.circuit(program)
    last_north = shape.data_rows.start - 2
    front = last_north % 3
    if not front:
        front = 3
    free = nz - 3 - front - 3 * (len(default) - 1)
    if free < 0:
        return xs, default
    old = tuple(xs)
    minimum = (shape.lift_span + shape.turns - 4 + 1) // 2
    xs = list(xs)
    xs[-1] = max(xs[-1], minimum)
    check(xs[-1] + 4 <= nx and xs[-1] >= old[-1], "no legal physical address bend")
    first = (last_north - front) // 3
    rows = [front + 3*i + min(free, max(i - first, 0)) for i in range(len(default))]
    return xs, rows


@contextmanager
def enable(*, taps="auto", align=True, packed=True, lattice=True):
    """Select natural interior taps or a terminal-only collector in this scope."""
    if taps not in ("auto", "south") or type(align) is not bool or type(packed) is not bool:
        raise ValueError("invalid short-bank trial")
    original_tiles = near_place._tiles
    original_clearance = near_place._clearance
    original_exits = near_place._read_exits
    original_banks = cluster_timing._banks
    original_attach = near_emit.attach
    original_sites = near_place.sites
    active = {}
    trace = dict(format="minechip/staggered-placement-trial-1", taps=taps, align=align,
                 packed=packed, chosen=[], installed=[])

    @lru_cache(maxsize=16)
    def proposal(rows, width):
        return short_bank.plan(rows, width, q_y=-16)

    def tiles(c):
        entries = tuple(original_tiles(c))
        if not entries or not near_place._stack(c):
            yield from entries
            return
        # The first tile is assigned to tier zero before every other tile.
        # An ambiguity in the clearance cache must never substitute a lower
        # physical instance that happens to have the same dimensions.
        counts = Counter(_signature(item[1]) for item in entries)
        for i, (name, spec, left, right, back) in enumerate(entries):
            key = _signature(spec)
            if (i == 0 and counts[key] == 1 and spec.south_read and not spec.south_data
                    and spec.groups == 1 and spec.width >= 8 and len(spec.rows) >= 8):
                spec = proposal(spec.rows, spec.width)
                back = spec.extent_z
                if key not in active:
                    trace["chosen"].append(dict(rows=len(spec.rows), width=spec.width, depth=back+1,
                                                pulse_rt=spec.clock_delay_rt))
                active[key] = spec
            yield name, spec, left, right, back

    @lru_cache(maxsize=16)
    def short_clearance(spec):
        return short_bank_fit.clearance(spec, packed=packed)

    def clearance(rows, width, groups):
        candidate = active.get((tuple(rows), width, groups))
        if candidate is None:
            return original_clearance(rows, width, groups)
        return short_clearance(candidate)

    def exits(pack, *, replay):
        original_exits(pack, replay=replay)
        for name, area in tuple(pack.areas.items()):
            if not isinstance(area.spec, short_bank.Plan):
                continue
            if taps == "south":
                pack.areas[name] = replace(area, spec=replace(area.spec, read_taps=()))

    def read_budget(pack, q_rt, drop):
        new = {}
        wanted = [(pack.areas[b.name], b) for b in pack.plan.c.partition.banks
                  if isinstance(pack.areas[b.name].spec, short_bank.Plan)]
        if wanted:
            h, terminal = cluster_timing._ingress(pack, q_rt, drop)
            for area, bank in wanted:
                new.update(_spots(area, bank, pack, h, terminal, drop, align))
        for key, value in original_banks(pack, q_rt, drop):
            yield key, new.pop(key, value)
        check(not new, "missing folded memory output in physical read budget")

    def install(p):
        queue = iter(p.pack.areas[b.name] for b in p.plan.c.partition.banks)

        def make(rows, width, groups, *, q_y, process, south_read, south_data, read_taps):
            area = next(queue)
            spec = area.spec
            check((tuple(rows), width, groups) == _signature(spec), "master order differs")
            if not isinstance(spec, short_bank.Plan):
                return near_bank.make(rows, width, groups, q_y=q_y, process=process,
                                      south_read=south_read, south_data=south_data,
                                      read_taps=read_taps)
            check(
                south_read and not south_data and area.tier == 0
                and (taps != "south" or not any(t is not None for t in read_taps)),
                "unreserved south-data or interior-tap route",
            )
            actual = short_bank.make(
                rows, width, q_y=q_y, process=process, packed=packed,
                align=align, read_taps=read_taps, clock_pad_rt=spec.clock_pad_rt,
            )
            check(
                actual.spec == replace(spec, q_y=q_y)
                and actual.clock_delay_rt == spec.clock_delay_rt
                and actual.high[2] <= spec.extent_z,
                "physical bank differs from the planned contacts or clock",
            )
            trace["installed"].append(dict(
                bits=len(actual.registers), blocks=len(actual.blocks), size=actual.size,
                position=[area.x, area.plane, area.z], mirrored=area.reflect_x is not None,
                internal_taps=sum(t is not None for t in read_taps),
            ))
            return actual

        factory = SimpleNamespace(make=make, make_toggle=near_bank.make_toggle, reflect=near_bank.reflect)
        with patch.object(near_emit, "near_bank", factory):
            result = original_attach(p)
        check(next(queue, None) is None, "not all memory masters were installed")
        return result

    def obstacle(spec, process):
        if isinstance(spec, short_bank.Plan):
            return short_bank.Array(spec, process, packed=packed, align=align)
        return near_bank.Array(spec, process)

    with ExitStack() as stack:
        factory = SimpleNamespace(Array=obstacle, make_toggle=near_bank.make_toggle)
        stack.enter_context(patch.object(memory_mesh, "near_bank", factory))
        if lattice:
            stack.enter_context(patch.object(
                near_place, "sites", lambda c, grid: _lattice(c, grid, original_sites),
            ))
        for module, name, method in (
            (near_place, "Region", Placement), (near_place, "_tiles", tiles),
            (near_place, "_clearance", clearance), (near_place, "_read_exits", exits),
            (cluster_timing, "_banks", read_budget), (near_emit, "attach", install),
        ):
            stack.enter_context(patch.object(module, name, method))
        yield trace
