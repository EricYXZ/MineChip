"""Reproducible geometry checks for clustered dies, in block coordinates.

No camera, material colour or mesh simplification participates in the score.
The analysis operates on occupied positions, typed ports, real register sites
and the array emitter's module tags. No fictitious padding counts as a net.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from math import prod
import re


def _hull(points):
    x, z = zip(*points)
    return min(x), min(z), max(x), max(z)


def _area(bounds):
    a, b, c, d = bounds
    return (c - a + 1) * (d - b + 1)


def _fraction(a, b):
    return round(a / b, 8) if b else 0.0


def _interior(cells):
    """Morphological opening on 8-block bins; an L corner is not a square."""
    interior = set()
    for a, b in cells:
        quad = {(a, b), (a + 1, b), (a, b + 1), (a + 1, b + 1)}
        if cells.issuperset(quad):
            interior.update(quad)
    return interior


def _edge(cells, occupied):
    """Measure exposed narrow projections and their distance from solid patches."""
    # A remote square is still an island. Only complete patches belonging
    # to the largest four-connected footprint can seed the interior.
    remaining = set(cells)
    body = set()
    while remaining:
        island = {min(remaining)}
        remaining.difference_update(island)
        todo = list(island)
        while todo:
            x, z = todo.pop()
            for q in ((x - 1, z), (x + 1, z), (x, z - 1), (x, z + 1)):
                if q in remaining:
                    remaining.remove(q)
                    island.add(q)
                    todo.append(q)
        if len(island) > len(body):
            body = island
    core = _interior(body)
    if not core:
        return sum(cells.values()), len(cells), len(occupied)
    wall = set()
    for i, j in core:
        for dx, dz in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            wall.add((i + dx, j + dz))
    isolated = set(cells) - core - wall
    if not isolated:
        return 0, 0, 0
    return (
        sum(cells[k] for k in isolated),
        len(isolated),
        sum(1 for x, z in occupied if (x // 8, z // 8) in isolated),
    )


def _rectangles(modules):
    rows = []
    for name, points in sorted(modules.items()):
        bounds = _hull(points)
        rows.append(
            dict(
                name=name,
                footprint=len(points),
                box=list(bounds),
                box_area=_area(bounds),
                rectangularity=_fraction(len(points), _area(bounds)),
            )
        )
    return rows, _fraction(sum(r["footprint"] for r in rows), sum(r["box_area"] for r in rows))


def _owners(banks, rom):
    """Map emitted tag namespaces to their actual placed memory instances."""
    owners = {desc.get("tag_prefix", name + "."): name for name, desc in banks.items()}
    if rom and rom.get("tag_prefix"):
        owners[rom["tag_prefix"]] = rom.get("instance", "program_rom")
    return owners


def measure(blocks, low, high, registers, pads, clusters, *, owners=None):
    """Measure the complete physical package. Include clock and pad geometry."""
    x0, y0, z0 = low
    x1, y1, z1 = high
    size = x1 - x0 + 1, y1 - y0 + 1, z1 - z0 + 1
    if min(size) < 1:
        raise ValueError("empty die bounds")
    cells = Counter()
    projected = set()
    slices = [set() for _ in range((size[1] + 15) // 16)]
    modules = defaultdict(set)
    # Longest namespace first so a child cannot be absorbed by its parent.
    prefixes = tuple(sorted((owners or {}).items(), key=lambda pair: -len(pair[0])))
    modules_by_word = {w: r["name"] for r in clusters.get("groups", []) for w in r["words"]}
    returns = Counter()
    count = 0
    for x, y, z, block, tag, role in blocks:
        if not (x0 <= x <= x1 and y0 <= y <= y1 and z0 <= z <= z1):
            raise ValueError("die shape contains an out-of-envelope position")
        a, b = x - x0, z - z0
        projected.add((a, b))
        cells[a // 8, b // 8] += 1
        slices[(y - y0) // 16].add((a, b))
        if role == "return":
            returns[x, z] += 1
        for prefix, family in prefixes:
            if tag.startswith(prefix):
                modules[family].add((a, b))
                break
        count += 1
    if not count:
        raise ValueError("cannot score an empty die")
    # These are actual register tile footprints, measured in complete 8x6
    # sockets on each capture shelf. A vacant socket contributes nothing.
    shelves = defaultdict(set)
    for key, r in registers.items():
        if "master" not in r:
            continue
        x, y, z = r["master"]
        word = re.sub(r"\[\d+\]$", "", key)
        group = modules_by_word.get(word, word)
        shelves[f"{group}@{y - y0}"].add((x, z))
    register_shapes = {}
    for name, sites in shelves.items():
        a, b, _, _ = _hull(sites)
        register_shapes[name] = {((x - a) // 8, (z - b) // 6) for x, z in sites}
    module_rows, rectangle = _rectangles(modules)
    clusters_by_shelf, reg_fill = _rectangles(register_shapes)
    stray, tail_cells, tail_area = _edge(cells, projected)
    area = size[0] * size[2]
    layers = []
    for i, points in enumerate(slices):
        bounds = _hull(points) if points else None
        layers.append(
            dict(
                low=y0 + i * 16,
                high=min(y1, y0 + i * 16 + 15),
                occupied=len(points),
                area=_area(bounds) if bounds else 0,
                cover=_fraction(len(points), area),
            )
        )
    mean = sum(len(plane) for plane in slices) / len(slices)
    # Mean absolute dispersion; a full empty deck must lower the balance.
    delta = sum(abs(len(plane) - mean) for plane in slices)
    balance = 1 - _fraction(delta, 2 * len(slices) * mean)
    contacts = defaultdict(set)
    for pin in pads:
        normal = pin["facing"]
        contacts[pin["kind"] + "." + normal].add(
            pin["contact"][0 if normal in ("west", "east") else 2]
        )
    return dict(
        format="minechip/die-shape-1",
        blocks=count,
        size=list(size),
        volume=prod(size),
        occupied_ratio=_fraction(count, prod(size)),
        outline_fill=_fraction(len(projected), area),
        aspect_ratio=_fraction(max(size[0], size[2]), min(size[0], size[2])),
        protruding_blocks=stray,
        protruding_cells=tail_cells,
        protruding_area=tail_area,
        protrusion_ratio=_fraction(stray, count),
        section_balance=round(balance, 8),
        max_return_column=max(returns.values(), default=0),
        module_rectangularity=rectangle,
        register_rectangularity=reg_fill,
        boundary_planes={k: sorted(v) for k, v in sorted(contacts.items())},
        layers=layers,
        modules=module_rows,
        register_groups=clusters_by_shelf,
    )


def from_chip(chip):
    entries = (
        (*pos, block, chip.tags[pos], chip.classes[pos]) for pos, block in chip.blocks.items()
    )
    return measure(
        entries, chip.low, chip.high, chip.registers, chip.pads,
        getattr(chip.plan.c, "cluster_report", {}),
        owners=_owners(getattr(chip, "near_banks", {}), getattr(chip, "program_rom", None)),
    )


def from_layout(layout):
    return measure(
        layout["blocks"],
        layout["low"],
        layout["high"],
        layout["registers"],
        layout.get("pads", ()),
        layout.get("clusters", {}),
        owners=_owners(layout.get("near_banks", {}), layout.get("program_rom")),
    )


def penalty(shape):
    """Bounded secondary ordering for equal-clock, equal-throughput candidates."""
    return round(
        4 * shape["protrusion_ratio"]
        + max(0, shape["aspect_ratio"] - 1.5)
        + 1
        - shape["section_balance"]
        + 1
        - shape["module_rectangularity"]
        + 1
        - shape["register_rectangularity"]
        + 1
        - shape["occupied_ratio"]
        + 1
        - shape["outline_fill"],
        8,
    )


def rank(row, objective):
    from ..synth import optimize

    ordinary = optimize.rank(row, objective)
    if "die_shape" not in row:
        return ordinary
    shape = row["die_shape"]
    if objective in ("wallclock", "throughput"):
        return (ordinary[0], penalty(shape), *ordinary[1:])
    return (ordinary[0], ordinary[1] * (1 + penalty(shape) / 20), *ordinary[2:])
