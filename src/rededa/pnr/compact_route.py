"""Local three-dimensional routing and compaction on the folded register grid.

Lanes alternate between X and Z. Each has a collector, a drive interval
and a movable launch joining them. After local conflict repair, squeeze
one axis while the other stays fixed. Only overlapping intervals need
separate lanes. Relative Q/D offsets and panel reservations remain exact.
"""

from __future__ import annotations

from collections import defaultdict, deque
from copy import copy
from subprocess import TimeoutExpired

from ..synth import refine
from ..synth.packing import Span
from . import banked, negotiated


class _Order:
    """Integer constraints x[v] >= x[u] + gap, with a feasible starting point."""

    def __init__(self):
        self.original = []
        self.edges = []
        self.floor = []
        self.tail = []

    def var(self, x, *, floor=0, tail=0):
        i = len(self.original)
        self.original.append(x)
        self.floor.append(floor)
        self.tail.append(tail)
        return i

    def gap(self, u, v, delta=1, *, soft=False):
        if self.original[u] + delta > self.original[v]:
            raise ValueError("inconsistent folded lane order")
        if u != v:
            self.edges.append((u, v, delta, soft))

    def cut(self, size, target, directory):
        """Ask for a low-conflict outline. Check every hard arc independently."""
        rows = [f"SHRINK {len(self.original)} {len(self.edges)} {size} {target}"]
        rows.extend(
            f"{x} {floor} {tail}" for x, floor, tail in zip(self.original, self.floor, self.tail)
        )
        rows.extend(f"{u} {v} {d} {int(soft)}" for u, v, d, soft in self.edges)
        answer = refine.solve_cut(("\n".join(rows) + "\n").encode("ascii"), directory)
        if len(answer) != len(self.original) + 1 or not target <= answer[0] <= size:
            raise ValueError("invalid native contraction size")
        width, x = answer[0], answer[1:]
        if any(not lo <= v < width - end for v, lo, end in zip(x, self.floor, self.tail)):
            raise ValueError("native contraction violated a margin")
        if any(x[v] - x[u] < gap - int(soft) for u, v, gap, soft in self.edges):
            raise ValueError("native contraction violated a hard track order")
        return x

    def fit(self, size, *, remove=0, directory=None):
        # Strict gaps usually form a DAG in coordinate order. A Q contact
        # at X+2 also creates zero or negative gaps. Requeue such edges.
        order = sorted(range(len(self.original)), key=self.original.__getitem__)
        cut = self.cut(size, max(2, size - remove), directory) if remove else None
        forward = [[] for _ in order]
        reverse = [[] for _ in order]
        for u, v, gap, soft in self.edges:
            if soft and cut is not None:
                gap = min(gap, cut[v] - cut[u])
            forward[u].append((v, gap))
            reverse[v].append((u, gap))

        def propagate(edges, values, direction):
            todo = deque(order if direction > 0 else reversed(order))
            queued = bytearray([1]) * len(values)
            while todo:
                i = todo.popleft()
                queued[i] = 0
                for j, gap in edges[i]:
                    if (values[j] - values[i]) * direction < gap:
                        values[j] = values[i] + gap * direction
                        if not queued[j]:
                            todo.append(j)
                            queued[j] = 1

        lo = self.floor.copy()
        propagate(forward, lo, 1)
        target = max(v + reserved for v, reserved in zip(lo, self.tail)) + 1
        if target >= size:
            return size, self.original
        hi = [target - reserved - 1 for reserved in self.tail]
        propagate(reverse, hi, -1)
        # Project to the new outline, then resolve displacements from both
        # sides. Flooring the mean of two legal integer placements is legal.
        left = [
            min(b, max(a, round(x * (target - 1) / (size - 1))))
            for a, b, x in zip(lo, hi, self.original)
        ]
        right = left.copy()
        propagate(forward, left, 1)
        propagate(reverse, right, -1)
        return target, [(a + b) // 2 for a, b in zip(left, right)]


def _anchors(pack, axis, order, variables):
    # One row variable for every group of fixed contacts sharing Z.
    # One column variable for every D in a stack, with Q exactly X+2.
    columns = sorted({site[axis] // 2 for site in pack.sites.values()})
    from ..synth.word_gate import anchors as write_anchors, control_offset, data_offset, pitch
    enables = write_anchors(pack.plan.c)
    step = pitch(pack.plan.c) // 2
    gated_rows = {pack.sites[name][1] // 2 for name in enables}
    anchors = {x: order.var(x, tail=(2 if x in gated_rows else 1) if axis else 3)
               for x in columns}
    for a, b in zip(columns, columns[1:]):
        order.gap(anchors[a], anchors[b], 3 if axis else step)
    if not axis:
        for strip in getattr(pack.plan.c, "word_strips", {}).values():
            lane = [anchors[pack.sites[k][0] // 2] for k in strip]
            for a, b in zip(lane, lane[1:]):
                order.gap(b, a, -step)
    left = {}
    state = set()
    for name, site in pack.sites.items():
        q = pack.plan.c.state[name]
        a = getattr(pack.plan, "state_layers", {}).get(q, 0), q
        b = (pack.plan.end(name), pack.plan.c.next[name])
        state.update((a, b))
        u = anchors[site[axis] // 2]
        if name in enables:
            we = (pack.plan.end(name), enables[name])
            state.add(we)
            if axis:
                variables[we] = (u, 2)
            else:
                left[we] = (u, control_offset(pack.plan.c) // 2)
        if axis:
            variables[a] = variables[b] = (u, 0)
        else:
            variables[a] = left[a] = (u, 2)
            left[b] = (u, data_offset(pack.plan.c, name) // 2)

    # Keep external switches between the same bank lanes and preserve
    # their ordered two-track X pitch. Their contact rows begin at Z=8.
    extra = [key for key in pack.left if key not in state]
    positions = pack.fixed if axis else pack.left
    last = None
    for key in sorted(extra, key=positions.__getitem__):
        x = positions[key]
        if getattr(pack.plan.c, "partition", None):
            i = order.var(x, floor=x, tail=pack.grid[axis] - 1 - x)
            variables[key] = (i, 0)
            if not axis:
                left[key] = (i, 0)
            continue
        i = order.var(x, floor=8 if axis else 0)
        variables[key] = (i, 0)
        if not axis:
            left[key] = (i, 0)
        if last is not None:
            order.gap(last, i, 1 if axis else 2)
        last = i
        for column, j in anchors.items():
            if column < x:
                order.gap(j, i, 1 if axis else 2)
            else:
                order.gap(i, j)
    return anchors, left


def _lanes(pack, keys, axis, order, variables):
    # The transverse intervals are fixed. At a given coordinate, the last
    # occupying lane implies all earlier constraints by transitivity.
    skyline = [[None] * pack.grid[1 - axis] for _ in range(2)]
    for key in sorted(keys, key=pack.coord.__getitem__):
        i, offset = variables[key]
        predecessors = set()
        for part, neighbors in enumerate((pack.sources[key], pack.sinks[key])):
            if part == 0 and key[0] == 0:
                continue
            pts = [pack.spans[key].launch, *(pack.coord[v] for v in neighbors)]
            if part and key in pack.left:
                pts.append(pack.left[key])
            lo, end = min(pts), max(pts) + 1
            row = skyline[part]
            predecessors.update(row[lo:end])
            row[lo:end] = [(i, offset)] * (end - lo)
        predecessors.discard(None)
        for j, previous in sorted(predecessors):
            order.gap(j, i, previous - offset + 1, soft=True)


def _taps(pack, keys, order, variables, left):
    # Lanes stay fixed on these stages. Order the two planes separately:
    # drive A may pass the collector of B on different Y coordinates.
    lanes = defaultdict(list)
    for key in keys:
        i, offset = variables[key]
        step = pack.spans[key].step
        if step:
            for source in pack.sources[key]:
                j, delta = variables[source]
                if step > 0:
                    order.gap(j, i, delta - offset + 1)
                else:
                    order.gap(i, j, offset - delta + 1)
        for part, neighbors in enumerate((pack.sources[key], pack.sinks[key])):
            if part == 0 and key[0] == 0:
                continue
            pins = [variables[key], *(variables[v] for v in neighbors)]
            if part and key in left:
                pins.append(left[key])
            start = min(order.original[u] + d for u, d in pins)
            lanes[pack.coord[key], part].append((start, pins))
    for groups in lanes.values():
        groups.sort()
        for (_, a), (_, b) in zip(groups, groups[1:]):
            for u, du in a:
                for v, dv in b:
                    order.gap(u, v, du - dv + 1, soft=True)


def axis_order(pack, axis):
    """Project a legal layout to X (0) or Z (1). Each variable has an offset.

    Adjacent stages use a variable for the lane or launch, respectively.
    All edges must be respected unless followed by a new legalization pass.
    """
    if axis not in (0, 1):
        raise ValueError("expected X or Z axis")
    order = _Order()
    variables = {}
    anchors, left = _anchors(pack, axis, order, variables)
    for key in pack.keys:
        if key not in variables:
            x = pack.coord[key] if key[0] % 2 != axis else pack.spans[key].launch
            variables[key] = order.var(x), 0
    for d, row in enumerate(pack.plan.rows):
        keys = ((d, n) for n in row)
        if d % 2 != axis:
            _lanes(pack, keys, axis, order, variables)
        else:
            _taps(pack, keys, order, variables, left)

    return order, variables, left, anchors


def apply_axis(pack, axis, variables, left, anchors, new, *, width=None, validate=True):
    """Reconstruct contacts after a single-axis move in routing grid units."""
    if axis not in (0, 1):
        raise ValueError("expected X or Z axis")
    if width is None:
        width = pack.grid[axis]
    if validate and any(type(v) is not int or not 0 <= v < width for v in new):
        raise ValueError("coordinate outside the folded-grid outline")
    q = copy(pack)
    q.grid = (pack.grid[0], width) if axis else (width, pack.grid[1])
    q.sites = {}
    for name, old in pack.sites.items():
        xy = list(old)
        xy[axis] = 2 * new[anchors[old[axis] // 2]]
        q.sites[name] = tuple(xy)
    q.left = pack.left.copy() if axis else {k: new[i] + d for k, (i, d) in left.items()}
    q.coord = {
        k: new[i] + d if k[0] % 2 != axis else pack.coord[k] for k, (i, d) in variables.items()
    }
    q.fixed = {k: q.coord[k] for k in pack.fixed}
    q.spans = {}
    for key, old in pack.spans.items():
        i, delta = variables[key]
        t = old.launch if key[0] % 2 != axis else new[i] + delta
        pts = [t, t - old.step, *(q.coord[v] for v in q.neighbors(key))]
        if key in q.left:
            pts.append(q.left[key])
        q.spans[key] = Span(min(pts), max(pts), t - old.step, t)
    q.length = sum(s.hi - s.lo + 1 for s in q.spans.values())
    if validate:
        for key, span in q.spans.items():
            if span.hi >= q.grid[key[0] % 2]:
                raise ValueError("contact outside the folded-grid outline")
            if span.step and any(
                (span.launch - q.coord[v]) * span.step <= 0 for v in q.sources[key]
            ):
                raise ValueError("axis move crossed an inverting collector")
        q.validate()
    return q


def _squeeze_axis(pack, axis, *, remove=0, directory=None):
    order, variables, left, anchors = axis_order(pack, axis)
    width, new = order.fit(pack.grid[axis], remove=remove, directory=directory)
    if width >= pack.grid[axis]:
        return pack
    return apply_axis(pack, axis, variables, left, anchors, new, width=width, validate=not remove)


def _tighten(pack, directory, polish_rounds):
    current = pack
    for axis in (0, 1):
        current = _squeeze_axis(current, axis)
    return (
        polish(current, directory=directory, rounds=polish_rounds)
        if polish_rounds
        else copy(current)
    )


def squeeze(pack, *, directory=None, polish_rounds=3):
    """Compact a legal layout without mutating the input or moving clock boundaries."""
    pack.validate()
    if hasattr(pack.plan.c, "physical_groups") or getattr(pack.plan.c, "write_enable", None):
        # The frame, register contacts and their enable offsets are fixed.
        # Only improve the legal routes inside the selected rectangle.
        return (
            polish(pack, directory=directory, rounds=polish_rounds)
            if polish_rounds else copy(pack)
        )
    if not pack.sites or pack.front or getattr(pack.plan.c, "program", None):
        return copy(pack)
    if pack.lamp_panel not in (None, "4x6"):
        return copy(pack)
    current = _tighten(pack, directory, polish_rounds)
    rounds = getattr(pack, "cut_rounds", 0)
    if not rounds:
        return current
    current.cut_rounds = 0
    return contract(current, rounds, directory=directory, polish_rounds=polish_rounds)


def _target(pack, remove, directory):
    """Contract X and Z independently, then combine the two speculative placements."""
    x, z = (
        _squeeze_axis(pack, axis, remove=amount, directory=directory)
        for axis, amount in enumerate(remove)
    )
    q = copy(pack)
    q.grid = (x.grid[0], z.grid[1])
    q.sites = {name: (x.sites[name][0], z.sites[name][1]) for name in pack.sites}
    q.left, q.fixed = x.left.copy(), z.fixed.copy()
    q.coord = {k: (x if k[0] % 2 else z).coord[k] for k in pack.keys}
    # Both axes can have changed around the same crossing. Use only the
    # lane and launch as a warm start. Never accept this unchecked geometry.
    q.spans = {k: (z if k[0] % 2 else x).spans[k] for k in pack.keys}
    return q


def _steps(pack):
    """Count actual collector and drive distances separately in track units."""
    if hasattr(pack, "mesh"):
        from .mesh_route import steps
        return steps(pack)
    total = sum(len(path) - 1 - (path[-1][0] - path[0][0])
                for path in getattr(pack, "jogs", {}).values())
    for k, span in pack.spans.items():
        for part, pins in enumerate((pack.sources[k], pack.sinks[k])):
            if part == 0 and k[0] == 0:
                continue
            points = [span.launch, *(pack.coord[t] for t in pins)]
            if part and k in pack.left:
                points.append(pack.left[k])
            total += max(points) - min(points)
    return total


def _chunk_envelope(grid):
    # One routing track spans two blocks. This is an outline estimate.
    # Final physical chunk occupancy includes pads and empty corner cells.
    x, z = grid
    return ((x + 7) // 8) * ((z + 7) // 8)


def contract(pack, rounds, *, directory=None, remove=None, polish_rounds=3):
    """Test a smaller die and keep the legal incumbent if repairs erase the gain.

    A cut minimizes the number of broken interval orders for one track
    removal. Cross-axis conflicts still need the coupled physical router.
    Clock terminals and switch positions remain hard constraints throughout.
    """
    from .track_split import split

    if type(rounds) is not int or not 1 <= rounds <= 50000:
        raise ValueError("contraction requires 1..50000 iterations")
    nx, nz = pack.grid
    if max(pack.grid) > 512 or nx * nz * (pack.plan.depth + 1) > 6_000_000:
        return pack
    if not pack.sites or pack.front:
        return pack
    if getattr(pack.plan.c, "program", None) or pack.lamp_panel not in (None, "4x6"):
        return pack
    if remove is None:
        # Try about a tenth of each dimension, with an extra row of
        # headroom on the axis that also serves the clock phase split.
        remove = (round(nx / 10) + 1, max(1, round(nz / 10) - 1))
    if len(remove) != 2 or any(type(k) is not int or k < 0 for k in remove):
        raise ValueError("expected two nonnegative track counts")
    directory = directory or refine.ROOT / "build/bin"
    incumbent = copy(pack)
    report = dict(operation="mincut", rounds=rounds, grid=pack.grid, accepted=False)
    incumbent.history = [*getattr(pack, "history", ()), report]
    try:
        trial = _target(pack, remove, directory)
        if trial.grid == pack.grid:
            report.update(reason="no slack", rounds=0)
            return incumbent
        report["grid"] = trial.grid
        limits = {}
        for k, x in trial.coord.items():
            if k in trial.fixed:
                continue
            lo, hi = max(0, x - 20), min(trial.grid[1 - k[0] % 2] - 1, x + 20)
            for t in trial.neighbors(k):
                if t in trial.left:
                    lo = max(lo, min(trial.left[t] - 2, x))
                    hi = min(hi, max(trial.left[t] + 2, x))
            limits[k] = lo, hi
        step = refine.Pass(
            *trial.grid,
            pack.seed,
            rounds,
            escape=0,
            heat=4,
            quiet_skip=100,
            history_divisor=4,
            exchange_radius=4,
            reheat_period=15,
            relay_radius=6,
            preserve_launch=True,
        )
        refine.compact(trial, directory, (step,), limits=limits, allow_congested=True, timeout=1800)
        report.update(incidences=trial.collisions, length=trial.length)
        if trial.collisions > max(128, 4 * sum(remove)):
            report["reason"] = "residual congestion"
            return incumbent
        if trial.collisions:
            trial = split(trial, ordered=True)
            trial.split_count += getattr(pack, "split_count", 0)
        trial = _tighten(trial, directory, polish_rounds)
    except (negotiated.Congested, TimeoutExpired) as exc:
        report["reason"] = type(exc).__name__
        return incumbent
    trial.validate()
    report.update(
        final_grid=trial.grid,
        before_steps=_steps(pack),
        after_steps=_steps(trial),
        before_chunk_envelope=_chunk_envelope(pack.grid),
        after_chunk_envelope=_chunk_envelope(trial.grid),
    )
    a, b = trial.grid
    if (
        a * b >= nx * nz
        or report["after_steps"] > report["before_steps"]
        or report["after_chunk_envelope"] > report["before_chunk_envelope"]
    ):
        report["reason"] = "outline or wire cost"
        return incumbent
    report["accepted"] = True
    trial.history = incumbent.history
    return trial


def _growth(pack, axis, hits, radius):
    """Insert lanes under persistent conflicts while keeping each Q/D pair rigid."""
    width = pack.grid[axis]
    # A widened Q--D site would move the pin relative to its tile.
    pinned = (
        {t for x, _ in pack.sites.values() for t in (x // 2, x // 2 + 1)} if axis == 0 else set()
    )
    pressure = [0] * (width - 1)
    for key, _, _ in hits:
        if key[0] % 2 == axis:
            continue
        middle = pack.coord[key]
        for x in range(max(0, middle - radius), min(width - 1, middle + radius)):
            pressure[x] += 2 * radius + 2 - abs(2 * middle - 2 * x - 1)
    candidates = [i for i, w in enumerate(pressure) if w and i not in pinned]
    count = [0] * (width - 1)
    if candidates:
        # An eight-track band is one chunk at pitch two. Diminishing returns
        # near a new gap spread successive insertions across the busiest lanes.
        budget = min(8, 512 - width, (len(hits) + 11) // 12)
        for _ in range(budget):

            def score(i):
                nearby = range(max(0, i - radius + 1), min(width - 1, i + radius))
                occupied = sum(count[j] * (radius - abs(j - i)) for j in nearby)
                return pressure[i] / (radius + occupied) ** 1.6

            count[max(candidates, key=score)] += 1
    remap = [0]
    for extra in count:
        remap.append(remap[-1] + 1 + extra)
    return remap


def _open_channels(pack, radius):
    """Redistribute slack near actual conflicts before the next negotiated pass."""
    from .legalize import conflicts

    hits = conflicts(pack)
    maps = [_growth(pack, a, hits, radius) for a in (0, 1)]
    nx, nz = (m[-1] + 1 for m in maps)
    if (nx, nz) == pack.grid or nx * nz * (pack.plan.depth + 1) > 6_000_000:
        return
    pack.coord = {k: maps[1 - k[0] % 2][x] for k, x in pack.coord.items()}
    pack.fixed = {k: pack.coord[k] for k in pack.fixed}
    pack.left = {k: maps[0][x] for k, x in pack.left.items()}
    pack.sites = {k: (2 * maps[0][x // 2], 2 * maps[1][z // 2]) for k, (x, z) in pack.sites.items()}
    pack.grid = (nx, nz)


def _passes(iters):
    """Bound the search budget, retaining a final fine-radius repair pass."""
    initial = ((24, 24, 0, 30, 8), (80, 85, 3, 40, 5))
    for radius, rounds, swap, quiet, history in initial:
        budget = min(iters, rounds)
        yield radius, budget, swap, quiet, history, 0
        iters -= budget
        if not iters:
            return
    if iters >= 350:
        for radius, scale, band in ((24, 5, 0), (20, 3, 5)):
            rounds = iters // scale
            yield radius, rounds, 5, 70, 4, band
            iters -= rounds
        yield 16, iters, 5, 70, 4, 4
    else:
        yield 24, iters, 5, 70, 4, 0


def _array_passes(iters):
    # Keep template contacts close to their own bit slices while unrelated
    # gates fan out. Release the templates after the first two sweeps.
    for radius, budget, swap, quiet, history, band, local in (
        (42, 20, 0, 30, 8, 0, 3),
        (80, 75, 3, 70, 5, 0, 12),
        (30, 160, 5, 70, 4, 0, 30),
        (24, 260, 5, 70, 4, 5, 24),
        (18, iters, 5, 70, 4, 4, 18),
    ):
        rounds = min(iters, budget)
        yield radius, rounds, swap, quiet, history, band, local
        iters -= rounds
        if not iters:
            return


def route(pack, iters, *, directory=None):
    """Negotiate coupled routes in place. Leave any final splits to the caller."""
    if type(iters) is not int or not 1 <= iters <= 50000:
        raise ValueError("compact routing requires 1..50000 iterations")
    directory = directory or refine.ROOT / "build/bin"
    from .weave3 import channel_window, guides

    if getattr(pack, "sparse", False):
        from .mesh_route import route as mesh_route
        return mesh_route(pack, iters, directory=directory)
    pack.coord = banked.seed(pack)
    placed = hasattr(pack.plan.c, "physical_groups")
    if placed:
        pack.coord = guides(pack, pack.coord)
    if placed or getattr(pack.plan.c, "partition", None):
        from .field_place import spread
        steps = min(230, 24 + len(pack.keys) // 40)
        pack.coord = spread(pack, pack.coord, steps=steps, coupled=0.22)
    pack.history = []
    anchors = getattr(pack, "word_anchors", ())
    dense_array = bool(anchors) and len(pack.keys) > 4000
    # Once local negotiation has had a full pass budget, further rounds
    # attack an explicit smaller outline. Tiny tail budgets stay local.
    pack.cut_rounds = iters - 1185 if dense_array and iters >= 1300 else 0
    passes = (
        _array_passes(iters - pack.cut_rounds)
        if dense_array
        else ((*step, step[0]) for step in _passes(iters))
    )
    index = 0
    for radius, rounds, swap, quiet, history, band, local in passes:
        if band and not placed and len(pack.keys) > 4000 and not getattr(pack.plan.c, "program", None):
            _open_channels(pack, band)
            index += 1
        nx, nz = pack.grid
        limits = {}
        for k, x in pack.coord.items():
            if k in pack.fixed or any(t in pack.left for t in pack.neighbors(k)):
                continue
            reach = local if k in anchors else radius
            limits[k] = channel_window(pack, k, reach, initial=not index)
        step = refine.Pass(
            nx,
            nz,
            (pack.seed + index) & 0x7FFFFFFF,
            rounds,
            escape=pack.escape,
            heat=10 if not index and not dense_array else 6,
            quiet_skip=quiet,
            exchange_radius=swap,
            history_divisor=history,
            reheat_period=15,
            relay_radius=8,
        )
        refine.compact(pack, directory, (step,), limits=limits, allow_congested=True, timeout=1800)
        pack.history.append(
            dict(
                grid=pack.grid,
                operation="compact",
                radius=radius,
                template_radius=local,
                seed=step.seed,
                rounds=rounds,
                incidences=pack.collisions,
                length=pack.length,
            )
        )
        if not pack.collisions:
            break
        index += 1


def polish(pack, *, directory=None, rounds=3):
    """Shorten legal runs using their full rectangular detours as routing windows."""
    nx, nz = pack.grid
    if max(pack.grid) > 512 or nx * nz * (pack.plan.depth + 1) > 6_000_000:
        return copy(pack)
    q = copy(pack)
    q.coord = pack.coord.copy()
    step = refine.Pass(nx, nz, pack.seed, rounds, escape=0, relay_radius=5, preserve_launch=True)
    refine.compact(q, directory or refine.ROOT / "build/bin", (step,), timeout=1800)
    q.length = sum(s.hi - s.lo + 1 for s in q.spans.values())
    return q
