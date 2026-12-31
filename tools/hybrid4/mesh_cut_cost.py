"""Transactional cut pricing on the frozen native placement grid.

An edge has either one launch-tree owner or one reverse collector owner.
Changing a driver's fanout from one to two can move an existing edge to the
other ownership class. Reprice all affected trees, including unchanged users
of edited sources. Any accepted change rechecks against the full aggregate.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import replace
from itertools import combinations
from statistics import median_low

from rededa.synth.fabric import Gate

from .mesh_cut import bound, require

FIELDS = ("gates", "inverse_gates", "arcs", "projected_tree_rises", "projected_tree_xz",
          "unshared_vertical_rt", "unshared_horizontal_rt")
ZERO = (0,) * len(FIELDS)


def _sum(rows):
    result = [0] * len(FIELDS)
    for row in rows:
        for i, value in enumerate(row):
            result[i] += value
    return tuple(result)


def _score(delta):
    # One positive collector uses a receiving conductor and a rising torch.
    # An inverted launch additionally needs a side pocket. Horizontal steps
    # need a diode, its support and the next conductor. Use the explicit arc
    # lengths only to break ties left by the shared projection.
    gates, inv, arcs, up, flat, individual_up, individual_flat = delta
    return (8 * (3 * gates + 2 * inv + 2 * up + 3 * flat)
            + 3 * arcs + individual_up + individual_flat)


class Ledger:
    def __init__(self, net):
        require(net.positions, "no physical coordinates for cut pricing")
        self.source = net
        self.gates = net.gates.copy()
        self.rank = net.rank.copy()
        self.positions = net.positions.copy()
        self.keep = set(net.ports) | set(net.free)
        self.load = {v: set(sinks) for v, sinks in net.uses().items()}
        self.cost = {n: self._cost(n) for n in net.rank}
        self.original = _sum(self.cost.values())
        self.history = []
        self.rejected = Counter()
        self._verify(net)

    def _cost(self, n):
        if n not in self.gates and n not in self.keep:
            return ZERO
        g = self.gates.get(n)
        users = self.load[n]
        h = self.source.heights
        rank = 2 * self.rank[n]
        x, z, u, v = self.positions[n]
        ascent = wire = direct = span = 0
        if users:
            if len(users) > 1 or len(self.gates[next(iter(users))].args) == 1:
                pts = [(x, z), *(self.positions[p][2:] for p in users)]
                xs, zs = zip(*pts, strict=True)
                wire += (max(xs) - min(xs) + max(zs) - min(zs)) // 2
                ascent += (max(h[2 * self.rank[q] - 1] for q in users) - h[rank]) // 2
        if g is not None:
            xs, zs, highest = [u], [v], 0
            for p in g.args:
                start = 2 * self.rank[p]
                a, b = self.positions[p][:2]
                direct += (abs(a - u) + abs(b - v)) // 2
                span += (h[rank - 1] - h[start]) // 2
                if len(g.args) > 1 and len(self.load[p]) == 1:
                    xs.append(a)
                    zs.append(b)
                    ascent += (h[start + 1] - h[start]) // 2
                    highest = max(highest, (h[rank - 1] - h[start + 1]) // 2)
            wire += (max(xs) - min(xs) + max(zs) - min(zs)) // 2
            ascent += highest
        return (int(g is not None), int(g.inv) if g else 0, len(g.args) if g else 0,
                ascent, wire, span, direct)

    def _verify(self, net):
        whole = bound(net)
        require(_sum(self.cost.values()) == tuple(whole[k] for k in FIELDS),
                "incremental pricing differs from real tree ownership")

    def result(self):
        keys = sorted(self.gates, key=lambda n: (self.rank[n], n))
        live = set(keys) | set(self.source.free)
        net = replace(
            self.source, gates={k: self.gates[k] for k in keys},
            rank={k: self.rank[k] for k in live},
            positions={k: self.positions[k] for k in live},
        ).check()
        self._verify(net)
        return net

    def propose(self, edits, *, add=None, commit=True, allow_growth=False):
        """Price simultaneous substitutions and recursive removal of private dead drivers."""
        origins = set(edits)
        seen = {p for g in edits.values() for p in g.args}
        if add:
            n, d, position = add
            require(n not in self.rank and n in edits, "non-fresh proposed divisor")
            self.rank[n] = d
            self.positions[n] = position
            self.load[n] = set()
        if any(p not in self.gates and p not in self.keep and p not in edits for p in seen):
            if add:
                del self.rank[n], self.positions[n], self.load[n]
            self.rejected["pruned_divisor"] += 1
            return None
        old, footprint = {}, {}
        for n, g in edits.items():
            require(all(self.rank[v] < self.rank[n] for v in g.args), "cyclic local proposal")
            old[n] = self.gates.get(n)
            if old[n] is not None:
                for v in old[n].args:
                    self.load[v].remove(n)
                if g.inv != old[n].inv:
                    require(n not in self.keep and not g.inv, "unreserved side-torch pocket")
                    footprint[n] = self.positions[n]
                    point = self.positions[n][:2]
                    self.positions[n] = (*point, *point)
            self.gates[n] = g
            for v in g.args:
                self.load[v].add(n)
        todo = [v for g in old.values() if g for v in g.args]
        while todo:
            q = todo.pop()
            if q not in self.keep and q in self.gates and not self.load[q]:
                g = self.gates.pop(q)
                old.setdefault(q, g)
                for v in g.args:
                    self.load[v].remove(q)
                    todo.append(v)
        sources = seen | {p for g in old.values() if g for p in g.args}
        touched = set(old) | sources | {v for p in sources for v in self.load[p]}
        new = {n: self._cost(n) for n in touched}
        before, after = _sum(self.cost.get(k, ZERO) for k in touched), _sum(new.values())
        delta = tuple(a - b for a, b in zip(after, before, strict=True))
        score = _score(delta)
        reason = None
        if not allow_growth and (delta[2] > 0 or delta[0] + delta[2] > 0):
            reason = "larger_cut"
        elif score >= 0:
            reason = "longer_tree"
        if commit and not reason:
            self.cost.update(new)
            self.history.append(dict(nodes=sorted(origins), gains=delta, score=score,
                                     retired=sorted(set(old) - self.gates.keys())))
        else:
            for k in old:
                if k in self.gates:
                    for p in self.gates[k].args:
                        self.load[p].remove(k)
                    del self.gates[k]
            for k, g in old.items():
                if g is not None:
                    self.gates[k] = g
                    for p in g.args:
                        self.load[p].add(k)
            self.positions.update(footprint)
            if add:
                key = add[0]
                del self.rank[key], self.positions[key], self.load[key]
            if reason and commit:
                self.rejected[reason] += 1
        return None if reason else (score, delta)


def select(original, proposal, *, protect=False):
    """Re-evaluate independent equivalent roots against live, shared wire costs."""
    ledger = Ledger(original)
    schedules = [_deadlines(original, "all", elevated=v)[0] for v in (False, True)] if protect else []
    for n in reversed(original.gates):
        gate = proposal.gates.get(n)
        if gate is not None and n in ledger.gates and ledger.gates[n] != gate:
            if any(1 + max(depth[p] for p in gate.args) > depth[n] for depth in schedules):
                ledger.rejected["launch_deadline"] += 1
                continue
            ledger.propose({n: gate})
    return ledger.result(), dict(accepted=ledger.history, rejected=dict(ledger.rejected))


class Vacancies:
    """Open positive collector sites from real MESH masks and endpoint footprints."""

    def __init__(self, archive, net):
        self.width, self.depth = archive.grid
        self.forbid = set()
        self.used = set()
        for row in archive.obstacles:
            x, h, z, kind = map(int, row.split())
            if kind == 0:
                self.used.add((x, h, z))
            if kind in (0, 2):
                self.forbid.add((x, h, z))
        for n, (x, z, u, v) in net.positions.items():
            h = 2 * net.rank[n]
            self.used.add((x, h, z))
            if n in net.gates:
                self.used.add((u, h - 1, v))
                if net.gates[n].inv:
                    self.used.add((x, h - 1, z))
                    self.used.add(((x + u) // 2, h - 1, (z + v) // 2))
                    self.forbid.add(((x + u) // 2, h, (z + v) // 2))

    def legal(self, x, h, z):
        if not (0 <= x < self.width and 0 <= z < self.depth):
            return False
        for t in (h - 1, h):
            if (x, t, z) in self.forbid or (x, t, z) in self.used:
                return False
            exits = sum(
                0 <= x + 2 * i < self.width and 0 <= z + 2 * j < self.depth
                and (x + i, t, z + j) not in self.forbid
                and (x + 2 * i, t, z + 2 * j) not in self.used
                for i, j in ((-1, 0), (1, 0), (0, -1), (0, 1))
            )
            if exits < 3:
                return False
        return True

    def openings(self, ledger, kernel, sinks):
        lo = max(ledger.rank[n] for n in kernel) + 1
        hi = min(ledger.rank[n] for n in sinks) - 1
        places = [ledger.positions[n][:2] for n in kernel]
        places.extend(ledger.positions[n][2:] for n in sinks)
        x, z = (median_low(a) for a in zip(*places, strict=True))
        for d in sorted({lo, hi, (lo + hi) // 2}):
            options = []
            for i in range(-6, 7, 2):
                for j in range(-6, 7, 2):
                    u, v = x + i, z + j
                    if self.legal(u, 2 * d, v):
                        span = sum(abs(a - u) + abs(b - v) for a, b in places)
                        options.append((span, abs(i) + abs(j), u, v))
            for _, _, u, v in sorted(options)[:2]:
                yield d, (u, v, u, v)


def _deadlines(net, mode, *, elevated=False):
    depth = {p: net.rank[p] if elevated else 0 for p in net.free}
    for n, gate in net.gates.items():
        depth[n] = 1 + max(depth[p] for p in gate.args)
    if mode == "all":
        return depth, depth.copy()
    maximum = max(depth.values())
    latest = dict.fromkeys(net.rank, len(net.rank) + 1)
    for p in net.ports:
        if mode == "ports":
            latest[p] = depth[p]
        elif mode == "even":
            latest[p] = min(maximum, depth[p] + depth[p] % 2)
        elif mode != "none":
            raise ValueError("unknown terminal budget")
    for n, gate in reversed(net.gates.items()):
        for p in gate.args:
            latest[p] = min(latest[p], latest[n] - 1)
    return depth, latest


def _update_deadlines(bank, pins, consumers, fresh, depth, latest):
    depth[fresh] = 1 + max(depth[p] for p in pins)
    latest[fresh] = min(latest[n] - 1 for n in consumers)
    due = [(p, latest[fresh] - 1) for p in pins]
    while due:
        p, target = due.pop()
        if target < latest[p]:
            latest[p] = target
            if p in bank.gates:
                due.extend((q, target - 1) for q in bank.gates[p].args)
    todo = list(consumers)
    while todo:
        n = todo.pop()
        height = 1 + max(depth[p] for p in bank.gates[n].args)
        require(height <= latest[n], "selector delayed a previously scheduled terminal")
        if height != depth[n]:
            depth[n] = height
            todo.extend(bank.load[n])


def kernels(archive, net, *, minimum=1, cap=4, deadline="ports", guard_peak=True):
    """Materialize repeated groups only when actual placed consumers save resources."""
    bank = Ledger(net)
    vacant = Vacancies(archive, net)
    schedules = (
        [_deadlines(net, "ports", elevated=v) for v in (False, True)]
        if deadline == "dual" else [_deadlines(net, deadline)]
    )
    load = Counter(net.rank[n] for n in net.gates)
    peak = max(Counter(archive.net.rank[n] for n in archive.net.gates).values())
    terms = defaultdict(list)
    for n, g in net.gates.items():
        for size in range(2, min(len(g.args), cap + 1)):
            for group in combinations(sorted(g.args), size):
                if max(net.rank[v] for v in group) + 1 < net.rank[n]:
                    terms[group].append(n)
    def saving(k):
        return (len(k) - 1) * len(terms[k]) - len(k)

    options = sorted((k for k in terms if saving(k) >= minimum),
                     key=lambda k: (-saving(k), -len(k), k))
    fresh = max(max(archive.net.rank), max(net.rank))
    for pins in options:
        limits = [(1 + max(depth[p] for p in pins), latest) for depth, latest in schedules]
        consumers = [n for n in terms[pins] if n in bank.gates and set(pins) <= set(bank.gates[n].args)
                     and all(arrival < latest[n] for arrival, latest in limits)]
        if (len(pins) - 1) * len(consumers) - len(pins) < minimum:
            bank.rejected["overlap"] += 1
            continue
        candidate = fresh + 1
        changes = {candidate: Gate(pins)}
        for n in consumers:
            g = bank.gates[n]
            changes[n] = Gate(tuple(dict.fromkeys(candidate if p in pins else p for p in g.args)), g.inv)
        choices = []
        for rank, site in vacant.openings(bank, pins, consumers):
            if guard_peak and load[rank] >= peak:
                continue
            item = candidate, rank, site
            trial = bank.propose(changes, add=item, commit=False, allow_growth=True)
            if trial:
                choices.append((trial, item))
        if not choices:
            bank.rejected["no_profitable_landing"] += 1
            continue
        _, item = min(choices)
        require(bank.propose(changes, add=item, allow_growth=True), "stale common product price")
        fresh, rank, (x, z, _, _) = item
        load[rank] += 1
        for depth, latest in schedules:
            _update_deadlines(bank, pins, consumers, fresh, depth, latest)
        vacant.used.update(((x, 2 * rank, z), (x, 2 * rank - 1, z)))
    return bank.result(), dict(eligible=len(options), accepted=bank.history, rejected=dict(bank.rejected))
