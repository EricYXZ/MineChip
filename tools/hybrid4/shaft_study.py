"""Compare measured clearance masks for a multi-level registered read port.

This isolated study emits no chip on import. A projected aperture is only
a candidate. The final clock, emitted blocks, readback and LVS still have
to check the actual adjacent conductors on both sides of the plane.
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import lru_cache
from unittest.mock import patch

from rededa.pnr import fast_trunk, hex_program, near_place, program_bus, program_rom


@dataclass(frozen=True)
class Aperture:
    first: int
    last: int
    width: int
    occupied: frozenset
    insulated: frozenset

    def outside(self, x, z):
        return x < 0 or x > self.width or z < self.first or z > self.last

    def clear(self, x, z, *, powered):
        if self.outside(x, z):
            return True
        # The independent decoder allows only complete odd/odd columns.
        if x % 2 == 0 or z % 2 == 0 or z == self.last:
            return False
        return (x, z) in self.insulated if powered else (x, z) not in self.occupied


@lru_cache(maxsize=16)
def openings(shape):
    """Build a worst-case occupancy from dimensions, never installed contents."""
    if not shape.strength:
        raise ValueError("no voltage channels")
    first = 2 * shape.data_rows.start
    pos = dict(x=shape.lift_span, y=64,
               address_z=[6*i-2 for i in range(shape.address_bits)],
               data_z=[2*i for i in shape.data_rows], balanced=shape.balanced, folded=shape.folded)
    full = (1 << shape.width) - 1
    template = hex_program.make([full] * shape.depth, **pos)
    cells = {tuple(row[:3]): row[3] for row in template["blocks"]}
    # Include external supports of the output elbow. At least this much
    # access must remain clear all the way up to the L0 launch.
    occupied = {(x, z) for (x, _, z) in cells}
    mutable = {tuple(row["hi"]) for lane in template["hex"]["channels"]
               for row in lane["rows"]}
    # The outer row may protrude by one even when the final digit is full.
    end = first + 8 * (shape.width // 4) - 1
    safe = set()
    for x in range(7, pos["x"], 2):
        for z in range(first-1, end, 2):
            if (x, z) in occupied:
                continue
            neighbors = [
                ((x+dx, y, z+dz), side)
                for y in range(pos["y"], pos["y"]+7)
                for dx, dz, side in ((-1, 0, "west"), (1, 0, "east"),
                                     (0, -1, "north"), (0, 1, "south"))
            ]
            if all(q not in mutable and not program_rom._incoming(cells.get(q, "air"), side)
                   for q, side in neighbors):
                safe.add((x, z))
    return Aperture(first-1, end, pos["x"], frozenset(occupied), frozenset(safe))


@contextmanager
def aperture(column, *, four_sided=False):
    """Use the same reserved column for the early lattice and independent emit.

    The switch allocator is not permitted to displace a reserved bit track.
    A failure of any upstream pin or write-deck check rejects this trial.
    """
    if type(column) is not int or column < 0:
        raise ValueError("invalid lift column")
    original = program_bus._direct_column

    def selected(pack, nx):
        code = pack.plan.c.program
        if not code.get("hex"):
            return original(pack, nx)
        site, _ = program_bus._column(pack)
        shape = program_rom.Shape.circuit(code)
        limit = min(shape.data_rows.start-1, nx-1,
                    (site+4-shape.lift_span-shape.turns)//2)
        blocked = {x//2 + d for x, _ in pack.sites.values() for d in (2, 3)}
        blocked.update(pack.left[0, v] for v in pack.plan.c.inputs.values())
        if column > limit or column in blocked:
            raise ValueError("lift column has no independent exit")
        return column

    def clear(c, x, z, *, powered=four_sided):
        if not (getattr(c, "program", None) or {}).get("hex"):
            return True
        keepout = openings(program_rom.Shape.circuit(c.program))
        return keepout.clear(x - 2*column, z, powered=powered)

    def trunk(pack, x, z):
        return clear(pack.plan.c, x, z, powered=True)

    with ExitStack() as stack:
        stack.enter_context(patch.object(program_bus, "_direct_column", selected))
        stack.enter_context(patch.object(near_place, "_strength_clear", clear))
        stack.enter_context(patch.object(fast_trunk, "_clock_socket_clear", trunk))
        yield


def choose_clock(sites, center, inlet):
    """Price both the approaching drive and every clock fork's common detour."""
    from rededa.pnr.htree import stages

    cx, cz = center

    def cost(site):
        x, z = site
        bend = abs(x-cx) + abs(z-cz)
        # The source is two levels below the central trunk. Allow the
        # same pair of end turns on each entry. Legal arm span is even.
        legs = (abs(inlet-x), z+2)
        return sum(stages(v) for v in (*legs, bend)), bend, sum(legs), x, z

    if not sites:
        raise ValueError("clock has no verified projection")
    return min(sites, key=cost)


@contextmanager
def price_clock():
    """Enumerate through the production collision checker, then ask it to bind the choice."""
    from rededa.pnr import forest

    original = fast_trunk._shaft
    safe = fast_trunk._clock_socket_clear
    costs = []

    def preferred(chip, tiers, ax, az, order, available):
        if not (getattr(chip.plan.c, "program", None) or {}).get("hex"):
            return original(chip, tiers, ax, az, order, available)
        choices = []

        def visit(pack, x, z):
            if safe(pack, x, z):
                choices.append((x, z))
            return False

        with patch.object(fast_trunk, "_clock_socket_clear", visit):
            try:
                original(chip, tiers, ax, az, order, available)
            except ValueError as error:
                if str(error) != "no safe rising clock shaft through the intermediate tiers":
                    raise
        inlet = forest.plan(ax.leaves).location
        selected = choose_clock(choices, (ax.location, az.location), inlet)

        def bind(pack, x, z):
            return (x, z) == selected and safe(pack, x, z)

        with patch.object(fast_trunk, "_clock_socket_clear", bind):
            actual = original(chip, tiers, ax, az, order, available)
        if actual[:2] != selected:
            raise ValueError("clock projection not reproduced")
        record = dict(center=[ax.location, az.location], ordinary=choices[0],
                      chosen=selected, inlet=inlet, choices=len(choices), plane=actual[2])
        if not costs or costs[-1] != record:
            costs.append(record)
        return actual

    with patch.object(fast_trunk, "_shaft", preferred):
        yield costs
