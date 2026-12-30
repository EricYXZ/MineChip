"""Choose the chunk phase of a placed chip before the final LVS pass."""

from __future__ import annotations
from collections import defaultdict


def loaded(blocks, pads, *, deck=True):
    """Count occupied 16x16 columns, including the complete play platform."""
    tickets = {(x // 16, z // 16) for x, y, z in blocks}
    if deck:
        from .panel_stage import deck_bounds

        left, right, near, far = deck_bounds(pads)
        tickets.update((x, z) for x in range(left // 16, right // 16 + 1)
                       for z in range(near // 16, far // 16 + 1))
    return len(tickets)


def steps(grid, *, north=18):
    """Grid lower envelope used for *ordering* outlines, before exact voxelization."""
    nx, nz = grid[:2]
    return ((2 * nx - 1 + 15) // 16) * ((2 * nz - 1 + north + 15) // 16)


def search(footprint, *, frame=None):
    """Exact count for each 16x16 translation. Works across the zero axes.

    For each X phase treat every touched row as a bit mask of chunk columns.
    OR-ing 16 masks computes a chunk row with no per-voxel Y dependence.
    """
    points = set(footprint)
    if not points:
        raise ValueError("empty footprint")
    min_x = min(x for x, _ in points) // 16
    if max(x for x, _ in points) // 16 - min_x > 65536:
        raise ValueError("horizontal extent exceeds the grid limit")
    costs = {}
    for dx in range(16):
        strip = defaultdict(int)
        for x, z in points:
            strip[z] |= 1 << ((x + dx) // 16 - min_x)
        for dz in range(16):
            chunks = defaultdict(int)
            for z, mask in strip.items():
                chunks[(z + dz) // 16] |= mask
            costs[dx, dz] = sum(n.bit_count() for n in chunks.values())
    candidates = costs.keys()
    if frame:
        x0, x1 = min(x for x, _ in points), max(x for x, _ in points)
        z0, z1 = min(z for _, z in points), max(z for _, z in points)
        candidates = [
            (dx, dz) for dx, dz in costs
            if (x1 + dx) // 16 - (x0 + dx) // 16 < frame["width"] // 16
            and (z1 + dz) // 16 - (z0 + dz) // 16 < frame["depth"] // 16
        ]
        if not candidates:
            raise ValueError(f"package {x1-x0+1}x{z1-z0+1} exceeds reserved "
                             f"{frame['width']}x{frame['depth']} frame")
    dx, dz = min(candidates, key=lambda pair: (costs[pair], sum(pair), pair))
    return dict(before=costs[0, 0], after=costs[dx, dz], offset=[dx, dz], phases=len(costs))


def place_panel(chip, display, *, frame=None):
    """Move all generated endpoints together, leaving the routing grid local."""
    from .panel_stage import deck_bounds

    footprint = {(x, z) for x, y, z in chip.blocks}
    if display:
        a, b, c, d = deck_bounds(chip.pads)
        footprint.update((x, z) for x in range(a, b + 1) for z in range(c, d + 1))
    fit = search(footprint, frame=frame)
    dx, dz = fit["offset"]
    if dx or dz:

        def shift(pos):
            x, y, z = pos
            return x + dx, y, z + dz

        shifted = {pos: shift(pos) for pos in chip.blocks}
        for field in ("blocks", "tags", "classes"):
            table = getattr(chip, field)
            setattr(chip, field, {shifted[pos]: v for pos, v in table.items()})
        del shifted
        for table in (chip.inputs, chip.outputs, chip.pins):
            for key in table:
                table[key] = shift(table[key])

        def move(records, fields):
            for row in records:
                if not row:
                    continue
                for field in fields:
                    if field in row:
                        row[field] = shift(row[field])

        move(chip.registers.values(), ("master", "slave", "q", "d", "lock", "gate", "read", "branch", "feedback"))
        for deck in getattr(chip, "near_banks", {}).values():
            deck["offset"] = shift(deck["offset"])
            for field in ("inputs", "outputs"):
                deck[field] = {n: shift(p) for n, p in deck[field].items()}
        move(chip.pads, ("contact", "socket"))
        move(chip.events, ("source", "receiver", "destination"))
        move(chip.cells, ("pos",))
        move(chip.vias, ("start", "end"))
        move([chip.oscillator], ("root", "run", "clock", "control", "feedback"))
        move([chip.die], ("low", "high"))
        if getattr(chip, "program_rom", None):
            from .program_bus import translate
            translate(chip.program_rom, dx, dz)
        chip.refresh()
    if frame:
        start = [16 * ((min(p[i] for p in footprint) + offset) // 16)
                 for i, offset in enumerate((dx, dz))]
        chip.routing_frame = dict(frame, origin=start)
    chip.chunk_fit = fit
    return fit
