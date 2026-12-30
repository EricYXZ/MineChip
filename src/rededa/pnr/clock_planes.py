"""Fold pruned H-tree forks together, keeping real locks and their original RT.

A vertical inversion costs a full torch update on both edges of every
clock cycle. An X fork and its Z children can often all leave one solid
on the same plane. Move their common lift ahead of the fork, leaving the
number of inversions on every individual path unchanged.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from copy import copy

from . import forest, htree


def enabled(pack):
    """Only the compact native mesh reserves both axes in physical coordinates."""
    c = getattr(getattr(pack, "plan", None), "c", None)
    return (getattr(pack, "sparse", False) and getattr(pack, "planar_clock", True)
            and getattr(c, "register_pitch", 8) == 6 and getattr(c, "cluster_cover", None) == "native"
            and getattr(c, "partition", None) is not None)


def adjustment_limit(p, geometry, room):
    """Bound extra RT requested by storage for a zero-approach compute tree.

    The ring can sit on the low array plane or feed it through the isolated
    wall. With the wall, moving the ring inboard consumes only existing
    slack. Lowering it adds delay to the compute side. The earliest upper
    aperture therefore uses the highest ring position and the direct lead.
    Without the wall, use the fastest possible rail span for the compute
    side and ordinary level lines for the lower side. This also covers
    archives with different horizontal trunks.
    """
    from . import fast_trunk, near_place

    pack = p.pack
    if not getattr(pack.plan.c.partition, "banks", ()):
        return room
    if not getattr(pack, "areas", None):
        # Mesh validation on replay precedes attachment of read contacts.
        # Reconstruct only the immutable master positions and clock pins.
        q = copy(p)
        q.pack = copy(pack)
        q.pack.areas = near_place.regions(pack.plan.c, (*pack.grid, pack.columns))
        p = q
    tiers, ax, az, _, _, _ = geometry
    word_rt, _ = fast_trunk._tier_delays(p, tiers)
    fixed = 4 + ax.cost + az.cost + 5 + word_rt
    low = p.base + near_place.bank_floor(p.pack) - 4
    top = tiers[-1][1]
    worst = 0
    for inlet in {ax.location, forest.plan(ax.leaves).location}:
        for north in (-6, -4):
            spans = (abs(inlet - ax.location), az.location - north - 4)
            if spans[1] < 2:
                continue
            try:
                lower = fast_trunk._bank_minimum(p, (inlet, low, north), False)
            except ValueError:
                # This inlet cannot make a legal positive-phase connection.
                return room
            direct = fixed + (top - low - 2) // 2 + sum(fast_trunk.span_delay(n) for n in spans)
            # Every supported compute floor is at or below base - 6.
            wall = fixed + 2 + (top - p.base + 6) // 2 + sum(htree.stages(n) for n in spans)
            worst = max(worst, lower - direct, lower + fast_trunk._DESCENT_RT - wall)
    return min(room, worst)


def _scratch(p):
    q = copy(p)
    q.blocks, q.tags, q.classes = {}, {}, {}
    q.phase_heights, q.phase_residual = {}, {}
    if hasattr(q, "clock_corridors"):
        del q.clock_corridors
    return q


def _orders(ax, az, order):
    """Try alternate first axes and the original order, retaining the final Z arm."""
    variants = [tuple(axis for axis, _ in order)]
    for first in ("X", "Z"):
        left = {"X": ax.height, "Z": az.height - 1}
        next_axis = first
        path = []
        while left["X"] or left["Z"]:
            if not left[next_axis]:
                next_axis = "X" if next_axis == "Z" else "Z"
            left[next_axis] -= 1
            path.append(next_axis)
            next_axis = "X" if next_axis == "Z" else "Z"
        variants.append((*path, "Z"))
    for axes in dict.fromkeys(variants):
        yield tuple((axis, old[1]) for axis, old in zip(axes, order, strict=True))


def _axes(p, ax, az):
    """Prefer nested children when the frozen root and delay still fit."""
    from .fast_trunk import balanced_axes

    yield ax, az
    sites = tuple(p.pack.sites.values())
    try:
        x = htree.plan_axis(ax.leaves, {u + 7 for u, _ in sites}, nested_root=ax.location)
        z = htree.plan_axis(az.leaves, {v + 1 for _, v in sites}, surface=True,
                            nested_root=az.location)
        nested = balanced_axes(x, z, ax.cost + az.cost - x.cost - z.cost)
    except ValueError:
        return
    if nested != (ax, az):
        yield nested


class _Tree:
    """Record the actual pruned and delay-adjusted legs, including skipped levels."""

    def __init__(self, center, top):
        self.center, self.top = center, top
        self.origins = {center: -1}
        self.legs = []
        self.after = defaultdict(list)

    def lift(self, _p, start, steps):
        end = start[0], start[1] + 2 * steps, start[2]
        self.origins[end] = self.origins[start]
        return end

    def wire(self, _p, start, end, delay):
        if start == end:
            return
        edge = len(self.legs)
        parent = self.origins[start]
        self.after[parent].append(edge)
        self.origins[end] = edge
        self.legs.append((start, end, delay))

    def terminals(self, taps, raised):
        """Move the final shared inversion up the tree for south-fed FFs.

        A signal coming from the north needs the lane occupied by the
        master phase diode. Leave that approach and each word edge
        detector at the original elevation. Heights change by exactly
        one standing inversion, never by an adjustable timing estimate.
        """
        self.targets = {}
        for pin, point in taps.items():
            edge = self.origins[point]
            x, y, z = point
            if raised and z == pin[1] + 1 and self.legs[edge][0][2] > z:
                point = taps[pin] = x, y + 2, z
            self.targets[edge] = point

    def assign(self, blocks, sites):
        """Pack from the locks down. Keep space for each bed and every rising fork."""
        ceiling = self.top + 2
        blocked = {(x, z) for x, y, z in blocks if ceiling - 1 <= y <= ceiling}
        upper = {(x, z) for x, y, z in blocks if ceiling + 1 <= y <= ceiling + 2}
        for x, z in sites:
            # Keep the complete D/slave row and every strong power
            # neighbor of its trapdoor free, including on other shelves.
            upper.update((x + step, z) for step in range(2, 8))
            upper.update(((x + 7, z + 1), (x + 6, z + 1), (x + 8, z + 1), (x + 7, z + 2)))
        self.heights = {}
        occupied = defaultdict(lambda: ceiling + 4)
        for i in sorted(range(len(self.legs)), key=lambda i: -self.legs[i][0][1]):
            (x, y, z), (u, _, v), _ = self.legs[i]
            n = abs(u - x) + abs(v - z)
            dx, dz = (u - x) // n, (v - z) // n
            cells = [(x + dx * j, z + dz * j) for j in range(n + 1)]
            highest = ceiling if blocked.isdisjoint(cells) else ceiling - 2
            if highest == ceiling and upper.isdisjoint(cells):
                highest += 2
            h = min(highest, min(occupied[pt] for pt in cells) - 2,
                    min((self.heights[j] for j in self.after[i]),
                        default=self.targets[i][1] if i in self.targets else ceiling + 2))
            if h < y:
                raise ValueError("no legal plane below a crossing clock arm")
            self.heights[i] = h
            # Siblings can draw from the same solid. Its incoming arm
            # owns the junction, leaving no second driver at that point.
            for pt in cells[1:]:
                occupied[pt] = h
        if not self.after[-1]:
            raise ValueError("empty pruned clock tree")

    def room(self, edge=-1):
        """Common adjustable delay over the particular occupied subtree."""
        budgets = []
        for child in self.after[edge]:
            a, b, delay = self.legs[child]
            length = abs(a[0] - b[0]) + abs(a[2] - b[2])
            budgets.append(4 * htree.stages(length) - delay + self.room(child))
        return min(budgets, default=0)

    def emit(self, p, edge=-1, at=None, extra=0):
        if at is None:
            at = self.center
        if not self.after[edge]:
            end = self.targets[edge]
            if extra or end != forest.rise(p, at, (end[1] - at[1]) // 2):
                raise ValueError("misaligned compact clock terminal")
            return end
        for child in sorted(self.after[edge], key=self.heights.get):
            _, b, delay = self.legs[child]
            y = self.heights[child]
            if y < at[1]:
                raise ValueError("clock arm crosses the incoming stem")
            at = forest.rise(p, at, (y - at[1]) // 2)
            end = b[0], y, b[2]
            length = abs(end[0] - at[0]) + abs(end[2] - at[2])
            amount = min(extra, 4 * htree.stages(length) - delay)
            htree._line(p, at, end, delay + amount)
            self.emit(p, child, end, extra - amount)
        return at


def _candidate(p, center, ax, az, order, pins, sites, top, *, raised):
    q = _scratch(p)
    tree = _Tree(center, top)
    taps = htree.branches(q, center, ax, az, order, pins, top, compact=True,
                          lift=tree.lift, wire=tree.wire)
    tree.terminals(taps, raised)
    forest.phases(q, taps, top=top + 4, sites=sites)
    tree.assign(q.blocks, p.pack.sites.values())
    q.tag, q.role = "CLK.H", "clock"
    q.solid(center, "clock")
    x, y, z = tree.emit(q)
    if any((x, h, z) in q.blocks for h in range(y + 1, top + 9)):
        raise ValueError("upper clock shaft crosses a phase splitter")
    # The switched part of a level diode has one directed fanout. A
    # torch also updates the neighbors of each of its six neighbors.
    cost = sum(7 if raw.startswith(("redstone_torch", "redstone_wall_torch"))
               else int(raw.startswith("repeater")) for raw in q.blocks.values())
    label = "".join(axis for axis, _ in order)
    return (cost, len(q.blocks), label), tree, taps, q.phase_residual


def emit(p, center, ax, az, order, pins, sites, top, balance_rt, max_balance):
    """Use the same nominal packing in the occupancy pass and the final layout.

    Slower bank clocks may request additional RT at final assembly. Retune
    the frozen legs in that case. If the shortened arms cannot cover every
    possible adjustment, reserve the original geometry as a fallback too.
    """
    best = None
    for x, z in _axes(p, ax, az):
        for pattern in _orders(x, z, order):
            for raised in (False, True):
                try:
                    trial = _candidate(p, center, x, z, pattern, pins, sites, top, raised=raised)
                except ValueError:
                    continue
                if best is None or trial[0] < best[0]:
                    best = trial
    if best is None:
        return None
    (_, _, axes), tree, taps, residual = best
    room = tree.room()
    if room < balance_rt:
        return None
    if room < max_balance and hasattr(p, "clock_corridors"):
        original = _scratch(p)
        original.clock_corridors = p.clock_corridors
        old = htree.branches(original, center, ax, az, order, pins, top, compact=True)
        forest.phases(original, old, top=top + 4, sites=sites)
        p.clock_corridors.update(original.blocks)
    stem = tree.emit(p, extra=balance_rt)
    p.phase_residual.update(residual)
    layers = Counter(y - top for y in tree.heights.values())
    return stem, taps, dict(axes=axes, arms_by_plane=sorted(layers.items()))
