"""Resolve residual conflicts by splitting only the congested folded lanes.

Each conductor has two independently occupied intervals (collector / drive).
Keep separated interval pairs on a lane, color overlaps onto ordered sister
lanes, and re-solve the two coordinate axes as precedence graphs. Shared Q/D
sites retain the paired offsets and minimum pitches. There is no Cartesian search over voxel paths.
"""

from collections import defaultdict, deque
from copy import copy
from .legalize import conflicts
from ..synth.packing import Span
from .negotiated import Congested


def _align_tracks(original, earliest, links):
    """Move unconstrained rails with their neighboring stretched planes.

    A split on one layer can push an entire row of gates to the right. Its
    predecessor and successor may still be at their old coordinates. Compute
    the latest legal position on the *same* outline, then use the same
    horizontal/vertical displacement for contacts where there is slack.
    """
    def axis(key):
        if key[0] == -3:
            return key[1]  # register column / row anchor
        if key[0] == -2:
            return 0  # fixed X contact
        if key[0] == -1:
            return key[1] % 2  # launch transverse to this layer's tracks
        return 1 - key[0] % 2

    maxima = [0, 0]
    offsets = [defaultdict(int), defaultdict(int)]
    for k, value in original.items():
        a = axis(k)
        maxima[a] = max(maxima[a], earliest[k])
        offsets[a][value] = max(offsets[a][value], earliest[k] - value)
    for row in offsets:
        shift = 0
        for value in sorted(row):
            shift = row[value] = max(shift, row[value])
    prior = defaultdict(list)
    for k, edges in links.items():
        for neighbor, delta in edges.items():
            prior[neighbor].append((k, delta))
    latest = {k: maxima[axis(k)] for k in original}
    q = deque(sorted(prior, key=earliest.get, reverse=True))
    queued = set(q)
    while q:
        k = q.popleft()
        queued.remove(k)
        for v, delta in prior[k]:
            limit = latest[k] - delta
            if latest[v] > limit:
                latest[v] = limit
                if v not in queued:
                    q.append(v)
                    queued.add(v)
    for k, value in original.items():
        earliest[k] = min(latest[k], value + offsets[axis(k)][value])


