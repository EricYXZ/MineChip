"""Move aligned gates in pairs of physical ranks, preserving X/Z and pin phase.

A shelf can contain extra clearance. Threshold prices therefore use the
actual heights, including every extra inverter, instead of a rank distance.
A multi-sink source pays for its highest limb. A private fan-in pays one
initial rise, then participates in the common negative collector box.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace

from rededa.pnr import mesh_route
from tools.weave3_micro.meter import require
from . import collective_cut as cut, lab_io as io
from .collective_place import GroupPlacement, _bounds


def thresholds(points):
    """Decompose a box expansion into exact signed costs at its critical levels.

    All new coordinates are at least as large as the old ones. A downward
    move first reflects the physical coordinate, including the shelf gaps.
    """
    require(points and all(b >= a for _, a, b in points), "non-monotone proposal")
    low = min(a for _, a, _ in points)
    high = max(a for _, a, _ in points)
    edge = high
    for mark in sorted({b for _, _, b in points if b > high}):
        yield mark - edge, tuple(n for n, _, b in points if b >= mark)
        edge = mark
    limit = min(b for _, _, b in points)
    edge = low
    for mark in sorted({a for _, a, _ in points if low < a < limit} | {limit}):
        if mark > edge:
            yield edge - mark, tuple(n for n, a, _ in points if a < mark)
        edge = mark


def _groups(net):
    users = net.uses()
    for a, loads in users.items():
        if loads and (len(loads) > 1 or len(net.gates[loads[0]].args) == 1):
            yield ((a, 0), *((b, -1) for b in loads))
    for b, gate in net.gates.items():
        solo = [a for a in gate.args if len(users[a]) == 1 and len(gate.args) > 1]
        if solo:
            for a in solo:
                yield ((a, 0), (a, 1))
            yield ((b, -1), *((a, 1) for a in solo))


def _level(net, k, rank, offset):
    return net.heights[2 * rank[k] + offset] // 2


def rises(net):
    total = 0
    for group in _groups(net):
        p = [_level(net, k, net.rank, offset) for k, offset in group]
        total += max(p) - min(p)
    return total


def price(net, alternate, sign):
    for group in _groups(net):
        pins = [(k, sign * _level(net, k, net.rank, off),
                 sign * _level(net, k, alternate, off)) for k, off in group]
        yield from thresholds(pins)


def _pressure(net):
    return Counter(net.rank[k] for k in net.gates)


class LayerSearch(GroupPlacement):
    def __init__(self, source, raw, config):
        super().__init__(source, raw, config)
        self.hull = source
        self.peak = max(_pressure(self.net).values())
        self.first = dict(self.net.rank)

    def _allowed(self, sign):
        current = self.net
        alternate = dict(current.rank)
        occupied = self._taken(self.live)
        blocked, requires = set(self.frozen), set()
        for n in self.moving:
            d = current.rank[n] + 2*sign
            # One spare rank is needed above every nonterminal emitter.
            if (not 1 <= d < self.hull.depth or abs(d - self.first[n]) > 2*self.cfg.radius
                    or not mesh_route._gate_free((d, n), *self.live[n], self.levels, self.guarded)):
                blocked.add(n)
                continue
            for x, h, z in self._footprint(n, self.live[n]):
                q = x, h + 4*sign, z
                if q in self.reserved:
                    blocked.add(n)
                if q in occupied:
                    requires.add((n, occupied[q]))
            alternate[n] = d
        for b, gate in current.gates.items():
            for a in gate.args:
                if sign > 0 and alternate[a] >= current.rank[b]:
                    requires.add((a, b))
                if sign < 0 and alternate[b] <= current.rank[a]:
                    requires.add((b, a))
        return alternate, blocked, requires, self._exits(self.live, occupied)

    def _clear(self, changed, chosen, sign, prior):
        before, self.net = self.net, changed
        try:
            occupied = self._taken(self.live)
            exits = self._exits(self.live, occupied)
        finally:
            self.net = before
        banned = set()
        extra = set()
        for key, free in exits.items():
            n = key[0]
            if n in chosen:
                if len(free) < 2:
                    banned.add(n)
            elif len(free) < self.minimum[key]:
                for q in prior[key]:
                    if q in occupied and occupied[q] in chosen:
                        extra.add((occupied[q], n))
        incoming = defaultdict(list)
        for n in sorted(chosen):
            incoming[changed.rank[n]].append(n)
        # Capacity is a hard screen. If too many arrivals compete for a
        # deck, retain the first admissible slots in anonymous gate order.
        for d, count in _pressure(changed).items():
            if count > self.peak:
                amount = count - self.peak
                require(len(incoming[d]) >= amount, "cannot relieve an original overcapacity")
                require(all(changed.rank[k] == before.rank[k] + 2*sign
                            for k in incoming[d]), "wrong vertical displacement")
                banned.update(incoming[d][-amount:])
        return banned, extra

    def _move(self, sign):
        new, blocked, constraints, prior = self._allowed(sign)
        events = list(price(self.net, new, sign))
        unary = {n: 0 for n in self.net.rank}
        original = rises(self.net)
        attempt = dict(shift=sign*2, before=original, history=[], moves=0)
        self.witness.append(attempt)
        for _ in range(self.cfg.refinements):
            step = cut.minimize(unary, (), constraints, blocked, events=events)
            chosen = step.chosen
            row = dict(nodes=step.vertices, arcs=step.arcs, flow=step.flow, delta=step.delta,
                       moved=len(chosen), selected=io.sha(sorted(chosen)))
            attempt["history"].append(row)
            if not chosen or not step.delta:
                return 0
            require(not self.frozen.intersection(chosen), "shifted a fixed landing")
            rank = {n: new[n] if n in chosen else d for n, d in self.net.rank.items()}
            proposed = replace(self.net, rank=rank).check()
            require(rises(proposed) == original + step.delta, "incorrect electrode height cost")
            reject, extra = self._clear(proposed, chosen, sign, prior)
            if not reject and not extra:
                require(_bounds(proposed, self.live)[0] == self.deadlines,
                        "vertically displaced a boundary or changed polarity delay")
                self.net = proposed
                attempt.update(moves=len(chosen), accepted=sorted(chosen), after=rises(proposed))
                return len(chosen)
            require((reject - blocked) or (extra - constraints), "stuck vertical refinement")
            row.update(blocked=len(reject), dependencies=len(extra))
            blocked.update(reject)
            constraints.update(extra)
        attempt["deferred"] = True
        return 0

    def schedule(self, rounds):
        start = rises(self.net)
        for i in range(rounds):
            moved = 0
            for sign in ((1, -1) if i % 2 == 0 else (-1, 1)):
                moved += self._move(sign)
            if not moved:
                break
        return self.net, dict(initial=start, final=rises(self.net), peak=self.peak,
                              final_peak=max(_pressure(self.net).values()),
                              moved=sum(self.net.rank[n] != d for n, d in self.first.items()),
                              journal=self.witness)
