"""Dimension a die before routing, using only the live mapped circuit.

One routing coordinate is two blocks. Frame dimensions include the package
escape and clock inlet and are measured in blocks. A trial owns its outline:
the router cannot grow it or resize a storage macro to hide congestion.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil, sqrt
import re

from ..synth.fabric import Gate, Plan


class Capacity(ValueError):
    """A complete frame exceeds the solver's explicit workspace bound."""


@dataclass(frozen=True, slots=True)
class Region:
    """Half-open X/Z bounds in routing coordinates, in declaration order."""

    group: int
    x0: int
    z0: int
    x1: int
    z1: int

    @property
    def center(self):
        return (self.x0 + self.x1 - 1) / 2, (self.z0 + self.z1 - 1) / 2


@dataclass(frozen=True, slots=True)
class Frame:
    width: int
    depth: int
    grid: tuple[int, int, int]
    regions: tuple[Region, ...]
    west: int
    north: int

    @property
    def chunks(self):
        return self.width * self.depth // 256

    def record(self, pack=None):
        from dataclasses import asdict

        result = asdict(self)
        if pack is not None:
            if (*pack.grid, pack.columns) != self.grid:
                raise ValueError("route moved beyond the selected frame")
            if hasattr(pack, "regions"):
                result["regions"] = [asdict(r) for r in pack.regions.values()]
                result["bus_lanes"] = len(pack.bus_lanes)
                result["bus_lanes_preserved"] = sum(
                    pack.coord[k] == v for k, v in pack.bus_lanes.items()
                )
                result["spine_contacts"] = len(pack.spines)
                result["spine_contacts_preserved"] = sum(
                    abs(pack.coord[k] - xy[1 - k[0] % 2]) <= 1
                    for k, xy in pack.spines.items()
                )
        return result


def _groups(c):
    """Backward cone votes assign logic to destination word rectangles.

    The declaration ordinal breaks ties. Only index boundaries in a vector
    affect grouping. No lexicographic signal ordering enters the placer.
    """
    groups = {}
    roots = {}
    sites = {}
    assigned = getattr(c, "clusters", {})
    enables = getattr(c, "write_enable", {})
    for name, node in c.next.items():
        word = assigned.get(name, name.rpartition("[")[0] or name)
        group = groups.setdefault((0, word), len(groups))
        roots[node] = group
        sites[c.state[name]] = group
        if name in enables:
            roots[enables[name]] = group
    for name, node in c.outputs.items():
        if node in sites or node in roots:
            continue
        word = name.rpartition("[")[0] or name
        roots[node] = groups.setdefault((1, word), len(groups))
    votes = defaultdict(Counter)
    group_for = {**sites, **roots}
    for node, gate in reversed(c.gates.items()):
        if node not in group_for and votes[node]:
            group_for[node] = votes[node].most_common(1)[0][0]
        if node in group_for:
            for pin in gate.args:
                votes[pin][group_for[node]] += 1
    for node in c.sources:
        if node not in group_for and votes[node]:
            group_for[node] = votes[node].most_common(1)[0][0]
    return group_for


def _partition(nx, nz, sizes, centers=None):
    """Weighted recursive bisection, with no voids or overlapping tiles."""
    result = []

    def divide(items, x, z, w, h):
        if len(items) == 1 or w * h == 1:
            result.append(Region(items[0][0], x, z, x + w, z + h))
            return
        length, cross = (w, h) if w >= h else (h, w)
        if centers is not None:
            axis = int(h > w)
            items = sorted(items, key=lambda i: centers[i[0]][axis])
        total = sum(n for _, n in items)
        running = 0
        split = None
        for i, (_, n) in enumerate(items[:-1], 1):
            running += n
            lo = ceil(i / cross)
            hi = length - ceil((len(items) - i) / cross)
            if lo > hi:
                continue
            at = max(lo, min(hi, round(length * running / total)))
            key = abs(2 * running - total), abs(at * total - length * running)
            if split is None or key < split[0]:
                split = key, i, at
        if split is None:
            raise ValueError("more physical groups than floorplan sites")
        _, i, at = split
        if w >= h:
            divide(items[:i], x, z, at, h)
            divide(items[i:], x + at, z, w - at, h)
        else:
            divide(items[:i], x, z, w, at)
            divide(items[i:], x, z + at, w, h - at)

    items = sorted(sizes.items()) or [(0, 1)]
    divide(items, 0, 0, nx, nz)
    return tuple(result)


