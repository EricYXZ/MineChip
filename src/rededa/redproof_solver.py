"""A small Boolean solver and a separate resolution checker for redstone miters.

Clause IDs are zero-based. A proof step names one conflicting clause and
the ordered list of implication clauses used to remove literals from it.
Replay derives the new clause by resolution, without the searcher's trail,
watch lists, activity scores, branch choices, or reported result.
"""

from __future__ import annotations

from heapq import heapify, heappop, heappush
from time import monotonic


_HEAP_MIN_VARS = 160


def check_deadline(deadline):
    if monotonic() >= deadline:
        raise TimeoutError("RedProof time budget exhausted")


def derive(clauses, chain, *, deadline=None):
    """Check one resolution chain. The inputs must have exactly one pivot."""
    if not isinstance(chain, list) or len(chain) < 2:
        raise ValueError("invalid RedProof resolution chain")
    if any(type(i) is not int or not 0 <= i < len(clauses) for i in chain):
        raise ValueError("invalid RedProof clause reference")

    def parent(i):
        row = clauses[i]
        literals = set(row)
        if any(type(v) is not int or not v or -v in literals for v in row):
            raise ValueError("invalid or tautological resolution parent")
        return literals

    left = parent(chain[0])
    for j, i in enumerate(chain[1:]):
        if deadline is not None and j % 256 == 0:
            check_deadline(deadline)
        right = parent(i)
        pivot = 0
        for literal in right:
            if -literal in left:
                if pivot:
                    raise ValueError("multiple resolution pivots")
                pivot = literal
        if not pivot:
            raise ValueError("missing resolution pivot")
        # Remove one polarity from each parent *before* their union.
        # Discarding both polarities on the merged set can turn a
        # tautology resolved with a satisfiable unit into false.
        left.remove(-pivot)
        right.remove(pivot)
        left.update(right)
    return tuple(left)


class _CutLimit(Exception):
    """A speculative internal equivalence exceeded its local proof budget."""


class CutProver:
    """Construct optional implicates using only existing cone clauses.

    Candidate pairs are merely hints. For x == y prove both x -> y and
    y -> x, by refuting each bad assignment on a slice of the original
    formula. Discharge the temporary units before publishing any clause.
    Even after slicing, every emitted step still uses the original clause
    numbering and can be replayed by the ordinary resolution checker.
    """

    def __init__(self, rows, definitions, deadline, emit):
        self.rows = rows
        self.definitions = definitions
        self.deadline = deadline
        self.emit = emit
        self.links = {}
        self.goal_clause = len(rows) - 1

    def _slice(self, roots, depth):
        # The first attempt treats previously linked pairs as free but
        # equal inputs. Opening another layer restores dependencies such
        # as the relation of an adder's propagate and generate signals.
        roots = tuple(map(abs, roots))
        limit = 384
        if not depth:
            # A flat n-input gate and its binary reference can need n pairs
            # of already linked inputs and n-1 intermediate gates, even at
            # depth zero. Keep exploratory deeper slices at the old bound.
            width = max(len(self.definitions[r][0]) for r in roots)
            if width >= 128:
                limit = min(1024, 3 * width + 16)
        pending = [(r, depth) for r in roots]
        seen = {}
        clauses = {}
        while pending:
            v, remaining = pending.pop()
            if remaining <= seen.get(v, -1):
                continue
            seen[v] = remaining
            if len(seen) > limit:
                return None
            if v in self.links and v not in roots:
                for cid in self.links[v]:
                    clauses[cid] = None
                if not remaining:
                    continue
                remaining -= 1
            pins, defining = self.definitions[v]
            for cid in defining:
                clauses[cid] = None
            pending.extend((abs(pin), remaining) for pin in pins)
        return list(clauses)

    def _refute(self, indices, assumptions):
        # Variables are local to this small solver. A resolution chain
        # needs only clause IDs, so the renumbering leaves no proof state.
        names = {}

        def rename(lit):
            var = names.setdefault(abs(lit), len(names) + 1)
            return var if lit > 0 else -var

        local = [tuple(map(rename, self.rows[i])) for i in indices]
        local.extend((rename(v),) for v in assumptions)
        trace = []

        def record(row):
            if len(trace) >= 160:
                raise _CutLimit
            trace.append(row)

        try:
            model = Prover(len(names), local, self.deadline, record).solve()
        except _CutLimit:
            return None
        if model is not None:
            # This may be a spurious difference at an unconstrained cut.
            # Never report a sliced model as an implementation witness.
            return None
        if not trace or trace[-1][0] != "empty":
            raise ValueError("incomplete RedProof cut derivation")

        # Only the final level-zero conflict resolves with temporary
        # hypothesis units. Omit those parents, leaving their negations
        # in the implicate. Re-derive every remaining step on the full
        # formula and accept only a subclause of the intended implication.
        origin = indices + [None] * len(assumptions)
        for step in trace[:-1]:
            parents = [origin[i] for i in step if origin[i] is not None]
            if len(parents) == 1:
                origin.append(parents[0])
                continue
            clause = derive(self.rows, parents, deadline=self.deadline)
            origin.append(len(self.rows))
            self.rows.append(clause)
            self.emit(parents)
        result = origin[trace[-1][1]]
        if result is None or not set(self.rows[result]) <= {-a for a in assumptions}:
            raise ValueError("undischarged RedProof cut assumptions")
        return result

    def prove(self, goal, candidates):
        """Try to close this goal. Unclosed goals still need ordinary search."""
        for x, y in candidates:
            check_deadline(self.deadline)
            previous = None
            for depth in (0, 1, 2, 3, 4, 8):
                indices = self._slice((x, y), depth)
                if indices is None or indices == previous:
                    break
                previous = indices
                a = self._refute(indices, (x, -y))
                if a is None:
                    continue
                b = self._refute(indices, (-x, y))
                if b is not None:
                    self.links[x] = (a, b)
                    self.links.setdefault(abs(y), ())
                    break
        if self.links:
            indices = self._slice((goal,), 0)
            if indices is not None:
                result = self._refute([*indices, self.goal_clause], ())
                if result is not None:
                    self.emit(["empty", result])
                    return True
        return False


