"""Count real, directed material serving an anonymous mux cut.

The two accounting envelopes differ deliberately. The loose union permits
every discovered scalar cone at once, including overlapping cuts. The
exclusive count protects every crossing whose consumer gate is retained.
A reused support and the gate it sits on are one physical voxel.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from rededa.pnr.checkpoint import _directions

from .mesh_cut import require


@dataclass(slots=True)
class Site:
    role: str
    owner: int
    peers: set | None = None

    def add(self, n, role):
        if role != self.role:
            require({role, self.role} <= {"gate", "support", "launch"},
                    "diode, conductor or direction overlap")
            if role != "support":
                self.role = role
        if self.owner != n:
            if self.peers is None:
                self.peers = {self.owner}
            self.peers.add(n)

    def consumers(self):
        return (self.owner,) if self.peers is None else tuple(sorted(self.peers))


def _face(dx, dz):
    return ("east" if dx > 0 else "west") if dx else ("south" if dz > 0 else "north")


def _cell(deck, n):
    net = deck.net
    y = deck.planes[2 * net.rank[n]]
    x, z, u, v = net.positions[n]
    yield (x, y, z), "launch"
    yield (u, y - 2, v), "landing"
    if net.gates[n].inv:
        a, b = (x + u) // 2, (z + v) // 2
        face = _face(x - u, z - v)
        yield (a, y - 2, b), "side_" + face
        yield (a, y - 1, b), "gate"
        yield (x, y - 1, z), "side_" + face
    else:
        yield (x, y - 1, z), "gate_torch"


def _path(deck, a, b, moves, directions):
    net, ys = deck.net, deck.planes
    x, z = net.positions[a][:2]
    h = 2 * net.rank[a]
    for j, direction in enumerate(moves):
        dx, dh, dz = directions[direction]
        if dh:
            for y in range(ys[h] + 1, ys[h + 1], 2):
                yield (x, y, z), "rise"
                if y + 1 < ys[h + 1]:
                    yield (x, y + 1, z), "join"
        else:
            width = abs(dx) + abs(dz)
            for k in range(1, width):
                u, v = x + k * dx // width, z + k * dz // width
                yield (u, ys[h], v), "diode_" + _face(-dx, -dz)
                yield (u, ys[h] - 1, v), "support"
        x, h, z = x + dx, h + dh, z + dz
        if j + 1 < len(moves):
            yield (x, ys[h], z), "join"
    require(h == 2 * net.rank[b] - 1 and (x, z) == net.positions[b][2:],
            "wire ends on another physical driver")


def catalogue(deck, gates):
    """Enumerate every candidate site before adding the unaffected consumers."""
    sites = {}
    directions = _directions()
    incoming = defaultdict(list)
    for (a, b), movement in deck.edges.items():
        incoming[b].append((a, movement))

    def attach(pos, role, n, inside):
        if pos in sites:
            sites[pos].add(n, role)
        elif inside:
            sites[pos] = Site(role, n)

    for inside in (True, False):
        for n in deck.net.gates:
            if (n in gates) != inside:
                continue
            for point, role in _cell(deck, n):
                attach(point, role, n, inside)
            for a, moves in incoming[n]:
                for point, role in _path(deck, a, n, moves, directions):
                    attach(point, role, n, inside)
    return sites


def _material(state, role, palette):
    name = state.partition("[")[0]
    if role.startswith("diode_"):
        require(name == "repeater" and "facing=" + role[6:] in state
                and ("delay=" not in state or "delay=1" in state), "misplaced mesh diode")
        return "diode"
    if role.startswith("side_"):
        require(name == "redstone_wall_torch" and "facing=" + role[5:] in state,
                "misplaced gate inversion")
        return "gate_torch"
    if role in ("rise", "gate_torch"):
        require(name == "redstone_torch", "missing standing inverter")
        return role
    if role == "support":
        if state == palette["gate"]:
            return "external_bed"
        require(state in (palette["support_x"], palette["support_z"]), "unknown diode bed")
        return "support"
    if role in ("landing", "launch"):
        require(state in (palette["x"], palette["z"], palette["gate"]), "missing signal electrode")
        return role
    require(role in ("join", "gate") and state == palette[role], "missing physical conductor")
    return role


class Account:
    """One record per consumer set. A point with two distinct users counts once."""

    def __init__(self):
        self.credits = defaultdict(Counter)
        self.bound = Counter()
        self.seen = 0

    def take(self, site, state, palette):
        kind = _material(state, site.role, palette)
        self.seen += 1
        if kind != "external_bed":
            self.credits[site.consumers()][kind] += 1
        self.bound[kind] += 1

    def exclusive(self, removed, retained_roots=()):
        deleted, roots = set(removed), set(retained_roots)
        count = Counter()
        for owners, tally in self.credits.items():
            if not deleted.issuperset(owners):
                continue
            count.update(tally)
            if roots.intersection(owners):
                count["launch"] -= tally["launch"]
        return dict((k, v) for k, v in sorted(count.items()) if v)

    def single(self):
        """Fast, conservative per-sink price. Shared parts receive no credit."""
        return {key[0]: dict(values) for key, values in self.credits.items() if len(key) == 1}


def bind(atlases, rows, offset, palette):
    """Consume a streaming physical file and validate every claimed cell."""
    accounts = {k: Account() for k in atlases}
    require(len(atlases) == 2, "upper and lower mesh expected")
    a, b = atlases.values()
    require(a.keys().isdisjoint(b), "mesh decks compete for a claimed site")
    expected = {name: len(positions) for name, positions in atlases.items()}
    count = 0
    dx, dz = offset
    for x, y, z, state, _, _ in rows:
        count += 1
        key = x - dx, y, z - dz
        for name, table in atlases.items():
            claim = table.pop(key, None)
            if claim is not None:
                accounts[name].take(claim, state, palette)
                break
    require(all(accounts[k].seen == n and not atlases[k] for k, n in expected.items()),
            "candidate claims are missing from the physical board")
    return count, accounts


def loose(account):
    """Even ungroupable and overlapping alternatives receive their union for free."""
    return account.seen - account.bound["external_bed"]
