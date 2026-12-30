"""Timing-driven local moves on a legal folded channel.

Use the actual tap distances along both planes, not the bounding-box length.
For a fixed lane and bend, the worst prefix and suffix at a launch position
t each have the form max(A+t,B-t). Their sum is convex, so a small set of
integer breakpoints is sufficient on each unobstructed interval. Real clock
insertion, wall eligibility, pads and setup/hold are still checked by LVS.
"""

from __future__ import annotations

from collections import defaultdict
from copy import copy

from ..synth.packing import Span

_ABSENT = -(10**8)


def _bits(a, b):
    return (1 << (b + 1)) - (1 << a)


def _window(mask, lo, hi, end):
    """Free interval containing the mandatory portion of a conductor."""
    if mask & _bits(lo, hi):
        return 1, 0
    left = (mask & ((1 << lo) - 1)).bit_length()
    rest = mask >> (hi + 1)
    return left, (hi + (rest & -rest).bit_length() - 1 if rest else end)


class _Paths:
    def __init__(self, pack, fast):
        self.p = pack
        self.pos = pack.coord
        self.seam = {k: s.launch for k, s in pack.spans.items()}
        self.bend = pack.turn
        cut = min(pack.plan.returns.values(), default=pack.plan.depth)
        self.delay = {k: 2 + abs(s.step) + 2 * (k[0] == cut + 1) for k, s in pack.spans.items()}
        self.starts, self.endpoints = {}, {}
        c = pack.plan.c
        enables = getattr(c, "write_enable", {})
        self.capture = {}
        for name, q in c.state.items():
            d = pack.plan.end(name)
            self.starts[0, q] = 7 if fast else 4 * d + 12 + 4 * (d > cut)
            k = d, c.next[name]
            self.endpoints[k] = pack.left[k]
            self.capture[k] = 2
            if name in enables:
                # The latest launch is at aperture close. Both the data
                # and inhibit must settle before the next opening.
                self.starts[0, q] += 4
                we = d, enables[name]
                self.endpoints[we] = pack.left[we]
                self.capture[k] = self.capture[we] = 5
        self.arr, self.tail = {}, {}
        self.parameters()

    def arc(self, u, v):
        return (
            abs(self.seam[u] - self.pos[v])
            + abs(self.pos[u] - self.seam[v] + self.bend.get(v, 0))
            + self.delay[v]
        )

    def prefix(self, k):
        return max(
            (self.arr[u] + self.arc(u, k) for u in self.p.sources[k]),
            default=self.starts.get(k, _ABSENT),
        )

    def suffix(self, k):
        target = self.endpoints.get(k)
        fixed = abs(self.seam[k] - target) + self.capture[k] if target is not None else _ABSENT
        return max(
            fixed, max((self.arc(k, v) + self.tail[v] for v in self.p.sinks[k]), default=_ABSENT)
        )

    def parameters(self):
        for k in self.p.keys:
            self.arr[k] = self.prefix(k)
        for k in reversed(self.p.keys):
            self.tail[k] = self.suffix(k)

    def worst(self):
        return max(
            (
                self.arr[k] + abs(self.seam[k] - t) + self.capture[k]
                for k, t in self.endpoints.items()
                if self.arr[k] >= 0
            ),
            default=0,
        )


def bounds(pack):
    """Compare the all-fast lower bound with all-observer Q launch delays."""
    return dict(fast_rt=_Paths(pack, True).worst(), column_rt=_Paths(pack, False).worst())