class Prover:
    """Conflict-driven search for one connected output or flip-flop D cone."""

    def __init__(self, n, clauses, deadline, emit):
        self.n = n
        self.deadline = deadline
        self.emit = emit
        self.clauses = [list(row) for row in clauses]
        self.value = [0] * (2 * n + 1)
        self.level = [0] * (n + 1)
        self.reason = [-1] * (n + 1)
        self.phase = [-v for v in range(n + 1)]
        self.activity = [0.0] * (n + 1)
        self._choices = None
        self.watches = [[] for _ in self.value]
        self.binary = [[] for _ in self.value]
        self.trail = []
        self.limits = []
        self.head = 0
        self.decisions = 0
        self.conflicts = 0
        self.steps = 0
        self.bump = 1.0

    def _watch(self, cid):
        c = self.clauses[cid]
        if len(c) == 2:
            a, b = c
            self.binary[a].append((b, cid))
            self.binary[b].append((a, cid))
        elif len(c) >= 3:
            self.watches[c[0]].append(cid)
            self.watches[c[1]].append(cid)

    def _assign(self, lit, reason):
        var = abs(lit)
        self.level[var] = len(self.limits)
        self.reason[var] = reason
        self.trail.append(lit)
        self.phase[var] = lit
        self.value[lit] = 1
        self.value[-lit] = -1

    def _propagate(self):
        value = self.value
        while self.head < len(self.trail):
            if self.head % 512 == 0:
                check_deadline(self.deadline)
            false = -self.trail[self.head]
            self.head += 1
            for lit, cid in self.binary[false]:
                if value[lit] < 0:
                    return cid
                if not value[lit]:
                    self._assign(lit, cid)
            pending = self.watches[false]
            i = 0
            while i < len(pending):
                cid = pending[i]
                row = self.clauses[cid]
                if row[0] == false:
                    row[0], row[1] = row[1], false
                if value[row[0]] > 0:
                    i += 1
                    continue
                for j in range(2, len(row)):
                    if value[row[j]] >= 0:
                        row[1], row[j] = row[j], false
                        self.watches[row[1]].append(cid)
                        pending[i] = pending[-1]
                        pending.pop()
                        break
                else:
                    if value[row[0]] < 0:
                        return cid
                    self._assign(row[0], cid)
                    i += 1
        return None

    def _analyze(self, conflict):
        # Resolve in reverse trail order up to the first implication point.
        # Level-zero literals stay explicit in learned clauses. They too must
        # be discharged by a proof step before we can claim contradiction.
        current = len(self.limits)
        learned = set(self.clauses[conflict])
        chain = [conflict]
        count = sum(self.level[abs(lit)] == current for lit in learned)
        target = int(bool(current))
        cursor = len(self.trail)
        while count > target:
            cursor -= 1
            if cursor < 0:
                raise ValueError("missing implication in RedProof search")
            if not cursor % 1024:
                check_deadline(self.deadline)
            pivot = self.trail[cursor]
            if -pivot not in learned:
                continue
            cid = self.reason[abs(pivot)]
            if cid < 0:
                raise ValueError("invalid implication in RedProof search")
            chain.append(cid)
            learned.remove(-pivot)
            count -= 1
            for lit in self.clauses[cid]:
                if lit != pivot and lit not in learned:
                    learned.add(lit)
                    count += self.level[abs(lit)] == current
        row = sorted(learned, key=lambda x: (self.level[abs(x)], abs(x)), reverse=True)
        if len(chain) == 1:
            return conflict, row
        self.emit(chain)
        self.steps += 1
        index = len(self.clauses)
        self.clauses.append(row)
        self._watch(index)
        return index, row

    def _rewind(self, to):
        start = self.limits[to]
        del self.limits[to:]
        # Keep lazy duplicates bounded, even across long backjump sequences.
        if self._choices is not None and len(self._choices) + len(self.trail) - start > 2 * self.n:
            self._choices = None
        for lit in self.trail[start:]:
            self.value[lit] = self.value[-lit] = 0
            if self._choices is not None:
                # Conflict bumps affect assigned variables only. Publish each
                # new score when that variable becomes eligible again.
                i = abs(lit)
                heappush(self._choices, (-self.activity[i], i))
        del self.trail[start:]
        self.head = start

    def _decide(self):
        if self.n >= _HEAP_MIN_VARS:
            # The old scan picks the lowest variable ID on ties. Keep that
            # exact ordering and read the latest saved phase at decision time.
            if self._choices is None:
                self._choices = [
                    (-self.activity[i], i) for i in range(1, self.n + 1) if not self.value[i]
                ]
                heapify(self._choices)
            while self._choices:
                score, i = self._choices[0]
                if not self.value[i] and self.activity[i] == -score:
                    return self.phase[i]
                heappop(self._choices)
            return 0

        # Small speculative cuts often need only a handful of decisions.
        best = -1
        pick = 0
        for i in range(1, self.n + 1):
            if not self.value[i] and self.activity[i] > best:
                best = self.activity[i]
                pick = self.phase[i]
        return pick

    def solve(self):
        """Return a total signed assignment, or emit an empty-clause proof."""
        check_deadline(self.deadline)
        for cid, row in enumerate(self.clauses):
            if not row:
                self.emit(["empty", cid])
                return None
            if len(row) == 1:
                lit = row[0]
                if self.value[lit] < 0:
                    index, _ = self._analyze(cid)
                    self.emit(["empty", index])
                    return None
                if not self.value[lit]:
                    self._assign(lit, cid)
            else:
                for lit in row:
                    self.activity[abs(lit)] += 0.01
                self._watch(cid)
        while True:
            check_deadline(self.deadline)
            cid = self._propagate()
            if cid is not None:
                self.conflicts += 1
                index, row = self._analyze(cid)
                if not row:
                    self.emit(["empty", index])
                    return None
                for lit in row:
                    self.activity[abs(lit)] += self.bump
                self.bump *= 1.06
                if self.bump > 1e80:
                    self.activity = [a * 1e-80 for a in self.activity]
                    self.bump *= 1e-80
                    self._choices = None
                self._rewind(self.level[abs(row[1])] if len(row) > 1 else 0)
                self._assign(row[0], index)
            else:
                decision = self._decide()
                if not decision:
                    return self.value
                self.decisions += 1
                self.limits.append(len(self.trail))
                self._assign(decision, -1)
