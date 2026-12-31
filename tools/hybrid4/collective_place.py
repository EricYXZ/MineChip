"""Jointly displace electrically coupled gates without moving interface contacts.

The objective is a projected wire price. It does not count a physical short
as savings: every candidate must still pass an independent cold route. Only
the signed-off gate vocabulary and the original mesh protocol are used.
"""

from __future__ import annotations

from dataclasses import dataclass

from rededa.pnr import mesh_route
from tools.weave3_micro.meter import require
from . import collective_cut as cut, lab_io as io, mesh_local_probe as probe


@dataclass(frozen=True)
class Config:
    rounds: int = 4
    radius: int = 4
    spring: int = 2
    refinements: int = 5
    layers: int = 0


def _bounds(net, taps):
    """Compute endpoint arrival estimates and their predecessor witnesses."""
    eta = dict.fromkeys(net.free, 0)
    prev = {}
    for n, gate in net.gates.items():
        u, v = taps[n][1]
        y = net.heights[net.rank[n] * 2]
        delay, a = max(
            (eta[p] + (y - net.heights[2 * net.rank[p]]) // 2
             + abs(taps[p][0][0] - u) + abs(taps[p][0][1] - v) + int(gate.inv), p)
            for p in gate.args
        )
        eta[n], prev[n] = delay, a
    return {p: eta[p] for p in net.ports}, prev


def _terms(net):
    """Price a shared box once, and protect short unshared branches directly."""
    users = net.uses()
    for a, loads in users.items():
        if len(loads) > 1:
            yield 16, ((a, 0), *((b, 1) for b in loads))
    for b, gate in net.gates.items():
        private = tuple((a, 0) for a in gate.args if len(users[a]) == 1)
        if private:
            yield 16, ((b, 1), *private)
        if len(gate.args) > 1:
            yield 7, ((b, 1), *((a, 0) for a in gate.args))
        for a in gate.args:
            yield 5 if net.rank[b] == net.rank[a]+1 else 2, ((a, 0), (b, 1))


def _shift(p, axis, step):
    return (p[0] + step, p[1]) if axis == 0 else (p[0], p[1] + step)


def _wire(terms, poses):
    total = 0
    for weight, group in terms:
        for axis in (0, 1):
            points = [poses[n][end][axis] for n, end in group]
            total += weight * (max(points) - min(points))
    return total


def _distance(first, second):
    return abs(first[0] - second[0]) + abs(first[1] - second[1])