def _demand(plan):
    """Peak collector demand and simultaneous unsplittable launch load."""
    if getattr(plan, "folded", False) and not getattr(plan, "folded_routes", False):
        # Live-through values are columns. They neither own horizontal lanes
        # nor need a separate relaunch contact at each intermediate level.
        from .negotiated import prepare_plan
        if not hasattr(plan, "contact_demand"):
            physical = prepare_plan(plan)
            plan.contact_demand = _demand(physical)
        return plan.contact_demand
    degree = max(
        (max(Counter(v for g in row.values() if g for v in g.args).values(), default=0)
         for row in plan.rows),
        default=0,
    )
    peak = max(map(len, plan.rows))
    # A banked net is fanned out in its existing landing stage. Charging
    # every unreplicated decoder tap as a full-width track double counts it.
    if plan.banked:
        degree = max(8, ceil(degree / 8))
    return peak, degree


def _limits(plan, front, panel):
    c = plan.c
    n = len(c.state)
    peak, degree = _demand(plan)
    near = bool(getattr(c, "partition", None))
    total = sum(map(len, plan.rows))
    # Side clearance must cover the real two-terminal switches. The memory
    # clock approaches from the north, with outputs above their own tiles.
    west, east = (0, 0) if near else (3, 3)
    north = 18 if near else 10 if n else 0
    if front:
        west = max(west, 9 + 2 * max(1, (n - 1).bit_length()))
    pitch = 3.25 if near or total >= 1000 else 2.25 if n else 1.95
    if n and not near and total >= 1000:
        # Wide independent output plates and write ports increase the
        # demand for fixed, mutually disjoint escape intervals.
        external = len(c.outputs) + len(set(getattr(c, "write_enable", {}).values()))
        pitch += min(1.8, 1.6 * sqrt(external / n))
    side = max(4, ceil(sqrt(peak) * pitch), ceil(sqrt(n * 12)), degree + 1)
    nx = nz = side
    if getattr(c, "word_strips", None):
        nx = max(nx, 4 * max(map(len, c.word_strips.values())))
    if near:
        from .near_place import minimum_grid

        a, b = minimum_grid(c)
        nx, nz = max(nx, a), max(nz, b)
    elif not panel and (getattr(c, "program", None) or {}).get("direct"):
        from .program_rom import Shape

        shape = Shape.circuit(c.program)
        nx = max(nx, (shape.lift_span + shape.turns) // 2 + shape.data_rows.start + 4,
                 2 * len(c.inputs) + 8)
        nz = max(nz, max(8, shape.data_rows.stop) + 2 * len(c.inputs) + shape.address_bits)
    if front:
        nz = max(nz, 2 * n, 2 * len(c.inputs))
    if panel:
        from .pixel_panel import DEEP, SIZES, north_edge

        width, height = SIZES[panel]
        columns = width + int(bool(getattr(c, "program", None))) if panel in DEEP else (
            width * ceil(height / 2)
        )
        nx = max(nx, 5 * columns)
        nz = max(nz, 3 * ceil(n / columns) + 8 + len(c.inputs))
        north = max(north, -north_edge(panel))
    return nx, nz, west, east, north


