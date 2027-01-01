"""Derive shared hold conditions through *nested* control on free register data.

This is a detached synthesis experiment. A hold is a sufficient condition,
never a reachability assumption. When its conjunction is false the selected
occurrence of Q is unobservable at D. Replacing that occurrence therefore
produces a valid data input for a gated register, even if another occurrence
of the same Q is still used. An electrical phase check would remain necessary.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache

from tools.weave3_micro.meter import require


@dataclass(frozen=True)
class Choice:
    site: int
    condition: tuple
    residual: object
    path: tuple


def _either(op, pins):
    a, b = pins[:2]
    if a == b:
        return a
    if op == "MUX":
        s = pins[2]
        if abs(s) == 1:
            return b if s > 0 else a
        if a in (-1, 1) and b in (-1, 1):
            return s if a == -1 else -s
    else:
        zero = -1 if op == "AND" else 1
        opposite = isinstance(a, int) and isinstance(b, int) and a == -b
        if zero in (a, b) or opposite:
            return zero
        if a == -zero or b == -zero:
            return b if a == -zero else a
    return op, pins


def _terms(graph, v):
    """Move a complemented root to its operands without changing the selector."""
    op, pins = graph.nodes.get(abs(v), (None, ()))
    if v >= 0 or op not in ("MUX", "AND", "OR"):
        return op, pins
    if op == "MUX":
        x, y, sel = pins
        return op, (-x, -y, sel)
    return ("AND" if op == "OR" else "OR"), tuple(-a for a in pins)


def _normal(graph, condition, limit):
    """Flatten conjunctive enables and reject contradictory path conditions."""
    pending = list(condition)
    pins = set()
    seen = set()
    while pending:
        q = pending.pop()
        if q in seen:
            continue
        if q == -1 or -q in seen:
            return ()
        seen.add(q)
        op, args = _terms(graph, q)
        if op == "AND":
            pending.extend(args)
        elif q != 1:
            pins.add(q)
            if len(pins) > limit:
                return ()
    return tuple(sorted(pins, key=abs))


def choices(graph, eligible, *, depth=6, literals=8):
    """Only one sensitized path is cut. Shared and reconverging side uses remain."""
    require(depth in range(1, 11) and literals in range(1, 33), "invalid hold search limits")
    eligible = tuple(eligible)
    require(set(eligible) <= graph.next.keys() and len(eligible) == len(set(eligible)),
            "unbound capture input")

    @lru_cache(None)
    def candidates(q, root, remaining):
        if root == q:
            return (((), None, ()),)
        if not remaining:
            return ()
        op, pins = _terms(graph, root)
        if op not in ("AND", "OR", "MUX"):
            return ()
        found = []
        for i, p in enumerate(pins[:2]):
            other = pins[1-i]
            if op == "MUX":
                side = pins[2] if i else -pins[2]
            else:
                side = other if op == "AND" else -other
            for test, expression, path in candidates(q, p, remaining-1):
                if expression is None:
                    # Outside this one side condition the sibling wins.
                    d = other if op == "MUX" else -1 if op == "AND" else 1
                else:
                    d = _either(op, (*pins[:i], expression, *pins[i+1:]))
                found.append(((*test, side), d, (i, *path)))
        return tuple(found)

    out = []
    for q in eligible:
        best = {}
        for raw, data, path in candidates(q, graph.next[q], depth):
            condition = _normal(graph, raw, literals)
            if not condition or q in condition or -q in condition:
                continue
            trial = Choice(q, condition, data, path)
            score = len(path), len(str(data)), path
            if condition not in best or score < best[condition][0]:
                best[condition] = score, trial
        out.extend(option for _, option in best.values())
        candidates.cache_clear()
    return tuple(out)


def cover(options, *, width=8):
    """Select nonoverlapping complete pulse strips without name or profile input."""
    require(type(width) is int and width > 0, "invalid strip width")
    groups = defaultdict(list)
    for opt in options:
        groups[opt.condition].append(opt)
    require(all(len({c.site for c in arms}) == len(arms) for arms in groups.values()),
            "ambiguous pin in strip")
    chosen, claimed = [], set()
    while groups:
        live = {k: [c for c in arms if c.site not in claimed] for k, arms in groups.items()}
        live = {k: v for k, v in live.items() if len(v) >= width}
        if not live:
            break
        uses = Counter(c.site for v in live.values() for c in v)
        condition = min(live, key=lambda k: (-(len(live[k])//width), len(k),
                                              sum(uses[c.site] for c in live[k])))
        items = sorted(live[condition], key=lambda c: (uses[c.site], len(c.path)))
        for i in range(0, len(items)-width+1, width):
            strip = tuple(items[i:i+width])
            chosen.append(strip)
            claimed.update(c.site for c in strip)
        del groups[condition]
    return tuple(chosen)


def footprint(g, selected):
    """Count only dead reference primitives. Charge controls shared by all new strips."""
    live = set()
    extra = set()
    old = set()
    cuts = {c.site: c for group in selected for c in group}
    require(len(cuts) == sum(map(len, selected)), "overlapping switchable words")

    def add(pin, target):
        if isinstance(pin, int):
            pos = abs(pin)
            if pos in target or pos not in g.nodes:
                return
            target.add(pos)
            args = g.nodes[pos][1]
        else:
            if pin in extra:
                return
            extra.add(pin)
            args = pin[1]
        for child in args:
            add(child, target)

    for pin in g.outputs:
        add(pin, old)
        add(pin, live)
    for q, d in g.next.items():
        add(d, old)
        add(cuts[q].residual if q in cuts else d, live)
    for guard in dict.fromkeys(c.condition for c in cuts.values()):
        for pin in guard:
            add(pin, live)
        if len(guard) > 1:
            extra.add(("AND", guard))
    return dict(
        original=len(old), retained=len(live), removed=len(old-live), inserted=len(extra),
        difference=len(live) + len(extra) - len(old), strips=len(selected), switched=len(cuts),
        controls=len({c.condition for c in cuts.values()}),
        dead_by_kind=dict(sorted(Counter(g.nodes[p][0] for p in old-live).items())),
    )
