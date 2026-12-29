"""Bounded native multi-output remapping for Weave AND/NAND collectors.

Each signed function in the cut can have several legal implementations.
A cover may use divisors from different native mappings, including an
opposite-phase collector already needed by another output. Gates with
equal *full* vectors can be shared. There are no sampled don't-cares.
This is an additional source of candidates, never a physical signoff.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import chain, combinations
from math import sqrt

from .. import fabric, optimize, rtl, selection

MODES = ("refine-1", "refine-2")
# Limit exponential truth lanes, quadratic pair enumeration, and local
# visits independently. No global recursion settings or wall-clock cutoff.
_MAX_LEAVES = 12
_MAX_NODES = 128
_MAX_CLASSES = 512  # includes both phases
_MAX_TERMS = 12000
_MAX_MOVES = 1800


class _Budget(Exception):
    pass


class _Pool:
    def __init__(self, g, fanin):
        self.g, self.fanin = g, fanin
        self.lanes = selection._lanes(g)
        self.full = mask = self.lanes[1]
        self.idx = {0: -1, mask: 1}
        self.values = {1: mask, -1: 0}
        self.fixed = {1: 1, -1: 0}  # signed class -> positive physical pin
        self.eq = defaultdict(dict)  # insertion-ordered sets of candidate cuts
        self.term_count = 0
        self.seeds = []
        self.src = {}
        for name, node in chain(g.inputs.items(), g.state_bits.items()):
            t = self.name(self.lanes[node])
            self.fixed[t] = node
            self.src[name] = t
        self.sinks = None

    def name(self, word):
        if word not in self.idx:
            if len(self.idx) >= _MAX_CLASSES:
                raise _Budget
            t = len(self.idx) // 2 + 1
            self.idx[word] = t
            self.idx[self.full ^ word] = -t
            self.values[t], self.values[-t] = word, self.full ^ word
        return self.idx[word]

    def add(self, t, pins, inv=False):
        """Install both exits of one collector as explicit alternatives."""
        p = tuple(sorted(set(pins) - {1}))
        if not p or len(p) > self.fanin or -1 in p or abs(t) == 1:
            return
        for target, negative in ((t, inv), (-t, not inv)):
            if target in self.fixed or target in p or (len(p) == 1 and not negative):
                continue
            key = p, negative
            if key not in self.eq[target]:
                self.eq[target][key] = None
                self.term_count += 1
                if self.term_count > _MAX_TERMS:
                    raise _Budget

    def product(self, *xs):
        w = self.full
        for v in xs:
            w &= self.values[v]
        t = self.name(w)
        self.add(t, xs)
        return t

    def xor(self, x, y):
        t = self.name(self.values[x] ^ self.values[y])
        for a, b, neg in ((x, y, False), (x, -y, True)):
            left, right = self.product(a, b), self.product(-a, -b)
            self.add(-t if neg else t, (-left, -right))
        return t

    def seed(self, c):
        m = {v: self.src[k] for table in (c.inputs, c.state) for k, v in table.items()}
        m.update({i: 1 if b else -1 for i, b in c.ties.items()})
        choose = {}
        for v, gate in c.gates.items():
            pins = tuple(m[i] for i in gate.args)
            a = self.product(*pins)
            t = m[v] = -a if gate.inv else a
            if t not in self.fixed and t not in choose:
                choose[t] = tuple(sorted(set(pins) - {1})), gate.inv
        sinks = tuple(m[c.outputs[k]] for k in self.g.outputs) + tuple(
            m[c.next[k]] for k in self.g.next_bits
        )
        self.check(sinks)
        self.sinks = sinks
        self.seeds.append(choose)

    def check(self, sinks):
        expected = chain(self.g.outputs.values(), self.g.next_bits.values())
        if any(
            self.values[t] != self.lanes[v]
            for t, v in zip(sinks, expected, strict=True)
        ):
            raise ValueError("native refinement seed differs from the RTL graph")

    def cross(self):
        """Find exact two-pin implementors across previously unrelated covers."""
        roots = tuple(self.values)[2:]
        for t in roots:
            self.add(t, (-t,), True)
        for a, b in combinations(roots, 2):
            if a == -b:
                continue
            w = self.values[a] & self.values[b]
            if w and w in self.idx and w != self.values[a] and w != self.values[b]:
                self.add(self.idx[w], (a, b))

    def affine(self):
        # Find common PI pairs in XOR regions; non-XOR terms end a region.
        # A set is only a hint for adding divisors. The true values of both
        # exits are computed anew, including phase, before they enter the pool.
        g = self.g
        sets = {1: set()}
        uses = []
        for i, (op, args) in g.nodes.items():
            if op == "IN":
                sets[i] = {self.idx[self.lanes[i]]}
            elif op == "XOR":
                sets[i] = sets[abs(args[0])] ^ sets[abs(args[1])]
            elif op == "OR":
                uses.extend(sets[abs(v)] for v in args)
                sets[i] = set()
        uses.extend(
            sets[abs(v)] for v in chain(g.outputs.values(), g.next_bits.values())
        )
        parts = [x.copy() for x in uses if len(x) > 1]
        for a, b in sorted(
            {pair for s in parts for pair in combinations(sorted(s), 2)}
        ):
            self.xor(a, b)
        costs = Counter()
        while any(len(x) > 1 for x in parts):
            pairs = Counter(p for s in parts for p in combinations(sorted(s), 2))
            a, b = min(
                pairs,
                key=lambda p: (
                    -pairs[p],
                    max(costs[v] for v in p),
                    sum(costs[v] for v in p),
                    p,
                ),
            )
            t = self.xor(a, b)
            costs[t] = max(costs[a], costs[b]) + 1
            for s in parts:
                if a in s and b in s:
                    s.difference_update((a, b))
                    s.symmetric_difference_update((t,))

    def fill(self, depth):
        """Find multi-pin products by covering every off-set assignment.

        Every divisor is true over the entire on-set. The uncovered part
        of the off-set must vanish before accepting a product.
        """
        roots = tuple(self.values)[2:]
        for t in roots:
            if not depth.get(t):
                continue
            on = self.values[t]
            free = [
                p
                for p in roots
                if depth.get(p, _MAX_CLASSES) < depth[t] and on & self.values[p] == on
            ]
            if len(free) < 3:
                continue
            free = sorted(
                free, key=lambda p: (depth[p], self.values[p].bit_count(), p)
            )[:32]
            for seed in [None, *free[:6]]:
                pins = [] if seed is None else [seed]
                rest = self.full ^ on if seed is None else self.values[seed] ^ on
                while rest and len(pins) < self.fanin:
                    v = min(
                        free,
                        key=lambda p, rest=rest: (
                            (self.values[p] & rest).bit_count(),
                            depth[p],
                            p,
                        ),
                    )
                    if rest & self.values[v] == rest:
                        break
                    rest &= self.values[v]
                    pins.append(v)
                if rest or len(pins) < 3:
                    continue
                for p in pins.copy():
                    w = self.full
                    for a in pins:
                        if a != p:
                            w &= self.values[a]
                    if w == on:
                        pins.remove(p)
                self.add(t, pins)

    def shortest(self):
        """First fully available cut gives a lower bound on arrival layer."""
        depth = dict.fromkeys(self.fixed, 0)
        req = defaultdict(list)
        missing = Counter()
        for t, options in self.eq.items():
            for choice in options:
                pins, _ = choice
                for p in pins:
                    req[p].append((t, choice))
                missing[t, choice] = len(pins)
        queue = list(depth)
        for p in queue:
            for key in req[p]:
                t, _ = key
                if t in depth:
                    continue
                missing[key] -= 1
                if not missing[key]:
                    depth[t] = 1 + depth[p]
                    queue.append(t)
        return depth

    def flow(self, depth, refs):
        """Share area over the preceding cover's actual references."""
        cost = dict.fromkeys(self.fixed, 0)
        sol = {}
        for t in sorted(depth, key=depth.get):
            if t in cost:
                continue
            best = (float("inf"),)
            for pins, inv in self.eq[t]:
                if all(p in cost for p in pins):
                    score = (
                        1
                        + 0.65 * len(pins)
                        + sum(cost[p] + (depth[t] - 1 - depth[p]) * 0.5 for p in pins)
                    )
                    best = min(best, (score, pins, inv))
            score, pins, inv = best
            cost[t] = score / max(1, refs[t])
            sol[t] = pins, inv
        return sol

    def reach(self, choose):
        """Retain a topological realization. Reject cycles such as dual inversions."""
        seen = {}
        active = set()

        def resolve(t):
            if t in self.fixed or t in seen:
                return True
            if t in active or t not in choose:
                return False
            active.add(t)
            pins, inv = choose[t]
            for p in pins:
                if not resolve(p):
                    return False
            seen[t] = pins, inv
            active.remove(t)
            return True

        for t in self.sinks:
            if not resolve(t):
                return None
        return seen

    def emit(self, plan):
        g = self.g
        c = fabric.Circuit(g.inputs.copy(), g.state_bits.copy(), g.clock)
        assigned = self.fixed.copy()
        used = set(self.sinks)
        fresh = max(g.nodes) + 1
        for t, (pins, inv) in plan.items():
            assigned[t] = fresh
            c.gates[fresh] = fabric.Gate(tuple(sorted(assigned[p] for p in pins)), inv)
            used.update(pins)
            fresh += 1
        for k in (-1, 1):
            if k in used:
                c.ties[assigned[k]] = assigned[k]
        ends = iter(assigned[t] for t in self.sinks)
        c.outputs = {k: next(ends) for k in g.outputs}
        c.next = {k: next(ends) for k in g.next_bits}
        return selection._clean(c) if c.next else c

    def trials(self, objective):
        self.affine()
        self.cross()
        depth = self.shortest()
        self.fill(depth)
        depth = self.shortest()
        refs = Counter()
        seeds = self.seeds.copy()
        for _ in range(2):
            speed = self.flow(depth, refs)
            plan = self.reach(speed)
            if plan:
                seeds.append(speed)
                refs = Counter(p for pins, _ in plan.values() for p in pins)
        trials = []
        for seed in seeds:
            plan = self.reach(seed)
            if plan:
                c = self.emit(plan)
                trials.append((_rate(c, objective), c, plan))
        if not trials:
            return []
        starts = sorted(trials, key=lambda x: x[0])
        chosen = []
        for _, _, plan in [starts[0], *trials[len(self.seeds) :], *starts[1:]]:
            if plan in chosen:
                continue
            chosen.append(plan)
            if len(chosen) == 3:
                break
        moves = 0
        for plan in chosen:
            best = _rate(self.emit(plan), objective)
            for sweep in range(2):
                improved = False
                for t in list(reversed(plan)) if sweep == 0 else list(plan):
                    if t not in plan:
                        continue
                    assign = {**speed, **plan}
                    baseline = plan[t]

                    def order(step, plan=plan):
                        pins, _ = step
                        missing = sum(
                            p not in self.fixed and p not in plan for p in pins
                        )
                        return (
                            missing,
                            max(depth.get(p, _MAX_CLASSES) for p in pins),
                            len(pins),
                            pins,
                        )

                    for opt in sorted(self.eq[t], key=order)[:6]:
                        if opt == baseline:
                            continue
                        assign[t] = opt
                        new = self.reach(assign)
                        if new is None:
                            continue
                        moves += 1
                        if moves > _MAX_MOVES:
                            return trials
                        c = self.emit(new)
                        score = _rate(c, objective)
                        if score < best:
                            best = score
                            plan = new
                            improved = True
                            trials.append((score, c, plan))
                if not improved:
                    break
        return trials


