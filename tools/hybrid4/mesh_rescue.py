"""Local repair of a frozen, congested native MESH response.

The placement, polarity, shelves, masks and terminal order are immutable.
A transaction can remove only all users of one tree at a disputed voxel.
It may temporarily displace another branch, but it must retire an original
incidence without creating even one new disputed location or ownership.
There are no global rip-up passes. The atomic changes carry their old paths.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
from heapq import heappop, heappush

from rededa.pnr import mesh_route as mr

from . import mesh_local_probe as probe, mesh_recover


def _check(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Limits:
    """Bounded work per original dispute, independent of the native round count."""

    # Number of neighbouring hops, X/Z clearance, expanded A* states per limb.
    windows: tuple = ((4, 4, 480), (12, 8, 2400), (32, 14, 9000))
    transactions: int = 72
    groups: int = 4
    debts: int = 5
    extra_rt: int = 18

    def __post_init__(self):
        if (not self.windows or any(len(w) != 3 or min(w) < 1 for w in self.windows)
                or min(self.transactions, self.groups) < 1 or min(self.debts, self.extra_rt) < 0):
            raise ValueError("invalid local search limit")


class Geometry:
    """Physical resources, including the two diode cells of a three-block hop.

    Each claim stores its arc index and an oriented parent. Positive trees
    point to their prefix, collectors to their suffix. On a positive phase a
    collector must also agree on its incoming contact. A negative tag denotes
    a diode and binds both ends of its directed segment.
    """

    def __init__(self, request, response):
        body, continuation = probe._split(request)
        _check(not continuation and body == request, "expected a frozen cold MESH")
        sites, captured, rounds = probe._parse(body)
        self.levels, blocked, masks = captured
        pack = sites.pack
        with probe._obstacles(pack, (self.levels, blocked, masks.copy())):
            _check(mr.encode(pack, rounds) == request, "noncanonical MESH input")
            mr.decode(pack, response)
        self.rounds = pack.history[-1]["rounds"]
        _check(self.rounds <= rounds, "unexpected solver round count")
        self.nx, self.nz, self.volume = mr._volume(pack)
        self.area = self.nx * self.nz
        self.bits = self.volume.bit_length()
        self.parent_mask = (1 << self.bits) - 1
        self.hard = {}
        self.up = set()
        self.bed = set()
        for x, h, z, kind in masks:
            p = self.address(x, h, z)
            _check(kind in (0, 1, 2), "unknown mask")
            if kind == 0:
                self.hard[p] = 0
            else:
                (self.up if kind == 1 else self.bed).add(p)
        # Verify the original physical contacts, including movable gates.
        # No pose update is permitted in this experiment.
        for key in pack.keys:
            x, h, z = mr.contact(pack, key)
            owner = pack.table[key] + 1
            _check((x // 2, z // 2) == sites.out[key], "relocated mesh launch")
            self.reserve(self.address(x, h, z), owner)
            if pack.sources[key]:
                u, t, v = mr.contact(pack, key, receive=True)
                _check((u // 2, v // 2) == sites.pin[key], "relocated mesh receiver")
                self.reserve(self.address(u, t, v), -owner)
                _check(mr._gate_free(key, sites.out[key], sites.pin[key], self.levels, blocked),
                       "obstructed gate")
                if pack.spans[key].step:
                    _check(abs(pack.spans[key].step) == 1, "nonlocal inverter")
                    self.reserve(self.address(x, t, z), 0)
                    self.reserve(self.address((x + u) // 2, t, (z + v) // 2), 0)
                    self.bed.add(self.address((x + u) // 2, h, (z + v) // 2))
        self.source, self.sink, self.cut = [], [], []
        self.ends = []
        arcs = mr.arcs(pack)
        _check(len(arcs) == len(set(arcs)), "duplicate mesh arc")
        self.arc_bits = max(1, len(arcs).bit_length())
        self.arc_mask = (1 << self.arc_bits) - 1
        self.paths = {}
        self.cells = {}
        self.disputes = {}
        for i, (a, b) in enumerate(arcs):
            self.source.append(pack.table[a] + 1)
            self.sink.append(-pack.table[b] - 1)
            private = len(pack.sinks[a]) == 1 and len(pack.sources[b]) > 1
            self.cut.append(self.area * (2 * a[0] + 1 if private else 2 * b[0] - 1))
            self.ends.append((self.address(*mr.contact(pack, a)),
                              self.address(*mr.contact(pack, b, receive=True))))
            route = tuple(self.address(*p) for p in pack.mesh[a, b])
            self.attach(i, route)
        counts = {self.address(*p): frozenset(nets)
                  for p, nets in mesh_recover.resources(pack).items()}
        _check(self.disputes == counts, "original conflict ownership mismatch")
        self.original = self.paths.copy()
        self.lines = response.splitlines(keepends=True)
        self.request = request
        self.response = response

    def address(self, x, h, z):
        _check(0 <= x < self.nx and 0 <= z < self.nz and 0 <= h < len(self.levels),
               "point outside mesh frame")
        return (h * self.nz + z) * self.nx + x

    def point(self, p):
        _check(type(p) is int and 0 <= p < self.volume, "cell outside mesh frame")
        h, inside = divmod(p, self.area)
        z, x = divmod(inside, self.nx)
        return x, h, z

    def reserve(self, p, owner):
        _check(p not in self.hard, "overlapping fixed terminal or guard")
        self.hard[p] = owner

    def owner(self, i, p):
        return self.source[i] if p < self.cut[i] else self.sink[i]

    def users(self, p, owner):
        return tuple(sorted(c & self.arc_mask for c in self.cells.get(p, ())
                            if self.owner(c & self.arc_mask, p) == owner))

    def _diode(self, p, q):
        return -1 - (p << self.bits) - q

    def step(self, p, q):
        """Return intermediate cells, or an empty range for one vertical step."""
        if q == p + self.area:
            _check(p not in self.up, "rise crosses a buried capture")
            return ()
        x, h, z = self.point(p)
        u, t, v = self.point(q)
        width = abs(x - u) + abs(z - v)
        _check(t == h and (x == u or z == v) and width in (2, 3), "invalid directed step")
        stride = (q - p) // width
        return range(p + stride, q, stride)

    def material(self, i, path):
        """Reconstruct every terminal and every intermediate diode claim."""
        _check(len(path) >= 2 and (path[0], path[-1]) == self.ends[i], "changed arc endpoints")
        used = set()
        for j, p in enumerate(path):
            _check(type(p) is int and 0 <= p < self.volume, "bad physical contact")
            owner = self.owner(i, p)
            _check(p not in used, "self-contact on mesh path")
            _check(self.hard.get(p, owner) == owner, "foreign gate or mask")
            used.add(p)
            before = path[j - 1] + 1 if j else 0
            after = path[j + 1] + 1 if j + 1 < len(path) else 0
            tag = before if owner > 0 else after
            if owner < 0 and not (p // self.area) % 2:
                tag |= before << self.bits
            yield p, tag, j
            if j:
                prev = path[j - 1]
                for mid in self.step(prev, p):
                    _check(mid not in used, "diode intersects own route")
                    _check(mid not in self.hard and mid not in self.bed, "obstructed diode")
                    used.add(mid)
                    yield mid, self._diode(prev, p), j

    def _update(self, p, values):
        if len(values) > 1:
            owners = frozenset(self.owner(c & self.arc_mask, p) for c in values)
            if len(owners) > 1:
                self.disputes[p] = owners
                return
        self.disputes.pop(p, None)

    def attach(self, i, path):
        _check(i not in self.paths, "duplicate arc attachment")
        entries = tuple(self.material(i, path))
        for p, tag, _ in entries:
            owner = self.owner(i, p)
            for c in self.cells.get(p, ()):
                if self.owner(c & self.arc_mask, p) == owner:
                    _check(c >> self.arc_bits == tag, "inconsistent tree direction or phase")
        self.paths[i] = path
        for p, tag, _ in entries:
            values = self.cells.setdefault(p, [])
            values.append((tag << self.arc_bits) | i)
            self._update(p, values)

    def detach(self, i):
        path = self.paths.pop(i)
        for p, tag, _ in self.material(i, path):
            values = self.cells[p]
            values.remove((tag << self.arc_bits) | i)
            if not values:
                del self.cells[p]
            self._update(p, values)
        return path

    def serialize(self):
        """Preserve each unaffected native line, including its whitespace."""
        if self.paths == self.original:
            return self.response
        count = excess(self.disputes)
        newline = b"\r\n" if self.lines[0].endswith(b"\r\n") else b"\n"
        lines = [f"{count} {self.rounds} {len(self.paths)}".encode() + newline]
        for i in range(len(self.original)):
            path = self.paths[i]
            if path == self.original[i]:
                lines.append(self.lines[i + 1])
            else:
                lines.append((" ".join(map(str, path)) + " ").encode("ascii") + newline)
        return b"".join(lines)

    def reset(self):
        changed = sorted(i for i, path in self.paths.items() if path != self.original[i])
        for i in changed:
            self.detach(i)
        for i in changed:
            self.attach(i, self.original[i])


def excess(conflicts):
    return sum(len(owners) - 1 for owners in conflicts.values())


def summary(conflicts):
    return [[p, sorted(owners)] for p, owners in sorted(conflicts.items())]


def strictly_better(old, new):
    return excess(new) < excess(old) and all(v <= old.get(k, frozenset()) for k, v in new.items())


def _splice(board, i, route, at, radius):
    """Exclude retained arms and their diode beds, not just their contacts."""
    entries = tuple(board.material(i, route))
    j, middle = next((j, tag < 0) for p, tag, j in entries if p == at)
    lo = max(0, j - int(middle) - radius)
    hi = min(len(route) - 1, j + radius)
    frozen = {p for p, tag, k in entries if k < lo or k > hi or (tag < 0 and k == lo)}
    return lo, hi, frozen


def _rt(board, path):
    return sum((board.levels[q // board.area] - board.levels[p // board.area]) // 2
               if q - p == board.area else len(board.step(p, q))
               for p, q in zip(path, path[1:]))


class Search:
    """Price a bounded physical corridor, then validate the splice atomically."""

    def __init__(self, board, limits):
        self.b = board
        self.limits = limits
        self.attempts = []
        self.journal = []
        self.transactions = []
        self.budget = 0

    def _astar(self, i, old, lo, hi, frozen, avoid, protected, lease, window):
        b = self.b
        start, stop = old[lo], old[hi]
        if start in avoid or stop in avoid:
            return (), 0
        _, margin, limit = window
        points = [b.point(p) for p in old[lo:hi + 1]]
        x0, h0, z0 = points[0]
        tx, last, tz = points[-1]
        x1 = max(0, min(p[0] for p in points) - margin)
        x2 = min(b.nx - 1, max(p[0] for p in points) + margin)
        z1 = max(0, min(p[2] for p in points) - margin)
        z2 = min(b.nz - 1, max(p[2] for p in points) + margin)
        max_rt = _rt(b, old[lo:hi + 1]) + self.limits.extra_rt

        def remaining(x, h, z):
            return ((abs(tx - x) + 1) // 2 + (abs(tz - z) + 1) // 2
                    + (b.levels[last] - b.levels[h]) // 2)

        # A positive tree may be entered only from its real parent. A negative
        # tree may be followed only to its real successor. A new branch may
        # enter an established collector only on an inverted plane.
        def rent(q, owner, previous, diode):
            foreign = 0
            shared = False
            for token in b.cells.get(q, ()):
                arc = token & b.arc_mask
                if b.owner(arc, q) != owner:
                    if q == stop and not diode:
                        # The original boundary stays occupied by this branch.
                        continue
                    if not lease or arc in protected:
                        return None
                    foreign += 1
                    continue
                tag = token >> b.arc_bits
                if diode:
                    if tag != diode:
                        return None
                elif (tag < 0 or (owner > 0 and tag != previous + 1)
                      or (owner < 0 and not (q // b.area) % 2
                          and tag >> b.bits != previous + 1)):
                    return None
                shared = True
            return 96 * int(bool(foreign)) + min(foreign, 9), shared

        initial = remaining(x0, h0, z0)
        queue = [(4 * initial, 0, start)]
        distance = {start: (0, 0)}
        back = {start: -1}
        expanded = 0
        while queue and expanded < limit:
            _, neg_price, p = heappop(queue)
            price, elapsed = distance[p]
            if -neg_price != price:
                continue
            if p == stop:
                path = []
                while p >= 0:
                    path.append(p)
                    p = back[p]
                return tuple(reversed(path)), expanded
            expanded += 1
            x, h, z = b.point(p)
            nxt = -1
            owner = b.owner(i, p)
            if owner < 0:
                for token in b.cells.get(p, ()):
                    if b.owner(token & b.arc_mask, p) == owner:
                        nxt = ((token >> b.arc_bits) & b.parent_mask) - 1
                        break
            # Forward rises, then the four axial two- and three-block hops.
            for dx, dz in ((0, 0), (2, 0), (-2, 0), (0, 2), (0, -2),
                           (3, 0), (-3, 0), (0, 3), (0, -3)):
                width = abs(dx) + abs(dz)
                u, t, v = x + dx, h + int(width == 0), z + dz
                if not (x1 <= u <= x2 and z1 <= v <= z2 and t <= last):
                    continue
                q = (t * b.nz + v) * b.nx + u
                if (nxt >= 0 and q != nxt) or q in avoid or q in frozen:
                    continue
                target = b.owner(i, q)
                if b.hard.get(q, target) != target:
                    continue
                if width:
                    stride = (q - p) // width
                    if back[p] >= 0 and back[p] - p in (2 * stride, 3 * stride):
                        continue
                    rt = width - 1
                else:
                    if p in b.up:
                        continue
                    rt = (b.levels[t] - b.levels[h]) // 2
                estimate = remaining(u, t, v)
                if elapsed + rt + estimate > max_rt:
                    continue
                fee = rent(q, target, p, None)
                if fee is None:
                    continue
                charge, shared = fee
                new = 0 if (shared and target > 0) or nxt == q else rt
                if width:
                    new = 0
                    diode = b._diode(p, q)
                    for mid in range(p + stride, q, stride):
                        if mid in b.hard or mid in b.bed or mid in avoid or mid in frozen:
                            break
                        bill = rent(mid, target, p, diode)
                        if bill is None:
                            break
                        charge += bill[0]
                        new += int(not bill[1])
                    else:
                        mid = None
                    if mid is not None:
                        continue
                score = price + 4 * rt + 3 * new + charge
                if q in distance and score >= distance[q][0]:
                    continue
                distance[q] = score, elapsed + rt
                back[q] = p
                heappush(queue, (score + 4 * estimate, -score, q))
        return (), expanded

    def _try(self, at, owner, protected, window, lease, avoided, reverse):
        """Rip up every use of this physical tree at this point or roll back."""
        b = self.b
        bunch = b.users(at, owner)
        _check(bunch and not set(bunch) & protected, "missing or already protected branch")
        old = {i: b.detach(i) for i in bunch}
        order = sorted(bunch, key=lambda i: (len(old[i]), i), reverse=reverse)
        note = dict(at=at, owner=owner, arcs=order, window=window, lease=lease,
                    parent=self.journal[-1][-1] if self.journal else None,
                    avoid=sorted(avoided), expanded=0, limbs=[], result="NO_PATH")
        self.attempts.append(note)
        success = False
        try:
            for i in order:
                route = old[i]
                lo, hi, frozen = _splice(b, i, route, at, window[0])
                arc, expanded = self._astar(i, route, lo, hi, frozen, avoided | {at},
                                            protected, lease, window)
                note["expanded"] += expanded
                note["limbs"].append(dict(arc=i, lo=lo, hi=hi, replacement=arc, expanded=expanded))
                if not arc:
                    return False
                try:
                    b.attach(i, route[:lo] + arc + route[hi + 1:])
                except ValueError as exc:
                    note["result"] = "INVALID_SPLICE"
                    note["reason"] = str(exc)
                    return False
            _check(not b.users(at, owner), "reroute retained the contested voxel")
            self.journal.append((at, owner, old, window, len(self.attempts) - 1))
            note["result"] = "PROPOSED"
            success = True
            return True
        finally:
            if not success:
                self._restore(old)

    def _restore(self, old):
        for i in old:
            if i in self.b.paths:
                self.b.detach(i)
        for i, path in old.items():
            self.b.attach(i, path)

    def _solve(self, original, at, protected, depth):
        """Displace a blocking branch locally. Never charge a new conflict to exit."""
        b = self.b
        owners = sorted(b.disputes[at], key=lambda k: (len(b.users(at, k)), k))
        choices = [(o, b.users(at, o)) for o in owners if not protected.intersection(b.users(at, o))]
        for lease in (False, True):
            if lease and (depth + 1 >= self.limits.groups or not self.limits.debts):
                break
            for window in self.limits.windows:
                for owner, bunch in choices:
                    skip = set()
                    # A second price probe bans the first non-displaceable
                    # material. The original branch order is never randomized.
                    for trial in range(1 + int(lease or len(bunch) > 1)):
                        if not self.budget:
                            return False
                        self.budget -= 1
                        if not self._try(at, owner, protected, window, lease,
                                         frozenset(skip), bool(trial)):
                            if len(bunch) == 1:
                                break
                            continue
                        index = self.journal[-1][-1]
                        note = self.attempts[index]
                        debts = sorted(p for p, nets in b.disputes.items()
                                       if not nets <= original.get(p, frozenset()))
                        note["debts"] = debts
                        won = strictly_better(original, b.disputes)
                        if (not won and debts and len(debts) <= self.limits.debts
                                and depth + 1 < self.limits.groups):
                            won = self._solve(original, debts[0], protected.union(bunch), depth + 1)
                        if won:
                            note["result"] = "COMMITTED"
                            return True
                        note["result"] = "ROLLED_BACK"
                        self._restore(self.journal.pop()[2])
                        if debts:
                            skip.add(debts[0])
                        elif len(bunch) == 1:
                            break
        return False

    def run(self):
        b = self.b
        initial = b.disputes.copy()
        for at in sorted(initial):
            # A three-way contact can have two independent excess owners.
            while at in b.disputes:
                before = b.disputes.copy()
                self.budget = self.limits.transactions
                if not self._solve(before, at, frozenset(), 0):
                    _check(before == b.disputes and not self.journal, "failed transaction leaked")
                    break
                _check(strictly_better(before, b.disputes), "non-monotone transaction")
                groups = []
                for pos, owner, old, window, index in self.journal:
                    changes = [dict(arc=i, old=path, new=b.paths[i])
                               for i, path in sorted(old.items())]
                    groups.append(dict(at=pos, owner=owner, changes=changes, window=window,
                                       attempt=index))
                self.transactions.append(dict(before=summary(before), groups=groups,
                                              after=summary(b.disputes)))
                self.journal.clear()
        return dict(limits=asdict(self.limits), before=summary(initial), after=summary(b.disputes),
                    transactions=self.transactions, attempts=self.attempts)


def verify(board, trace, output, limits=Limits()):
    """Independently apply the edit witness. No pathfinder is used here."""
    import json

    b = board
    _check(b.paths == b.original, "witness must start from the frozen paths")
    _check(trace["before"] == summary(b.disputes), "wrong starting conflicts")
    _check(json.dumps(trace["limits"], sort_keys=True) == json.dumps(asdict(limits), sort_keys=True),
           "unbound rescue limits")
    touched = set()
    committed = []
    for transaction in trace["transactions"]:
        initial = b.disputes.copy()
        _check(transaction["before"] == summary(initial), "incorrect transaction precondition")
        protected = set()
        groups = transaction["groups"]
        parent = None
        _check(1 <= len(groups) <= limits.groups, "unbounded displacement")
        for ordinal, group in enumerate(groups):
            at, owner = group["at"], group["owner"]
            _check(owner in b.disputes.get(at, ()), "displaced an uncontested branch")
            if ordinal:
                debts = sorted(p for p, nets in b.disputes.items()
                               if not nets <= initial.get(p, frozenset()))
                _check(debts and len(debts) <= limits.debts and at == debts[0],
                       "unrelated branch displacement")
            users = b.users(at, owner)
            _check(users and not protected.intersection(users), "touched a protected branch")
            _check(tuple(row["arc"] for row in group["changes"]) == users,
                   "incomplete or unrelated tree bundle")
            window = tuple(group["window"])
            _check(window in limits.windows, "unbound rescue window")
            index = group["attempt"]
            note = trace["attempts"][index]
            _check(note["at"] == at and note["owner"] == owner and sorted(note["arcs"]) == list(users)
                   and tuple(note["window"]) == window and note["result"] == "COMMITTED"
                   and note["parent"] == parent
                   and [row["arc"] for row in note["limbs"]] == note["arcs"],
                   "unbound branch attempt")
            parent = index
            committed.append(index)
            previous = b.disputes.copy()
            for row in group["changes"]:
                _check(tuple(row["old"]) == b.paths[row["arc"]], "stale original branch")
                b.detach(row["arc"])
            for row in group["changes"]:
                i, old, new = row["arc"], tuple(row["old"]), tuple(row["new"])
                lo, hi, _ = _splice(b, i, old, at, window[0])
                end = len(new) - len(old) + hi
                _check(end > lo and new[:lo + 1] == old[:lo + 1] and new[end:] == old[hi:],
                       "changed a retained arm")
                limb = next(l for l in note["limbs"] if l["arc"] == i)
                _check(limb["lo"] == lo and limb["hi"] == hi
                       and tuple(limb["replacement"]) == new[lo:end + 1],
                       "splice contradicts the attempt log")
                xs, _, zs = zip(*(b.point(p) for p in old[lo:hi + 1]))
                for p in new[lo:end + 1]:
                    x, _, z = b.point(p)
                    _check(min(xs) - window[1] <= x <= max(xs) + window[1]
                           and min(zs) - window[1] <= z <= max(zs) + window[1],
                           "escaped the local corridor")
                _check(_rt(b, new) <= _rt(b, old) + limits.extra_rt, "excessive delay detour")
                b.attach(i, new)
            _check(not b.users(at, owner), "owner still uses disputed cell")
            if not note["lease"]:
                _check(all(v <= previous.get(p, frozenset()) for p, v in b.disputes.items()),
                       "unreported displaced owner")
            debts = sorted(p for p, nets in b.disputes.items()
                           if not nets <= initial.get(p, frozenset()))
            _check(note["debts"] == debts, "incorrect displacement ledger")
            protected.update(users)
        touched.update(protected)
        _check(transaction["after"] == summary(b.disputes) and strictly_better(initial, b.disputes),
               "committed new contention or a non-improvement")
    _check(committed == [i for i, t in enumerate(trace["attempts"]) if t["result"] == "COMMITTED"],
           "missing or reordered committed attempt")
    _check(trace["after"] == summary(b.disputes) and b.serialize() == output,
           "witness does not reproduce archived paths")
    unchanged = sha256()
    changed = 0
    saved = output.splitlines(keepends=True)
    for i in range(len(b.original)):
        if b.paths[i] != b.original[i]:
            _check(i in touched, "changed an unrecorded arc")
            changed += 1
        else:
            _check(b.lines[i + 1] == saved[i + 1], "side effect on an untouched arc")
            unchanged.update(i.to_bytes(4, "little"))
            unchanged.update(saved[i + 1])
    # Production decoding counts actual collector merges by the first common
    # point. It can reject a graph that satisfies the native owner estimate.
    metrics = probe._score(b.request, output, 0)
    _check(metrics.get("moved", 0) == 0, "changed a gate pose")
    _check(metrics.get("collisions", 0) == excess(b.disputes), "final incidence mismatch")
    return dict(original=sha256(b.response).hexdigest(), request=sha256(b.request).hexdigest(),
                response=sha256(output).hexdigest(), touched=len(touched), changed=changed,
                unchanged=len(b.original) - changed, unchanged_sha256=unchanged.hexdigest(),
                transactions=len(trace["transactions"]), probes=len(trace["attempts"]),
                expanded=sum(t["expanded"] for t in trace["attempts"]),
                before=excess(dict(trace["before"])), after=excess(b.disputes), physical=metrics)


def run(request, response, limits=Limits()):
    """Produce a checked local result from two already archived byte strings."""
    board = Geometry(request, response)
    trace = Search(board, limits).run()
    output = board.serialize()
    board.reset()
    return output, trace, verify(board, trace, output, limits)
