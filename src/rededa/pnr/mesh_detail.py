"""Integer placement of gate launches and their inverting collector pairs.

Each move charges the change in a whole source tree's projected box and the
dual box at a collector. A separate point-to-point term protects short arcs.
Neither electrically fixed contacts nor clock and storage exclusions can move.
"""

from __future__ import annotations

from array import array
from collections import Counter, defaultdict
from random import Random

from ..synth.packing import Span


_STEPS = ((1, 0), (-1, 0), (0, 1), (0, -1))


class Sites:
    def __init__(self, pack):
        from .mesh_route import _obstacles, contact

        self.pack = pack
        self.nx, self.nz = pack.grid
        self.levels, self.blocked, masks = _obstacles(pack)
        self.closed = {(x, h, z) for x, h, z, kind in masks if kind in (0, 2)}
        self.used = defaultdict(set)
        self.near = defaultdict(Counter)
        self.ends = defaultdict(dict)
        for x, h, z, kind in masks:
            if kind == 0 and x % 2 == z % 2 == 0:
                self.used[h].add((x//2, z//2))
        self.out, self.pin = {}, {}
        for k in pack.keys:
            x, _, z = contact(pack, k)
            u, _, v = contact(pack, k, receive=True)
            self.out[k], self.pin[k] = (x//2, z//2), (u//2, v//2)
            self._mark(k, 1)
        self.initial = self.out.copy()

    def _mark(self, k, change):
        """Occupy the launch, its collector and the pocket used by a side torch."""
        h = k[0]*2
        issue, landing = self.out[k], self.pin[k]
        tiles = [(h, issue)]
        if self.pack.sources[k]:
            tiles.append((h-1, landing))
            if landing != issue:
                tiles.append((h-1, issue))
        if change > 0:
            if self.pack.sinks[k]:
                self.ends[h][issue] = landing
            if self.pack.sources[k]:
                self.ends[h-1][landing] = issue
        else:
            self.ends[h].pop(issue, None)
            self.ends[h-1].pop(landing, None)
        for plane, point in tiles:
            if change > 0:
                if point in self.used[plane]:
                    raise ValueError(f"overlapping physical terminals at {k}")
                self.used[plane].add(point)
            else:
                self.used[plane].remove(point)
            x, z = point
            for dx, dz in _STEPS:
                self.near[plane][x+dx, z+dz] += change

    def _exits(self, x, z, h, opposite, adding=()):
        count = 0
        for dx, dz in _STEPS:
            u, v = x+dx, z+dz
            if (0 <= u < self.nx and 0 <= v < self.nz and (u, v) != opposite
                    and (u, v) not in adding and (u, v) not in self.used[h]
                    and (2*x+dx, h, 2*z+dz) not in self.closed):
                count += 1
        return count

    def _preserves(self, h, adding):
        """A gate cannot consume the last escape of a neighboring fixed landing."""
        for a, b in adding:
            for dx, dz in _STEPS:
                x, z = a+dx, b+dz
                if (x, z) in self.ends[h]:
                    other = self.ends[h][x, z]
                    if self._exits(x, z, h, other, adding) < min(2, self._exits(x, z, h, other)):
                        return False
        return True

    def _terms(self, k):
        """Removing one point from a box leaves a fixed 1-D interval on each axis."""
        sources, sinks = self.pack.sources, self.pack.sinks
        terms = []

        def box(points, weight, receive):
            if points:
                xs, zs = zip(*points, strict=True)
                terms.append(((min(xs), max(xs)), (min(zs), max(zs)), weight, receive))

        box([self.out[a] for a in sources[k]], .75, True)
        box([self.pin[b] for b in sinks[k]], 1., False)
        for a in sources[k]:
            box([self.out[a], *(self.pin[b] for b in sinks[a] if b != k)], 1., True)
            w = .45 * (1.7 if k[0] == a[0]+1 else 1.) / len(sinks[a])**.35
            box([self.out[a]], w, True)
        for b in sinks[k]:
            box([self.pin[b], *(self.out[a] for a in sources[b] if a != k)], .75, False)
            w = .45 * (1.7 if b[0] == k[0]+1 else 1.) / len(sinks[k])**.35
            box([self.pin[b]], w, False)
        return terms

    def move(self, k, *, radius=3, avoid=(), repair=False):
        """Optimize separable coordinate costs before checking coupled clearances."""
        from .mesh_route import _gate_free

        d, n = k
        if not self.pack.sources[k] or k in self.pack.fixed:
            return False
        old = self.out[k], self.pin[k]
        self._mark(k, -1)
        terms = self._terms(k)
        h = 2*d
        best = None
        for step in ((1, -1) if self.pack.plan.rows[d][n].inv else (0,)):
            offset = (0, step) if d % 2 else (step, 0)
            costs = []
            for j, size in enumerate(self.pack.grid):
                here, origin = self.out[k][j], self.initial[k][j]
                bounds = []
                for term in terms:
                    (lo, hi), w, receive = term[j], term[2], term[3]
                    delta = offset[j] if receive else 0
                    bounds.append((lo+delta, hi+delta, w))
                row = []
                for v in range(max(0, here-radius), min(size, here+radius+1)):
                    cost = .09 * (v-origin)**2 + sum(
                        (lo-v if v < lo else v-hi if v > hi else 0)*w for lo, hi, w in bounds
                    )
                    row.append((cost, v))
                costs.append(sorted(row))
            xs, zs = costs
            for xx, x in xs:
                if best and xx+zs[0][0] > best[0]:
                    break
                for zz, z in zs:
                    if best and xx+zz > best[0]:
                        break
                    u, v = x-offset[0], z-offset[1]
                    if (not (0 <= u < self.nx and 0 <= v < self.nz) or (x, z) in avoid
                            or (x, z) in self.used[h] or (x, z) in self.used[h-1]
                            or (u, v) in self.used[h-1]):
                        continue
                    if not _gate_free(k, (x, z), (u, v), self.levels, self.blocked):
                        continue
                    changed = ((x, z), (u, v)) != old
                    fan = self._exits(x, z, h, (u, v)) if self.pack.sinks[k] else 2
                    join = self._exits(u, v, h-1, (x, z))
                    if changed and min(fan, join) < 2:
                        continue
                    crowd = self.near[h][x, z] + self.near[h-1][u, v]
                    if step:
                        crowd += self.near[h-1][x, z]
                    score = xx+zz + (4 if repair else 1.75)*crowd + 4*max(0, 2-min(fan, join))
                    motion = abs(x-old[0][0]) + abs(z-old[0][1])
                    item = score, motion, x, z, u, v, step
                    if best is None or item < best:
                        if changed and (not self._preserves(h, ((x, z),)) or
                                        not self._preserves(h-1, ((x, z), (u, v)))):
                            continue
                        best = item
        if best is not None:
            _, _, x, z, u, v, step = best
            self.out[k], self.pin[k] = (x, z), (u, v)
            lane, t = (x, z) if d % 2 else (z, x)
            self.pack.spans[k] = Span(min(t, t-step), max(t, t-step), t-step, t)
            self.pack.coord[k] = lane
            if step:
                self.pack.turn[k] = step
        self._mark(k, 1)
        return (self.out[k], self.pin[k]) != old

    def tighten(self, turns=4):
        keys = [k for k in self.pack.keys if self.pack.sources[k] and k not in self.pack.fixed]
        rng = Random(self.pack.seed)
        moved = 0
        for _ in range(turns):
            rng.shuffle(keys)
            count = sum(self.move(k) for k in keys)
            moved += count
            if not count:
                break
        return moved

    def escape(self, edge, refused):
        """Relocate free ends of one cut-off arc without moving external pins."""
        moved = 0
        for k in edge:
            if k not in self.pack.fixed and self.pack.sources[k]:
                refused[k].add(self.out[k])
                moved += self.move(k, radius=4, avoid=refused[k], repair=True)
        return moved

    def rehome(self, refused):
        """Free the small set of gate mouths implicated by residual conflicts."""
        from .mesh_route import _volume, contact

        pack = self.pack
        nx, nz, volume = _volume(pack)
        first = array("i", [0]) * volume
        edges = list(pack.mesh)
        conflicts = Counter()

        def hit(x, h, z, number, tree):
            index = (h*nz + z)*nx+x
            earlier = first[index]
            if not earlier:
                first[index] = number
                return
            other = edges[abs(earlier)-1]
            if ((earlier < 0) == (number < 0)) and other[int(earlier < 0)] == tree:
                return
            # Transmitting taps and collector exits compete for the same
            # underlying block, even when one is a mid-segment support.
            choices = []
            for a, b in (other, edges[abs(number)-1]):
                for k in (a, b):
                    if not k[0] or k in pack.fixed:
                        continue
                    u, t, v = contact(pack, k, receive=k == b)
                    distance = abs(x-u) + abs(z-v) + 2*abs(h-t)
                    choices.append((distance, k))
            for distance, k in sorted(choices)[:2]:
                conflicts[k] += max(1, 16-distance)

        for i, ((a, b), path) in enumerate(pack.mesh.items(), 1):
            private = len(pack.sinks[a]) == 1 and len(pack.sources[b]) > 1
            cut = 2*a[0]+1 if private else 2*b[0]-1
            for j, (x, h, z) in enumerate(path):
                number, tree = (i, a) if h < cut else (-i, b)
                hit(x, h, z, number, tree)
                if j and path[j-1][1] == h:
                    u, _, v = path[j-1]
                    width = abs(x-u)+abs(z-v)
                    for t in range(1, width):
                        hit(u+t*(x-u)//width, h, v+t*(z-v)//width, number, tree)
        moved = 0
        for k, _ in conflicts.most_common(24):
            refused[k].add(self.out[k])
            moved += self.move(k, radius=5, avoid=refused[k], repair=True)
        return moved