def _estimate(p):
    # Both projections count real relay entries. These are strictly pre-route
    # estimates; exact die bounds, active blocks and arrival times require LVS.
    count = sum(map(len, p.rows))
    peak = max(map(len, p.rows))
    taps = Counter(
        (k, x)
        for k, row in enumerate(p.rows)
        for cell in row.values()
        if cell
        for x in cell.args
    )
    maxfan = max(taps.values(), default=1)
    grid = max(4, round(sqrt(peak) * 1.95), maxfan + 1)
    area = (2 * grid + 5) * (2 * grid - 1)
    height = 10 + 4 * p.depth
    links = sum(taps.values())
    cost = 5 * count + 5 * links + 2 * sum(t * t for t in taps.values())
    return {
        "area": area,
        "volume": area * height,
        "blocks": cost,
        "active": cost / 2,
        "delay_rt": 5 * p.depth + grid * 2 + 4,
    }


def _rate(c, objective):
    return min(
        optimize.score(_estimate(fabric.plan(c, late)), objective)
        for late in (False, True)
    )


def candidates(
    g: rtl.Graph, fanin=6, *, limit=2, objective="balanced"
) -> dict[str, fabric.Circuit]:
    """Return up to two distinct additions to the native portfolio.

    Empty is normal beyond the size bounds, when no new shape is found,
    or if a local resource budget is exhausted. Keep the baseline choices.
    """
    if type(fanin) is not int or not 2 <= fanin <= 8:
        raise ValueError("refinement expects fanin in [2, 8]")
    if type(limit) is not int or limit < 1:
        raise ValueError("candidate limit must be a positive integer")
    if objective not in optimize.WEIGHTS:
        raise ValueError(f"unknown objective {objective!r}")
    if (
        len(g.inputs) + len(g.state_bits) > _MAX_LEAVES
        or len(g.nodes) > _MAX_NODES
        or len(g.outputs) + len(g.next_bits) > 64
        or not (g.outputs or g.next_bits)
    ):
        return {}
    try:
        pool = _Pool(g, fanin)
        source = selection._Portfolio(g, fanin)
        for mode in source.proposals():
            c = source.build(mode)
            if c is not None:
                pool.seed(c)
        for mode in ("factor", "parity", "sop", "cut3", "cut4d"):
            pool.seed(selection._native(g, mode, fanin))
        trials = pool.trials(objective)
    except _Budget:
        return {}
    intern = {}
    seen = {selection._shape(c, intern) for _, c, _ in trials[: len(pool.seeds)]}
    result = {}
    for _, c, _ in sorted(trials, key=lambda x: x[0]):
        shape = selection._shape(c, intern)
        if shape in seen:
            continue
        result[MODES[len(result)]] = c
        seen.add(shape)
        if len(result) >= min(limit, len(MODES)):
            break
    return result


def cover(g: rtl.Graph, mode: str, fanin=6, *, objective="balanced") -> fabric.Circuit:
    """Reconstruct a selected topology for the same graph, fan-in and objective."""
    if mode not in MODES:
        raise ValueError(f"unknown native refinement mode {mode!r}")
    choices = candidates(g, fanin, objective=objective)
    if mode not in choices:
        raise ValueError(f"{mode} unavailable for this graph")
    return choices[mode]