class _Moves(_Paths):
    def __init__(self, pack, fast):
        super().__init__(pack, fast)
        self.rows = defaultdict(int)
        self.occupied = {}
        for k in pack.keys:
            for part in (0, 1):
                if k[0] or part:
                    self.mark(k, part)

    def taps(self, k, part, skip=None):
        neighbors = self.p.sinks[k] if part else self.p.sources[k]
        pts = [self.pos[v] for v in neighbors if v != skip]
        if part and k in self.p.left:
            pts.append(self.p.left[k])
        return pts

    def mark(self, k, part):
        pts = [self.seam[k], *self.taps(k, part)]
        lo, hi = min(pts), max(pts)
        row = k[0], part, self.pos[k]
        bits = _bits(lo, hi)
        if self.rows[row] & bits:
            raise ValueError("transition to occupied channel")
        self.rows[row] |= bits
        self.occupied[k, part] = lo, hi

    def unmark(self, k, part):
        self.rows[k[0], part, self.pos[k]] ^= _bits(*self.occupied[k, part])

    def move(self, k):
        p = self.p
        d = k[0]
        old_x, old_t, old_bend = self.pos[k], self.seam[k], self.bend.get(k, 0)
        end, width = p.grid[d % 2] - 1, p.grid[1 - d % 2] - 1
        lo, hi = (old_x, old_x) if k in p.fixed else (0, width)
        related = []
        for v in p.neighbors(k):
            part = int(v[0] < d)
            if not part:
                if self.bend.get(v) == 1:
                    hi = min(hi, self.seam[v] - 1)
                if self.bend.get(v) == -1:
                    lo = max(lo, self.seam[v] + 1)
            a, b = self.occupied[v, part]
            mask = self.rows[v[0], part, self.pos[v]] ^ _bits(a, b)
            left, right = _window(mask, a, b, width)
            lo, hi = max(lo, left), min(hi, right)
            rem = [self.seam[v], *self.taps(v, part, k)]
            related.append((v, part, min(rem), max(rem)))
        inputs, outputs = self.taps(k, 0), self.taps(k, 1)
        if not outputs:
            return False
        a, b = min(inputs), max(inputs)
        c, e = min(outputs), max(outputs)
        old_delay = self.prefix(k) + self.suffix(k)

        def wire(x, t):
            delta = max(b, t) - min(a, t) + max(e, t) - min(c, t)
            return delta + sum(max(x, v) - min(x, u) for _, _, u, v in related)

        old_wire = wire(old_x, old_t)
        best = old_delay, old_wire, 0
        pick = old_x, old_t, old_bend
        for part in (0, 1):
            self.unmark(k, part)
        for x in range(lo, hi + 1):
            l, r = _window(self.rows.get((d, 0, x), 0), a, b, end)
            q, s = _window(self.rows.get((d, 1, x), 0), c, e, end)
            l, r = max(l, q), min(r, s)
            if l > r:
                continue
            incoming = [
                (self.arr[u] + abs(x - self.seam[u]) + self.delay[k], self.pos[u])
                for u in p.sources[k]
            ]
            outgoing = [
                (
                    self.tail[v] + abs(x - self.seam[v] + self.bend.get(v, 0)) + self.delay[v],
                    self.pos[v],
                )
                for v in p.sinks[k]
            ]
            if k in self.endpoints:
                outgoing.append((self.capture[k], self.endpoints[k]))
            up = max(t - y for t, y in incoming)
            down = max(t + y for t, y in incoming)
            out_up = max(t - y for t, y in outgoing)
            out_down = max(t + y for t, y in outgoing)
            for bend in (-1, 1) if old_bend else (0,):
                begin = max(l, b + 1) if bend == 1 else l
                stop = min(r, a - 1) if bend == -1 else r
                if begin > stop:
                    continue
                first, last = (down - up) // 2 + bend, (out_down - out_up) // 2
                opts = {
                    min(stop, max(begin, y))
                    for y in (old_t, first, first + 1, last, last + 1, a, b, c, e)
                }
                for t in opts:
                    delay = max(up + t - bend, down - t + bend) + max(out_up + t, out_down - t)
                    if delay > best[0]:
                        continue
                    cost = wire(x, t)
                    if cost - old_wire > 2 * (old_delay - delay):
                        continue
                    score = delay, cost, abs(x - old_x) + abs(t - old_t)
                    if score < best:
                        best, pick = score, (x, t, bend)
        for v, part, _, _ in related:
            self.unmark(v, part)
        x, t, bend = pick
        self.pos[k], self.seam[k] = x, t
        if old_bend:
            self.bend[k] = bend
        for v, part, _, _ in related:
            self.mark(v, part)
        for part in (0, 1):
            self.mark(k, part)
        return pick != (old_x, old_t, old_bend)

    def sweep(self, reverse, slack):
        self.parameters()
        limit = self.worst() - slack
        moves = 0
        for k in reversed(self.p.keys) if reverse else self.p.keys:
            if not k[0]:
                continue
            if min(self.arr[k], self.tail[k]) >= 0 and self.arr[k] + self.tail[k] >= limit:
                moves += self.move(k)
            if reverse:
                self.tail[k] = self.suffix(k)
            else:
                self.arr[k] = self.prefix(k)
        return moves

    def finish(self):
        spans = {}
        for k in self.p.keys:
            t = self.seam[k]
            if not k[0]:
                a, b = self.occupied[k, 1]
                spans[k] = Span(a, b, t, t)
                continue
            a, b = self.occupied[k, 0]
            c, d = self.occupied[k, 1]
            spans[k] = Span(min(a, c), max(b, d), t - self.bend.get(k, 0), t)
        self.p.spans = spans
        self.p.length = sum(s.hi - s.lo + 1 for s in spans.values())
        self.p.validate()


def balance(pack, *, fast=True, rounds=6, margin=140):
    """Improve feedback paths on a legal copy. Never change terminal positions."""
    if not pack.plan.c.next:
        raise ValueError("feedback optimization needs registered outputs")
    if type(rounds) is not int or rounds < 1 or type(margin) is not int or margin < 0:
        raise ValueError("expected positive sweeps and nonnegative timing margin")
    pack.validate()
    p = copy(pack)
    p.coord, p.turn = pack.coord.copy(), pack.turn.copy()
    search = _Moves(p, fast)
    before = search.worst()
    moves = 0
    for i in range(rounds):
        changes = search.sweep(i % 2 == 1, margin)
        moves += changes
        if not changes:
            break
    search.finish()
    search.parameters()
    p.path_balance = dict(
        model="folded-feedback-1", fast=fast, moves=moves, before_rt=before, after_rt=search.worst()
    )
    if search.worst() > before:
        raise ValueError("feedback path regression")
    return p