def _columns(plan, nx, nz, front, panel):
    c = plan.c
    n = len(c.state)
    if not n or front:
        return int(bool(n))
    lo = ceil(n / (nz // 3))
    from ..synth.word_gate import pitch
    spacing = pitch(c) // 2 if getattr(c, "partition", None) and not panel else 4
    # The final receiver still extends to x+7 on a six-block pitch.
    hi = min(n, 1 + (nx - 4) // spacing)
    if lo > hi:
        return None
    if getattr(c, "word_strips", None) and not panel:
        width = max(map(len, c.word_strips.values()))
        strips = len(c.word_strips)
        choices = [nc for nc in range(max(width, lo), hi + 1)
                   if (nc // width) * ceil(n / nc) >= strips]
        if not choices:
            return None
        target = sqrt(n * nx / nz * (1.3 if getattr(c, "partition", None) else .75))
        return min(choices, key=lambda nc: (nc % width != 0, abs(nc - target), nc))
    if panel:
        from .pixel_panel import DEEP, SIZES

        width, height = SIZES[panel]
        rows = height if panel in DEEP else 2
        needed = width + int(bool(getattr(c, "program", None))) if panel in DEEP else (
            width * ceil(height / rows)
        )
        if n < rows * needed:
            raise ValueError("fewer registered bits than the selected display requires")
        return max(needed, min(n // rows, nx // 5, round(sqrt(n))))
    if getattr(c, "partition", None):
        # Leave a broad northbound escape alongside the memory pin strip.
        return min(hi, max(lo, ceil(sqrt(n * nx / nz * 1.3))))
    if (getattr(c, "program", None) or {}).get("direct"):
        hi = min(hi, n // len(c.program["address"]))
        return None if lo > hi else min(hi, max(lo, ceil(sqrt(n * nx / nz))))
    from .compact_schedule import words

    widths = Counter(len(group) for group in words(c, plan.uses).values())
    width = max(widths, key=lambda w: w * widths[w], default=0)
    target = max(lo, min(hi, round(sqrt(n * 0.75 * nx / nz))))
    if lo <= width <= hi and width <= target * 2:
        return width
    return target


def floorplan(plan, *, front=False, attempt=0, panel=None, clock_span=0):
    """Select a chunk-aligned rectangle. Each retry adds usable channels."""
    if type(attempt) is not int or attempt < 0:
        raise ValueError("expected a nonnegative floorplan trial")
    x, z, west, east, north = _limits(plan, front, panel)
    if front and clock_span:
        north += clock_span
    margin = max(8, ceil(min(x, z) / 12)) * attempt
    w = ceil((2 * (x + margin) + west + east) / 16)
    h = ceil((2 * (z + margin) + north) / 16)
    groups = _groups(plan.c)
    sizes = Counter(groups.get(n, 0) for row in plan.rows for n in row)
    while True:
        w, h = max(w, ceil(2 * h / 3)), max(h, ceil(2 * w / 3))
        nx, nz = (16 * w - west - east) // 2, (16 * h - north) // 2
        if max(nx, nz) > 512 or nx * nz * (plan.depth + 1) > 6_000_000:
            raise Capacity("floorplan exceeds the native routing capacity")
        columns = _columns(plan, nx, nz, front, panel)
        if columns is not None and nx * nz >= len(sizes):
            break
        if w <= h:
            w += 1
        else:
            h += 1
    return Frame(16 * w, 16 * h, (nx, nz, columns), _partition(nx, nz, sizes), west, north)


def frames(plan, *, front=False, panel=None, clock_span=0):
    """Offer progressively wider whole frames, never in-place grid growth."""
    for attempt in range(4):
        try:
            frame = floorplan(plan, front=front, attempt=attempt, panel=panel, clock_span=clock_span)
        except Capacity:
            if attempt == 0:
                raise
            return
        yield frame


def legalize(pack, *, repair="auto", radius=2, fast=False, allow_jogs=True):
    """Repair a trial in its original frame, or reject it as a whole."""
    from copy import copy
    from . import frame_repair, negotiated, sat_route, terrace, track_split
    from ..synth import refine

    if not pack.collisions:
        return pack
    if repair == "none":
        raise negotiated.Congested(f"{pack.collisions} conflicting incidences")
    best = pack
    if repair != "sat":
        for attempt in range(4):
            if not best.collisions:
                break
            if best.collisions <= 24:
                separated = frame_repair.repair(best)
                if separated is not None:
                    return separated
            if repair == "split" or best.collisions <= 32:
                try:
                    separated = track_split.split(best, ordered=False)
                    if (separated.grid == pack.grid and separated.left == pack.left and
                            separated.fixed == pack.fixed and separated.sites == pack.sites):
                        terrace.clear(separated)
                        return separated
                except (ValueError, TimeoutError):
                    pass
            if (repair == "split" or attempt == 3 or best.collisions > 160 or
                    len(best.keys) < 500 or (fast and attempt)):
                break
            reach = 10 + attempt * 8
            trial = copy(best)
            trial.coord = best.coord.copy()
            limits = {
                k: (max(0, v - reach), min(best.grid[1 - k[0] % 2] - 1, v + reach))
                for k, v in best.coord.items() if k not in best.fixed
            }
            step = refine.Pass(
                *trial.grid, (pack.seed + 1 + 19 * attempt) & 0x7FFFFFFF,
                min(240, max(40, len(trial.keys) // 40)), escape=0, heat=5,
                quiet_skip=128, history_divisor=2, exchange_radius=8,
                relay_radius=8, preserve_launch=True,
            )
            refine.compact(trial, refine.ROOT / "build/bin", [step], limits=limits,
                           allow_congested=True, timeout=900)
            if (trial.collisions, trial.length) < (best.collisions, best.length):
                best = trial
    if allow_jogs and repair == "auto" and 0 < best.collisions <= 40:
        from .local_jog import solve
        detailed = solve(best)
        if detailed is not None:
            return detailed
    if best.collisions and (repair == "sat" or (repair != "split" and best.collisions <= 80)):
        best = sat_route.legalize(
            best, radius, budget_s=4 if fast else 12, solver="native",
            blocked_vias=terrace.crossings(best),
            window=(radius + 3, 2) if len(best.keys) > 1000 else None,
        )
    if best.collisions:
        raise negotiated.Congested(f"{best.collisions} incidences in the fixed frame")
    return best


def _buses(pack):
    """Reserve parallel launch lanes for complete ordered port vectors.

    A logical alias has a single launch. Large vectors are split into
    contiguous strips, leaving fixed register and memory lanes untouched.
    """
    result = {}
    c = pack.plan.c
    for d, pins in ((0, c.inputs), (pack.plan.depth, c.outputs)):
        limit = pack.grid[1 - d % 2]
        unavailable = {v for k, v in pack.fixed.items() if k[0] == d}
        buses = defaultdict(list)
        for name, node in pins.items():
            k = d, node
            if k not in pack.table or k in pack.fixed:
                continue
            if match := re.fullmatch(r"(.+)\[(\d+)\]", name):
                buses[match[1]].append((int(match[2]), k))
        cursor = 0
        for word in sorted(buses.values(), key=len, reverse=True):
            if len(word) < 2:
                continue
            ordered = list(dict.fromkeys(k for _, k in sorted(word)))
            for k in ordered:
                if k in result:
                    continue
                for i in range(limit):
                    lane = (cursor + i) % limit
                    if lane not in unavailable:
                        result[k] = lane
                        cursor = lane + 1
                        unavailable.add(lane)
                        break
    return result


def guides(pack, seed):
    """Guide two-dimensional spreading with fixed rectangles and via spines.

    Long-lived nets use a common X column strip per region. A distinct Z
    position separates independent vertical nets. Breaking a strip is
    allowed during negotiated repair, but a placed bank tap can never move.
    """
    c = pack.plan.c
    groups = c.physical_groups
    copies = getattr(pack.plan, "copies", {})
    owner = {}
    for k in pack.keys:
        n = k[1]
        while n in copies:
            n = copies[n]
        owner[k] = groups.get(n, 0)
    nx, nz = pack.grid
    anchored = bool(pack.sites)
    centers = None
    if anchored:
        # A fixed memory or register contact cannot be displaced. Bisect
        # by existing pin barycentres, not arbitrary hierarchy order.
        moments = defaultdict(lambda: [[], []])
        for k in pack.keys:
            axis = 1 - k[0] % 2
            points = moments[owner[k]]
            points[axis].append(seed[k])
            if k in pack.left:
                points[1 - axis].append(pack.left[k])
        centers = {g: tuple(sum(v) / len(v) if v else pack.grid[i] / 2
                            for i, v in enumerate(coords)) for g, coords in moments.items()}
    regions = _partition(nx, nz, Counter(owner.values()), centers)
    pack.regions = {r.group: r for r in regions}
    pack.owners = owner
    pack.bus_lanes = _buses(pack)
    pack.spines = {}
    runs = defaultdict(list)
    for k in pack.keys:
        d, n = k
        if d and pack.sources[k] == ((d - 1, n),):
            runs[n].append(k)
    next_site = Counter()
    for keys in sorted(runs.values(), key=len, reverse=True):
        if len(keys) < 3:
            continue
        r = pack.regions[owner[keys[0]]]
        height, width = r.z1 - r.z0, r.x1 - r.x0
        # Fill centre columns in alternating left/right order. Each new
        # strip is opened only after all rows in its predecessor were used.
        rank = next_site[r.group]
        next_site[r.group] += 1
        strip = (rank // height) % width
        delta = (strip + 1) // 2 * (1 if strip % 2 else -1)
        x = r.x0 + (width - 1) // 2 + delta
        z = r.z0 + (rank + height // 2) % height
        if anchored:
            # Assign a nearby service strip on each chunk rather than
            # pulling live ports across unrelated module boundaries.
            xs = [seed[k] for k in keys if k[0] % 2]
            zs = [seed[k] for k in keys if not k[0] % 2]
            if xs:
                x = min(nx - 1, max(0, 8 * round((sum(xs) / len(xs) - 4) / 8) + 4))
            if zs:
                z = round(sum(zs) / len(zs))
        for k in keys:
            if k not in pack.fixed:
                pack.spines[k] = x, z
    result = {}
    for k in pack.keys:
        axis = 1 - k[0] % 2
        r = pack.regions[owner[k]]
        marker = pack.spines.get(k, r.center)[axis]
        # Unpinned combinational input has no register barycentre.
        pull = 0.8 if not anchored else 0.2 if k in pack.spines else 0.04
        x = round(seed[k] * (1 - pull) + pull * marker)
        result[k] = pack.fixed.get(k, pack.bus_lanes.get(k, x))
    return result


def channel_window(pack, k, radius, *, initial):
    """Limit the first pass to the assigned rectangle and shared channels."""
    axis = 1 - k[0] % 2
    end = pack.grid[axis] - 1
    at = pack.coord[k]
    lo, hi = max(0, at - radius), min(end, at + radius)
    if not initial or not hasattr(pack, "regions"):
        return lo, hi
    if k in pack.bus_lanes:
        lane = pack.bus_lanes[k]
        return lane, lane
    if pack.sites:
        # The analytic pass already respected all physical launches. Keep
        # enough room for the clocks and egress when a channel is busy.
        if k in pack.spines and axis == 0:
            spine = pack.spines[k][0]
            return max(lo, min(at - 4, spine - 2)), min(hi, max(at + 4, spine + 2))
        return lo, hi
    if k in pack.spines:
        lane = pack.spines[k][axis]
        return max(0, lane - 1), min(end, lane + 1)
    r = pack.regions[pack.owners[k]]
    a, b = (r.z0, r.z1) if axis else (r.x0, r.x1)
    # Keep the seed feasible at the edge of a neighbouring tile. This
    # permits two distant logic groups to share a single boundary driver.
    return max(lo, min(at, a - 1)), min(hi, max(at, b))


def schedule(c, *, perimeter=False):
    """Place the combinational DAG between physical launches and captures."""
    from . import clustered, compact_schedule
    from .schedule import spread

    if getattr(c, "partition", None):
        return clustered.schedule(c)
    if perimeter:
        # All D taps share an elevation along the fixed register wall.
        # Direct wires have their own horizontal output landing on this face.
        from ..synth.fabric import plan as schedule_plan

        plan = schedule_plan(c, "balanced")
    elif c.next:
        earliest, uses = clustered.dependencies(c)
        depth = max((earliest[n] for n in c.terminals), default=0)
        depth = max(2, depth + depth % 2)
        plan = compact_schedule.schedule(c, earliest, uses, depth)
    else:
        earliest, uses = clustered.dependencies(c)
        # Wires, aliases and constants still need a physically separate
        # output landing. A zero-depth design must not share its input pin.
        depth = max(1, max((earliest[v] for v in c.terminals), default=0))
        levels = spread(c, earliest, uses, depth, proportional=True)
        ends = set(c.terminals)
        rows = [dict.fromkeys(c.sources)] + [{} for _ in range(depth)]
        for n, start in levels.items():
            end = max((levels[v] - 1 for v in uses[n]), default=start)
            if n in ends:
                end = depth
            if start:
                rows[start][n] = c.gates[n]
            for d in range(start + 1, end + 1):
                rows[d][n] = Gate((n,))
        plan = Plan(c, rows, levels, uses, compact=True)
    c.physical_groups = _groups(c)
    return plan


def edge_route(plan, *, source_rows=None, seed=17, iters=200, repair="auto", radius=2):
    """Constrain long links and clock detectors to the west face of the same grid.

    The register wall occupies every other track. Switches and constant taps
    take the remaining lanes in declaration order. Multi-clock banks supply
    their own physical detector and reset clearances.
    """
    from .negotiated import Congested, Packed

    if source_rows is None:
        source_rows = {v: 2 * i for i, v in enumerate(plan.c.state.values())}
        occupied = set(source_rows.values())
        slots = (z for z in range(2 * len(plan.rows[0]) + 1) if z not in occupied)
        for v in plan.rows[0]:
            if v not in source_rows:
                source_rows[v] = next(slots)
    peak, degree = _demand(plan)
    rows = max(max(source_rows.values(), default=0) + 1, 2 * len(plan.c.next))
    side = max(4, ceil(sqrt(peak) * 2.25), degree + 1)
    failure = None
    for attempt in range(4):
        nz = 8 * (ceil(max(side, rows) / 8) + attempt)
        nx = 8 * (ceil(max(side, 2 * rows / 3) / 8) + attempt)
        if max(nx, nz) > 512 or nx * nz * (plan.depth + 1) > 6_000_000:
            raise Capacity("perimeter contacts exceed the native routing capacity")
        try:
            pack = Packed(plan, nx, nz, seed=seed, iters=iters, padding=0,
                          diagnose=True, edge_rows=source_rows)
            pack = legalize(pack, repair=repair, radius=radius, allow_jogs=False)
            pack.validate()
            return pack
        except Congested as exc:
            failure = exc
    raise failure
