"""Decode a frozen, anonymous native MESH front end without launching a solver."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import gzip
from hashlib import sha256
import json
from pathlib import Path

from rededa.synth.fabric import Gate

from .mesh_cut import Network, require


@dataclass
class Archive:
    net: Network
    grid: tuple[int, int]
    depth: int
    rounds: int
    seed: int
    obstacles: tuple[bytes, ...]
    shelves: bytes
    prices: tuple[int, ...]
    original: bytes

    @classmethod
    def decode(cls, raw):
        # A continuation belongs to a different node and edge table after
        # rewriting. Keep the original bytes as evidence, never carry it over.
        header, _, _ = raw.partition(b"\nREWIRE\n")
        rows = iter(header.splitlines())
        label, *counts = next(rows).split()
        require(label == b"MESH" and len(counts) == 8, "wrong input grammar")
        nx, nz, depth, n, m, blocked, rounds, seed = map(int, counts)
        require(nx % 2 == nz % 2 == 1 and n > 0 and depth > 0, "invalid folded dimensions")
        positions, rank, parents = {}, {}, {}
        for i in range(1, n + 1):
            d, x, z, u, v = map(int, next(rows).split())
            require(0 <= d <= depth and 0 <= x < nx and 0 <= z < nz, "invalid anchor")
            rank[i] = d
            positions[i] = x, z, u, v
            parents[i] = []
        for _ in range(m):
            a, b = map(int, next(rows).split())
            require(0 <= a < b < n, "cyclic mesh arc")
            parents[b + 1].append(a + 1)
        obstacles = tuple(next(rows) for _ in range(blocked))
        shelves = next(rows)
        label, *data = shelves.split()
        require(label == b"SHELVES" and len(data) == depth * 2, "missing real shelf heights")
        levels = [0]
        for token in data:
            gap = int(token)
            require(gap >= 0 and gap % 4 == 0, "foreign ascent phase")
            levels.append(levels[-1] + 2 + gap)
        mobile, prices = set(), ()
        for row in rows:
            label, count, *data = row.split()
            require(int(count) == len(data), "bad optional table")
            if label == b"MOBILE":
                mobile = {int(v) + 1 for v in data}
                require(len(mobile) == len(data), "duplicate mobile gate")
            elif label == b"SWITCHING":
                prices = tuple(map(int, data))
                require(len(prices) == n, "incomplete switching costs")
            else:
                raise ValueError("unknown native MESH option")
        gates, free = {}, []
        loads = Counter(q for pins in parents.values() for q in pins)
        for i, pins in parents.items():
            x, z, u, v = positions[i]
            require(bool(pins) == (rank[i] > 0 and (u, v) != (-1, -1)), "unbound source")
            if pins:
                gates[i] = Gate(tuple(pins), (x, z) != (u, v))
            else:
                free.append(i)
        require(mobile <= gates.keys() and all(loads[v] for v in mobile), "unbound movable site")
        ports = tuple(i for i in parents if i not in mobile and (parents[i] or not loads[i]))
        net = Network(tuple(free), gates, ports, rank, positions, tuple(levels)).check()
        result = cls(net, (nx, nz), depth, rounds, seed, obstacles, shelves, prices, raw)
        require(result.encode(net)[0] == header.rstrip(b"\n") + b"\n", "baseline did not round-trip")
        return result

    @classmethod
    def read(cls, folder):
        root = Path(folder)
        record = json.loads((root / "request.json").read_bytes())
        data = gzip.decompress((root / "input.txt.gz").read_bytes())
        require(sha256(data).hexdigest() == record["request"], "damaged archived request")
        return cls.decode(data)

    def placed(self, folder, *, checkpoint=None):
        """Use rehomed physical contacts from a *solved* response and check the checkpoint."""
        root = Path(folder)
        record = json.loads((root / "solve.json").read_bytes())
        data = gzip.decompress((root / "paths.txt.gz").read_bytes())
        require(not record["code"] and record["collisions"] == 0
                and sha256(self.original).hexdigest() == record["request"]
                and sha256(data).hexdigest() == record["response"], "unsigned solver response")
        rows = iter(data.splitlines())
        bad, turns, count = map(int, next(rows).split())
        require(bad == 0 and turns == record["turns"]
                and count == sum(len(g.args) for g in self.net.gates.values()), "unclosed mesh")
        nx, nz = self.grid
        first, last = {}, {}

        def anchor(token, plane):
            h, within = divmod(int(token), nx * nz)
            z, x = divmod(within, nx)
            require(h == plane and not x % 2 and not z % 2, "misaligned actual gate")
            return x, z

        for n, gate in self.net.gates.items():
            for v in gate.args:
                row = next(rows).split()
                a = anchor(row[0], 2 * self.net.rank[v])
                b = anchor(row[-1], 2 * self.net.rank[n] - 1)
                require(first.setdefault(v, a) == a and last.setdefault(n, b) == b,
                        "inconsistent incident branches")
        require(next(rows, None) is None, "surplus physical arc")
        positions = {}
        fixed = set(self.net.free) | set(self.net.ports)
        for n, old in self.net.positions.items():
            new = (*first.get(n, old[:2]), *last.get(n, old[2:]))
            require(n not in fixed or new == old, "solver moved a frozen endpoint")
            positions[n] = new
        net = replace(self.net, positions=positions).check()
        if checkpoint:
            snap = json.loads(Path(checkpoint).read_bytes())
            require(len(snap["keys"]) == len(positions), "checkpoint topology mismatch")
            for i, row in enumerate(snap["keys"], 1):
                d, _, lane, launch, step = row
                x, z = (lane, launch) if d % 2 else (launch, lane)
                u, v = (lane, launch - step) if d % 2 else (launch - step, lane)
                expected = (2 * x, 2 * z, 2 * u, 2 * v) if not d or i in net.gates else (
                    2 * x, 2 * z, -1, -1
                )
                require(net.rank[i] == d and positions[i] == expected, "post-route site mismatch")
            net = capture_sites(net, tuple(map(tuple, snap["sites"].values())),
                                snap.get("register_pitch", 8))
        return replace(self, net=net)

    def encode(self, net):
        net.check()
        require(net.free == self.net.free and net.ports == self.net.ports
                and net.heights == self.net.heights, "changed interface or shelf boundaries")
        order = sorted(net.rank, key=lambda n: (net.rank[n], n))
        table = {n: i for i, n in enumerate(order)}
        edges = [(table[v], table[n]) for n in order if n in net.gates for v in net.gates[n].args]
        locked = set(net.free) | set(net.ports)
        for k in locked:
            require((net.rank[k], net.positions[k]) == (self.net.rank[k], self.net.positions[k]),
                    "changed an externally fixed landing")
        out = [b"MESH " + b" ".join(str(v).encode() for v in (
            *self.grid, self.depth, len(order), len(edges), len(self.obstacles), self.rounds, self.seed
        ))]
        for n in order:
            out.append(b" ".join(str(v).encode() for v in (net.rank[n], *net.positions[n])))
        out.extend(f"{a} {b}".encode() for a, b in edges)
        out.extend(self.obstacles)
        out.append(self.shelves)
        mobile = [table[n] for n in order if n not in locked]
        if mobile:
            out.append(f"MOBILE {len(mobile)} ".encode() + b" ".join(str(v).encode() for v in mobile))
        if self.prices:
            charges = [self.prices[n - 1] if n <= len(self.prices) else max(self.prices)
                       for n in order]
            out.append(f"SWITCHING {len(order)} ".encode() + b" ".join(str(v).encode() for v in charges))
        return b"\n".join(out) + b"\n", order


def capture_sites(net, sites, pitch):
    """Identify Q, D and shared WE by slot geometry only. Reject any ambiguous assignment."""
    from rededa.synth.word_gate import WIDTH

    require(pitch == 6 and len(sites) == len(set(sites)), "unsupported or repeated state slots")
    sources, sinks = defaultdict(list), defaultdict(list)
    for n in net.free:
        sources[net.positions[n][:2]].append(n)
    for n in net.ports:
        if n in net.gates:
            sinks[net.positions[n][:2]].append(n)
    binding, arms = {}, {}
    for x, z in sorted(sites):
        q = sources[x + 4, z]
        d, gated = sinks[x + 2, z], sinks[x + 4, z]
        require(len(q) == 1 and len(d) + len(gated) == 1, "ambiguous Q or D")
        node = (d or gated)[0]
        require(net.rank[q[0]] + 2 <= net.rank[node] and not net.rank[node] % 2,
                "invalid captured phase")
        binding[x, z] = q[0], node, bool(gated)
    consumed = {d for _, d, _ in binding.values()}
    for tap in sorted(set(v for group in sinks.values() for v in group) - consumed):
        x, z = net.positions[tap][:2]
        first = x - 6 - pitch * (WIDTH // 2 - 1)
        for i in range(WIDTH):
            at = first + pitch * i, z - 4
            require(at in binding and at not in arms and binding[at][2]
                    and net.rank[binding[at][1]] == net.rank[tap], "invalid shared enable landing")
            arms[at] = tap
    require(len(consumed) == len(sites) and all(g == (p in arms) for p, (_, _, g) in binding.items()),
            "missed or duplicated capture group")
    captures = tuple((q, d, arms.get(p)) for p, (q, d, _) in binding.items())
    return replace(net, capture=captures).check()