class GroupPlacement:
    def __init__(self, source, raw, config):
        self.cfg = config
        require(0 < config.rounds <= 16 and 0 < config.radius <= 16
                and 0 < config.refinements <= 24 and 0 < config.spring <= 64
                and 0 <= config.layers <= 12,
                "bad movement budget")
        self.net = net = source.net
        self.frozen = frozenset(net.free) | frozenset(net.ports)
        self.moving = tuple(n for n in net.gates if n not in self.frozen)
        sites, (levels, guarded, masks), _ = probe._parse(raw)
        self.levels, self.guarded = levels, guarded
        self.nx, self.nz = sites.pack.grid
        self.closed = {(x, h, z) for x, h, z, rank in masks if rank in (0, 2)}
        self.reserved = {(x // 2, h, z // 2) for x, h, z, rank in masks if rank == 0
                         and x % 2 == z % 2 == 0}
        self.launch = set(p for p, loads in net.uses().items() if loads)
        self.origin = {}
        for n, (x, z, u, v) in net.positions.items():
            out = x//2, z//2
            self.origin[n] = out, (u//2, v//2) if n in net.gates else out
        self.live = dict(self.origin)
        self.terms = tuple(_terms(net))
        self.deadlines = _bounds(net, self.origin)[0]
        self.witness = []
        require(tuple(levels) == net.heights, "different shelf geometry")
        occ = self._taken(self.origin)
        self.minimum = {k: min(2, len(e)) for k, e in self._exits(self.origin, occ).items()}

    def _footprint(self, n, pose):
        (x, z), (u, v) = pose
        h = self.net.rank[n]*2
        yield x, h, z
        if n in self.net.gates:
            yield u, h-1, v
            if (x, z) != (u, v):
                yield x, h-1, z

    def _taken(self, poses):
        taken = {}
        for n, role in poses.items():
            for q in self._footprint(n, role):
                require(q not in taken and q not in self.reserved, "overlapping gate or fixed obstacle")
                taken[q] = n
        return taken

    def _exits(self, poses, taken):
        result = {}
        for n, pose in poses.items():
            for t, (x, z) in enumerate(pose):
                if n not in (self.net.gates if t else self.launch):
                    continue
                h = 2*self.net.rank[n] - t
                free = []
                for dx, dz in ((1, 0), (0, 1), (-1, 0), (0, -1)):
                    u, v = x+dx, z+dz
                    if (0 <= u < self.nx and 0 <= v < self.nz and (u, v) != pose[1-t]
                            and (u, h, v) not in taken and (u, h, v) not in self.reserved
                            and (2*x+dx, h, 2*z+dz) not in self.closed):
                        free.append((u, h, v))
                result[n, t] = free
        return result

    def _price(self, poses):
        wire = _wire(self.terms, poses)
        movement = sum((poses[n][0][ax] - self.origin[n][0][ax])**2 for n in self.moving
                       for ax in (0, 1))
        return wire, wire + self.cfg.spring * movement

    def _proposal(self, axis, sign, previous):
        requires = set()
        blocked = set(self.frozen)
        proposals = dict(self.live)
        prices = dict.fromkeys(self.net.rank, 0)
        for n in self.moving:
            old = self.live[n]
            delta = old[0][axis] - self.origin[n][0][axis]
            prices[n] = self.cfg.spring * (2 * sign * delta + 1)
            new = tuple(_shift(p, axis, sign) for p in old)
            if (abs(delta + sign) > self.cfg.radius
                    or not all(0 <= x < self.nx and 0 <= z < self.nz for x, z in new)
                    or not mesh_route._gate_free((self.net.rank[n], n), *new, self.levels, self.guarded)):
                blocked.add(n)
                continue
            for q in self._footprint(n, new):
                if q in self.reserved:
                    blocked.add(n)
                if q in previous and previous[q] != n:
                    requires.add((n, previous[q]))
            proposals[n] = new
        return proposals, prices, requires, blocked

    def _repair(self, chosen, next_pos, old_exits):
        """Keep two exits at moved ports and preserve the old minimum elsewhere."""
        occ = self._taken(next_pos)
        exits = self._exits(next_pos, occ)
        banned = set()
        implies = set()
        for key, clear in exits.items():
            n, _ = key
            if n in chosen:
                if len(clear) < 2:
                    banned.add(n)
            elif len(clear) < self.minimum[key]:
                # Only a previously unoccupied slot can reduce this count.
                for p in old_exits[key]:
                    if p in occ and occ[p] in chosen:
                        implies.add((occ[p], n))
        arrival, prev = _bounds(self.net, next_pos)
        violations = [p for p, value in arrival.items() if value > self.deadlines[p]]
        for last in violations:
            while last in prev:
                a = prev[last]
                if (_distance(next_pos[a][0], next_pos[last][1])
                        > _distance(self.live[a][0], self.live[last][1])):
                    implies.add((a, last) if a in chosen else (last, a))
                    break
                last = a
            else:
                raise ValueError("no longer wire on a slower path")
        return banned, implies, len(violations)

    def step(self, axis, sign):
        occupied = self._taken(self.live)
        old_exits = self._exits(self.live, occupied)
        new, weights, deps, blocked = self._proposal(axis, sign, occupied)
        groups = [(weight, [(n, self.live[n][i][axis] * sign) for n, i in group])
                  for weight, group in self.terms]
        old_wire, old_total = self._price(self.live)
        attempt = dict(axis=axis, shift=sign, initial=old_total, wire=old_wire,
                       moves=0, delta=0, history=[])
        self.witness.append(attempt)
        for _ in range(self.cfg.refinements):
            solution = cut.minimize(weights, groups, deps, blocked)
            chosen = solution.chosen
            require(self.frozen.isdisjoint(chosen), "shifted an external contact")
            step = dict(nodes=solution.vertices, arcs=solution.arcs,
                        moved=len(chosen), selected=io.sha(sorted(chosen)),
                        flow=solution.flow, delta=solution.delta,
                        blocked=len(blocked), requires=len(deps))
            attempt["history"].append(step)
            if not chosen or not solution.delta:
                return 0
            moved = {n: (new[n] if n in chosen else p) for n, p in self.live.items()}
            wire, total = self._price(moved)
            require(total == old_total + solution.delta, "tree and joint movement prices disagree")
            ban, extra, late = self._repair(chosen, moved, old_exits)
            if not ban and not extra:
                require(not late, "late capture")
                self.live = moved
                attempt.update(moves=len(chosen), delta=solution.delta,
                               final=total, wire_after=wire, accepted=sorted(chosen))
                return len(chosen)
            step.update(sparse=len(ban), later=late, extra=len(extra))
            require((ban - blocked) or (extra - deps), "non-progressing conflict refinement")
            blocked.update(ban)
            deps.update(extra)
        attempt.update(deferred=True)
        return 0

    def run(self):
        wire, before = self._price(self.live)
        for turn in range(self.cfg.rounds):
            moves = 0
            for i in range(2):
                axis = (i + turn) % 2
                for sign in ((1, -1) if i == 0 else (-1, 1)):
                    moves += self.step(axis, sign)
            if not moves:
                break
        final_wire, total = self._price(self.live)
        eta, _ = _bounds(self.net, self.live)
        require(total <= before and all(eta[p] <= self.deadlines[p] for p in eta),
                "unpriced placement regression")
        positions = dict(self.net.positions)
        for n in self.moving:
            positions[n] = tuple(2*v for pt in self.live[n] for v in pt)
        report = dict(wire=wire, wire_after=final_wire, total=total,
                      moved=sum(self.live[n] != self.origin[n] for n in self.moving),
                      inputs=len(self.net.free), frozen=len(self.frozen), ports=len(eta),
                      max_before=max(self.deadlines.values()), max_after=max(eta.values()),
                      endpoints=io.sha(sorted(eta.items())), steps=self.witness)
        return positions, report
