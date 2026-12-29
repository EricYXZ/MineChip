"""Integer separation for the two-plane redstone channel router.

A rule is a disjunction of strict cuts, max(L) < min(R). Coordinates are
bounded integers, not Boolean threshold variables. One rule represents a
torch dogleg, or all four legal ways to separate two conductor intervals.
The negotiated placement supplies preferences, never mandatory equalities.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from time import monotonic


Side = tuple[int, ...]
Cut = tuple[Side, Side]
Move = tuple[Side, bool, int]


@dataclass(slots=True)
class _Frame:
    checkpoint: int
    moves: list[Move]
    failed: int


class TrackConstraints:
    """Sparse incremental problem. Each solve may reuse the previous witness."""

    def __init__(self, deadline: float, *, max_nodes: int | None = None):
        self.deadline = deadline
        if max_nodes is not None and (type(max_nodes) is not int or max_nodes < 1):
            raise ValueError("expected a positive track search budget")
        self.max_nodes = max_nodes
        self.low = []
        self.high = []
        self.pref = []
        self.rules = []
        self.watch = []
        self.nodes = 0
        self.backjumps = 0
        self.impact = None

    def var(self, low: int, high: int, preferred: int) -> int:
        if low > high:
            raise ValueError("empty coordinate domain")
        i = len(self.pref)
        self.low.append(low)
        self.high.append(high)
        self.pref.append(min(high, max(low, preferred)))
        self.watch.append([])
        return i

    def disjoin(self, *choices: Cut) -> None:
        """Keep a rule only where the original domains leave a real decision."""
        alternatives = []
        involved = set()
        for a, b in choices:
            left, right = tuple(dict.fromkeys(a)), tuple(dict.fromkeys(b))
            if not left or not right:
                raise ValueError("empty interval in separation")
            if not set(left).isdisjoint(right):
                continue
            if max(self.low[i] for i in left) >= min(self.high[i] for i in right):
                continue
            if max(self.high[i] for i in left) < min(self.low[i] for i in right):
                return
            alternatives.append((left, right))
            involved.update(left)
            involved.update(right)
        rule = len(self.rules)
        self.rules.append(tuple(alternatives))
        for i in involved:
            if self.low[i] < self.high[i]:
                self.watch[i].append(rule)

    def solve(self, preferred=None):
        """Return legal coordinates or None for an exhausted search.

        A budget overrun is distinct from an infeasibility result. Trial
        restrictions have a private trail and never constrain the next solve.
        """
        self.check_time()
        return _Search(self, self.pref if preferred is None else preferred).solve()

    def check_time(self):
        if self.max_nodes is not None and self.nodes > self.max_nodes:
            raise TimeoutError("native track legalization node budget")
        if monotonic() >= self.deadline:
            raise TimeoutError("native track legalization time budget")


class _Search:
    def __init__(self, problem, preferred):
        self.problem = problem
        self.lo = problem.low.copy()
        self.hi = problem.high.copy()
        self.preferred = preferred
        self.values = list(preferred)
        if len(self.values) != len(self.lo) or any(
            not a <= x <= b for x, a, b in zip(self.values, self.lo, self.hi)
        ):
            raise ValueError("starting coordinates outside domain")
        # A bound's reason is a bitset of the search decisions sufficient
        # for that bound. Physical constants have an empty reason.
        self.why_lo = [0] * len(self.lo)
        self.why_hi = [0] * len(self.hi)
        self.trail = []
        self.pending = deque(range(len(problem.rules)))
        self.queued = bytearray([1]) * len(problem.rules)
        self.unsatisfied = set()

    def _notify(self, i):
        for key in self.problem.watch[i]:
            if not self.queued[key]:
                self.pending.append(key)
                self.queued[key] = 1

    def _tighten(self, i, lower, bound, reason):
        limits, why = (self.lo, self.why_lo) if lower else (self.hi, self.why_hi)
        if (lower and limits[i] >= bound) or (not lower and limits[i] <= bound):
            return
        self.trail.append((i, lower, limits[i], why[i], self.values[i]))
        limits[i], why[i] = bound, reason
        self.values[i] = min(self.hi[i], max(self.lo[i], self.preferred[i]))
        self._notify(i)

    def _rewind(self, size):
        while len(self.trail) > size:
            i, lower, limit, why, value = self.trail.pop()
            if lower:
                self.lo[i], self.why_lo[i] = limit, why
            else:
                self.hi[i], self.why_hi[i] = limit, why
            self.values[i] = value
            self._notify(i)

    def _propagate(self):
        """A single possible ordering forces all of its endpoint bounds."""
        ticks = 0
        while self.pending:
            if ticks % 128 == 0:
                self.problem.check_time()
            ticks += 1
            key = self.pending.popleft()
            self.queued[key] = 0
            failed = 0
            live = 0
            satisfied = False
            for left, right in self.problem.rules[key]:
                a = max(left, key=self.lo.__getitem__)
                b = min(right, key=self.hi.__getitem__)
                if self.lo[a] >= self.hi[b]:
                    failed |= self.why_lo[a] | self.why_hi[b]
                    continue
                if max(self.values[i] for i in left) < min(self.values[i] for i in right):
                    satisfied = True
                live += 1
                if live == 1:
                    only = (left, right, a, b)
                elif satisfied:
                    break
            if not live:
                return failed
            if live == 1:
                left, right, a, b = only
                for i in left:
                    self._tighten(i, False, self.hi[b] - 1, failed | self.why_hi[b])
                for i in right:
                    self._tighten(i, True, self.lo[a] + 1, failed | self.why_lo[a])
            if satisfied:
                self.unsatisfied.discard(key)
            else:
                self.unsatisfied.add(key)
        return None

    def _branch(self, key):
        """Split at the overlap, without enumerating coordinates or voxels.

        For any integer t, max(L) < min(R) implies max(L) < t or
        min(R) > t. Put t inside the current overlap so either alternative
        moves at least one endpoint. Enforcing a whole side at once also
        handles a collector whose many taps occupy the same track.
        """
        moves = {}
        failed = 0
        for left, right in self.problem.rules[key]:
            a = max(left, key=self.lo.__getitem__)
            b = min(right, key=self.hi.__getitem__)
            if self.lo[a] >= self.hi[b]:
                failed |= self.why_lo[a] | self.why_hi[b]
                continue
            x = max(self.values[i] for i in left)
            z = min(self.values[i] for i in right)
            t = (x + z) // 2
            if self.lo[a] < t:
                moves[left, False, t - 1] = 0
            else:
                failed |= self.why_lo[a]
            if self.hi[b] > t:
                moves[right, True, t + 1] = 0
            else:
                failed |= self.why_hi[b]

        def cost(move):
            group, lower, bound = move
            shift = touch = 0
            for i in group:
                delta = bound - self.values[i] if lower else self.values[i] - bound
                if delta > 0:
                    shift += delta
                    touch += len(self.problem.watch[i])
            if self.problem.impact is not None:
                hits, added = self.problem.impact(self.values, group, lower, bound)
                return hits, shift, added, touch
            return shift, touch

        # Prefer to clear the affected planes first, then minimize movement.
        return _Frame(len(self.trail), sorted(moves, key=cost, reverse=True), failed)

    def solve(self):
        stack = []
        while True:
            conflict = self._propagate()
            if conflict is None:
                if not self.unsatisfied:
                    return self.values
                # Prefer a cut with fewer alternatives, then the newest cut.
                key = min(self.unsatisfied, key=lambda k: (len(self.problem.rules[k]), -k))
                stack.append(self._branch(key))
            else:
                while stack:
                    frame = stack[-1]
                    bit = 1 << (len(stack) - 1)
                    self._rewind(frame.checkpoint)
                    if not conflict & bit:
                        # A different cluster of channels failed. Trying
                        # other exits of this same gate cannot affect it.
                        self.problem.backjumps += 1
                    else:
                        frame.failed |= conflict ^ bit
                        if frame.moves:
                            break
                        conflict = frame.failed
                    stack.pop()
                if not stack:
                    return None
            self.problem.nodes += 1
            self.problem.check_time()
            group, lower, bound = stack[-1].moves.pop()
            bit = 1 << (len(stack) - 1)
            for i in group:
                self._tighten(i, lower, bound, bit)
