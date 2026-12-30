"""Place captured bits by coupling across both sides of the synchronous cut.

Use a sparse star-mesh reduction for placement only. Eliminating internal
combinational vertices preserves the quadratic wire energy seen at their
terminals. Very weak edges of high-degree fills are discarded. No logic
or physical net is removed by this approximation.
"""

from __future__ import annotations

from collections import Counter
from heapq import heappop, heappush, nlargest
from itertools import combinations
from math import sqrt
from types import SimpleNamespace

import numpy as np


def _links(c, terminals, scale):
    """Yield an undirected terminal graph for the actual logic of one grid."""
    graph = {}

    def wire(a, b, weight):
        if a == b:
            return
        adj = graph.setdefault(a, {})
        adj[b] = graph.setdefault(b, {})[a] = adj.get(b, 0.0) + weight

    count = Counter(v for gate in c.gates.values() for v in gate.args)
    labels = {node: -(i + 1) for i, node in enumerate(terminals)}
    for node, gate in c.gates.items():
        for v in gate.args:
            if v in c.ties:
                continue
            strength = 1 / sqrt(max(1, count[v] / 4) * max(1, len(gate.args) / 3))
            wire(labels.get(node, node), labels.get(v, v), strength)
    for name, d in c.next.items():
        wire(labels[c.state[name]], labels.get(d, d), 1)
        if (e := getattr(c, "write_enable", {}).get(name)) is not None:
            wire(labels[c.state[name]], labels.get(e, e), 1)
    queue = []
    for node, near in graph.items():
        if node > 0:
            heappush(queue, (len(near), node))
    while queue:
        width, node = heappop(queue)
        if node not in graph or len(graph[node]) != width:
            continue
        adj = graph.pop(node)
        for n in adj:
            del graph[n][node]
        keep = adj.items() if width <= 42 else nlargest(42, adj.items(), key=lambda p: p[1])
        total = sum(adj.values())
        for (v, a), (u, b) in combinations(keep, 2):
            w = a * b / total
            if w >= 0.00005:
                wire(v, u, w)
        for n in adj:
            if n > 0:
                heappush(queue, (len(graph[n]), n))
    names = list(terminals.values())
    for v, neighbors in graph.items():
        for u, weight in neighbors.items():
            if v < u:
                yield names[-v - 1], names[-u - 1], scale * weight


def coupling(c):
    """Both endpoints of a word transfer attract the same physical FF tile."""
    data = {v: k for k, v in {**c.state, **c.read_pins, **c.program_pins, **c.inputs}.items()}
    ingress = {v: k for k, v in {**c.ingress.inputs, **c.ingress.outputs}.items()}
    return [*_links(c, data, 1.0), *_links(c.ingress, ingress, 0.42)]


def arrange(c, locations, names, fixed, eligibility, areas, *, grid, rounds=65, bus_weight=0.0):
    """Batch compatible exchanges using exact changes to rectilinear energy."""
    if not hasattr(c, "coupling"):
        c.coupling = coupling(c)
    probes = {}
    for n, b in enumerate(c.partition.banks):
        area = areas[b.name]
        for key in b.outputs():
            x, y, z = area.output(key.rsplit(".", 1)[1])
            probes[key] = (x, z)
        for key in b.inputs():
            x, y, z = area.input(key.rsplit(".", 1)[1])
            probes[key] = (x, z - 10)
    # Price real, reserved launch coordinates. Registers have not yet
    # traded sites, but the fixed address column and row lattice are known.
    from . import near_place, pixel_panel

    initial = SimpleNamespace(
        plan=SimpleNamespace(c=c), sites=dict(zip(names, locations, strict=True)),
        grid=grid[:2], areas=areas, fixed={}, left={},
    )
    pixel_panel.switch_sites(initial, *initial.grid)
    for key, node in {**c.inputs, **c.program_pins}.items():
        pin = 0, node
        probes[key] = (2 * initial.left[pin], 2 * initial.fixed[pin])
    if c.partition.toggles:
        from ..synth.storage_cut import enable, sense

        sites = near_place._toggle_sites(initial)
        (_, _, _), read_z = near_place._toggle_shape()
        for name, (x, _, z) in zip(c.partition.toggles, sites, strict=True):
            probes[name] = probes[sense(name)] = (x + 4, z + read_z)
            probes[enable(name)] = (x + 4, 0)
    indices = {k: i for i, k in enumerate([*names, *probes])}
    n = len(names)
    weights = np.zeros((n, len(indices)))
    for a, b, weight in c.coupling:
        i, j = indices[a], indices[b]
        if i < n:
            weights[i, j] += weight
        if j < n:
            weights[j, i] += weight
    if bus_weight:
        import re
        from collections import defaultdict
        words = defaultdict(dict)
        for key in names:
            if m := re.fullmatch(r"(.+)\[(\d+)\]", key):
                words[m[1]][int(m[2])] = indices[key]
        for lhs, rhs in combinations((w for w in words.values() if len(w) >= 16), 2):
            for bit in lhs.keys() & rhs.keys():
                i, j = lhs[bit], rhs[bit]
                weights[i, j] += bus_weight
                weights[j, i] += bus_weight
    coords = np.array([*locations, *probes.values()], dtype=float)
    dist = np.abs(coords[:, None, :] - coords[None, :n, :]).sum(axis=2)
    anchors = [indices[k] for k in fixed]
    restricted = [k in c.ingress.inputs for k in names]
    valid = np.ones((n, n), bool)
    valid[anchors, :] = False
    valid[:, anchors] = False
    valid[np.ix_(restricted, [i not in eligibility for i in range(n)])] = False
    # The pairwise cost of a swap is invariant for the two endpoints
    # themselves. Remove both spurious zero-distance rebates.
    slots = np.arange(len(indices))
    close = weights[:, :n] > 0.09
    near = [np.flatnonzero(r) for r in close]
    for t in range(rounds):
        pos = slots[:n]
        positions = coords[slots]
        price = np.zeros((n, n))
        for axis in range(2):
            unique, inverse = np.unique(coords[:n, axis], return_inverse=True)
            distance = np.abs(positions[:, axis, None] - unique)
            cost = np.einsum("ij,jk->ik", weights, distance, optimize=False)
            price += cost[:, inverse]
        price[~valid] = np.inf
        delta = price[:, pos]
        delta[anchors, anchors] = 0
        delta -= np.diag(delta).copy()[:, None]
        delta = delta + delta.T + 2 * weights[:, :n] * dist[pos, :][:, pos]
        u, v = np.where(np.triu(delta < -0.001, 1))
        if not len(u):
            break
        available = np.ones(n, dtype=bool)
        moved = 0
        for j in np.argsort(delta[u, v]):
            a, b = u[j], v[j]
            if available[a] and available[b]:
                slots[a], slots[b] = slots[b], slots[a]
                available[a] = available[b] = False
                available[near[a]] = available[near[b]] = False
                moved += 1
                if moved >= max(2, 38 - t):
                    break
    result = names.copy()
    for i, k in enumerate(names):
        result[slots[i]] = k
    return result