def split(pack, *, ordered=False):
    """Return a legal copy or raise Congested without touching the seed.

    On large banks keep each disjoint group on one track and order all
    groups in a plane up front. This uses more space than adding only the
    violated inequalities, but avoids a cascade of new conflicts as each
    split moves the terminals of the adjacent planes.
    """
    by_lane = defaultdict(list)
    spans = {}
    for key in pack.keys:
        pos = pack.coord[key]
        by_lane[key[0], pos].append(key)
        origin = pack.spans[key].launch
        parts = []
        for part, neighbors in enumerate((pack.sources[key], pack.sinks[key])):
            points = [origin] + [pack.coord[n] for n in neighbors]
            if part and key in pack.left:
                points.append(pack.left[key])
            parts.append((min(points), max(points)))
        spans[key] = parts
    tracks = {}
    same = []
    extra = 0
    for (d, pos), items in sorted(by_lane.items()):
        # Contacts may share a lane only if both planes are disjoint.
        groups = []
        for key in sorted(items, key=lambda k: (k not in pack.fixed, spans[k][1], spans[k][0], k)):
            for group in groups:
                if all(
                    all(hi < lo2 or hi2 < lo for (lo, hi), (lo2, hi2) in zip(spans[key], spans[v]))
                    for v in group
                ):
                    break
            else:
                group = []
                groups.append(group)
            group.append(key)
        extra += len(groups) - 1
        for idx, group in enumerate(groups):
            slot = (d, pos, idx)
            for key in group:
                tracks[key] = slot if ordered else (*slot, key[1])
            if len(group) > 1:
                same.append(group)
    original = {track: track[1] for track in tracks.values()}
    fixed = {}
    edges = defaultdict(set)

    def before(a, b):
        if a == b:
            raise Congested("cannot split a shared endpoint")
        edges[a].add(b)

    if ordered:
        previous = None
        for slot in sorted(original):
            if previous is not None and slot[0] == previous[0]:
                before(previous, slot)
            previous = slot

    def constant(value):
        k = (-2, value)
        fixed[k] = original[k] = value
        return k

    for k, v in pack.fixed.items():
        fixed[tracks[k]] = v

    def launch(k):
        return (-1, *k)

    for k in pack.keys:
        u = launch(k)
        original[u] = pack.spans[k].launch
        if k[0] == 0 and k in pack.left:
            fixed[u] = pack.left[k]
        step = pack.spans[k].step
        if step:
            for a in pack.sources[k]:
                if step > 0:
                    before(tracks[a], u)
                else:
                    before(u, tracks[a])

    def points(k, part):
        terms = [launch(k)] + [tracks[v] for v in (pack.sinks[k] if part else pack.sources[k])]
        if part and k in pack.left:
            terms.append(constant(pack.left[k]))
        return terms

    for group in same:
        for part in (0, 1):
            if part == 0 and group[0][0] == 0:
                continue
            by_position = sorted(group, key=lambda k: spans[k][part])
            prev = None
            for k in by_position:
                ends = points(k, part)
                if prev is not None:
                    for a in prev:
                        for b in ends:
                            before(a, b)
                prev = ends
    # Compress by propagating nonnegative shifts. Maintain the pitch of
    # register rows and columns, including their fixed two-track D/Q offset.
    links = defaultdict(dict)

    def gap(a, b, n):
        links[a][b] = max(links[a].get(b, -(10**8)), n)

    for a, vs in edges.items():
        for b in vs:
            gap(a, b, 1)
    axes = [{}, {}]

    def anchor(axis, value):
        var = (-3, axis, value)
        original[var] = value
        axes[axis][value] = var
        return var

    for k, value in fixed.items():
        a = anchor(int(k[0] >= 0), value)
        gap(k, a, 0)
        gap(a, k, 0)
    for x, z in pack.sites.values():
        a = anchor(0, x // 2)
        b = anchor(0, x // 2 + 2)
        gap(b, a, -2)
        anchor(1, z // 2)
    for axis in axes:
        values = sorted(axis)
        for a, b in zip(values, values[1:]):
            gap(axis[a], axis[b], b - a)
    earliest = original.copy()
    q = deque(links)
    queued = set(q)
    bound = max(pack.grid) + extra + 2
    for iteration in range(128):
        while q:
            k = q.popleft()
            queued.remove(k)
            for v, delta in links[k].items():
                new = earliest[k] + delta
                if new <= earliest[v]:
                    continue
                if new > bound:
                    raise Congested("no space within the split-track bound")
                earliest[v] = new
                if v not in queued:
                    queued.add(v)
                    q.append(v)
        if ordered and iteration == 0:
            _align_tracks(original, earliest, links)
            q = deque(sorted(links, key=earliest.get))
            queued = set(q)
            continue
        trial = copy(pack)

        def move(axis, x):
            return earliest[axes[axis][x]]

        trial.sites = {
            k: (move(0, x // 2) * 2, move(1, z // 2) * 2) for k, (x, z) in pack.sites.items()
        }
        trial.left = {k: move(0, x) for k, x in pack.left.items()}
        trial.fixed = {k: move(1, z) for k, z in pack.fixed.items()}
        trial.coord = {k: earliest[u] for k, u in tracks.items()}
        trial.spans = {}
        grid = list(pack.grid)
        for k in pack.keys:
            axis = int(k[0] % 2 == 0)
            at = earliest[launch(k)]
            step = pack.spans[k].step
            grid[axis] = max(grid[axis], trial.coord[k] + 1)
            grid[1 - axis] = max(grid[1 - axis], at + 1)
            pts = [at, at - step] + [trial.coord[v] for v in pack.neighbors(k)]
            if k in trial.left:
                pts.append(trial.left[k])
            trial.spans[k] = Span(min(pts), max(pts), at - step, at)
        for x, z in trial.sites.values():
            grid[0] = max(grid[0], x // 2 + 4)
            grid[1] = max(grid[1], z // 2 + 2)
        trial.grid = tuple(grid)
        hits = conflicts(trial)
        if not hits:
            break
        for a, b, _ in hits:
            u, v = sorted([tracks[a], tracks[b]])
            gap(u, v, 1)
            if u not in queued:
                q.append(u)
                queued.add(u)
    else:
        raise Congested("split ordering iteration limit")
    trial.split_rounds = iteration + 1
    trial.validate()
    trial.collisions = 0
    trial.length = sum(s.hi - s.lo + 1 for s in trial.spans.values())
    trial.split_count = extra
    return trial
