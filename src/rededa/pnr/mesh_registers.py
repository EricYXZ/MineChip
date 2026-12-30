"""Optimize rigid register strips against actual scheduled data connections.

Eliminate the internal terminals with a harmonic solve. The resulting
quadratic form prices an exchange of two launch/capture locations while
allowing all unconstrained gates to follow the new boundary. Every bit of
a gated strip moves by the same displacement, including its shared WE.
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from ..synth.word_gate import anchors, control_offset, data_offset
from . import gated_word


def _groups(pack, *, joint=False):
    """List legal swap classes, without using spelling or lexicographic order."""
    c = pack.plan.c
    driven = set(c.outputs.values())
    if joint:
        from .toggle_copy import read_launches
        frozen = read_launches(c)
    else:
        frozen = set(getattr(getattr(c, "ingress", None), "inputs", ()))
        frozen.update(getattr(pack, "lower_pins", ()))
    frozen.update((getattr(c, "program", None) or {}).get("address", ()))
    main = getattr(getattr(c, "partition", None), "main", None)
    frozen.update(getattr(main, "fixed_registers", ()))
    frozen.update(k for k, v in c.state.items() if v in driven or c.next[k] in driven)
    classes = defaultdict(list)
    for group in getattr(c, "word_strips", {}).values():
        if frozen.isdisjoint(group):
            # A stepped clock tree is synthesized only after all coordinates
            # are frozen. The elevation follows the strip, not its old slot.
            levels = () if joint else tuple(map(pack.plan.end, group))
            classes[len(group), levels].append(tuple(group))
    for k in c.state:
        if k not in frozen and k not in getattr(c, "write_enable", {}):
            classes[1, () if joint else (pack.plan.end(k),)].append((k,))
    return tuple(tuple(group) for group in classes.values() if len(group) > 1)


def _pins(pack, group, controls):
    """The slot origin is D. Return all physical anchors in block coordinates."""
    c = pack.plan.c
    for k in group:
        x, z = pack.sites[k]
        end = pack.plan.end(k)
        source = c.state[k]
        yield (getattr(pack.plan, "state_layers", {}).get(source, 0), source), (x + 4, z)
        yield (end, c.next[k]), (x + data_offset(c, k), z)
        if k in controls:
            yield (end, controls[k]), (x + control_offset(c), z + 4)


def _connections(pack):
    """One unit of conductance per source net, split among its actual loads."""
    links = [(pack.table[parent], i) for i, k in enumerate(pack.keys)
             for parent in pack.sources[k]]
    src, dst = np.asarray(links, dtype=np.intp).reshape(-1, 2).T
    fanout = np.bincount(src, minlength=len(pack.keys))
    return src, dst, 1.0 / fanout[src]


def _boundary(pack, groups):
    """Build one basis vector per movable object and two for the fixed offsets."""
    n = len(pack.keys)
    mark = np.zeros(n, dtype=bool)
    points = np.zeros((n, len(groups) + 2), dtype=np.float32)
    center = np.asarray(pack.grid, dtype=float) - 1
    for key, lane in pack.fixed.items():
        if key not in pack.left:
            continue
        i, axis = pack.table[key], key[0] % 2
        mark[i] = True
        points[i, -2 + axis] = 2 * pack.left[key] - center[axis]
        points[i, -1 - axis] = 2 * lane - center[1 - axis]
    positions = np.array([pack.sites[g[0]] for g in groups], dtype=float) - center
    controls = anchors(pack.plan.c)
    for j, group in enumerate(groups):
        for key, xy in _pins(pack, group, controls):
            i = pack.table[key]
            if not mark[i] or not np.array_equal(points[i, -2:], xy - center):
                raise ValueError("register fixture differs from its routed landing")
            points[i, j] = 1
            points[i, -2:] -= positions[j]
    return points, mark, positions


def _energy(boundary, fixed, src, dst, weight):
    """Relax a sparse weighted Laplacian, then form the small boundary energy."""
    nodes = np.concatenate((src, dst))
    neighbors = np.concatenate((dst, src))
    strength = np.concatenate((weight, weight))
    order = np.argsort(nodes, kind="stable")
    order = order[~fixed[nodes[order]]]
    points = boundary.copy()
    if len(order):
        inner, offsets = np.unique(nodes[order], return_index=True)
        scale = np.add.reduceat(strength[order], offsets).astype(np.float32)[:, None]
        adjacent = neighbors[order]
        terms = strength[order, None].astype(np.float32)
        for _ in range(32):
            sums = np.add.reduceat(points[adjacent] * terms, offsets, axis=0)
            points[inner] = .2 * points[inner] + .8 * (sums / scale)
    delta = (points[src] - points[dst]).astype(np.float64)
    return delta.T @ (weight[:, None] * delta)


def _write_energy(pack, groups):
    """Price a displaced Q simultaneously on the independent write deck.

    Use one row per physical input and one per destination socket. Two
    aliased data or address pins can be far apart, so a logical output
    cannot stand in for its physical loads. The basis for a moving Q is
    shared with its full upper-deck strip.
    """
    c = pack.plan.c.ingress
    table = {n: i for i, n in enumerate((*c.sources, *c.gates))}
    size = len(table) + len(c.outputs)
    fixed = np.zeros(size, dtype=bool)
    basis = np.zeros((size, len(groups) + 2), dtype=np.float32)
    move = {k: i for i, group in enumerate(groups) for k in group}
    center = np.asarray(pack.grid) - 1
    arcs = [(table[v], table[n]) for n, gate in c.gates.items() for v in gate.args]
    for name, node in c.inputs.items():
        xy = np.asarray(pack.lower_pins[name])
        i = table[node]
        fixed[i] = True
        if name in move:
            j = move[name]
            basis[i, j] = 1
            basis[i, -2:] = xy - pack.sites[groups[j][0]]
        else:
            basis[i, -2:] = xy - center
    for i, (pin, node) in enumerate(c.outputs.items(), len(table)):
        fixed[i] = True
        basis[i, -2:] = np.asarray(pack.lower_targets[pin]) - center
        arcs.append((table[node], i))
    src, dst = np.asarray(arcs, dtype=np.intp).reshape(-1, 2).T
    return _energy(basis, fixed, src, dst, 1. / np.bincount(src, minlength=size)[src])


def _openings(pack, groups):
    """Check the actual holes under both destinations of every exchange."""
    from .near_place import movable_inputs

    positions = movable_inputs(pack)
    valid = np.zeros((len(groups), len(groups)), dtype=bool)
    for i, names in enumerate(groups):
        needed = [lane for lane, name in enumerate(names) if name in pack.lower_pins]
        for j, dest in enumerate(groups):
            valid[i, j] = (len(names) == len(dest)
                           and all(pack.sites[dest[lane]] in positions for lane in needed))
    if not np.all(valid.diagonal()):
        raise ValueError("existing register copy has no physical passage")
    return valid


def _clear_contacts(pack, groups):
    """Keep every fixed pin clear at the *incoming* strip's elevation.

    An asynchronous read may pass directly under an elevated Q. The two
    slots are interchangeable only if the new launch also clears that
    read. A strip's elevations follow its bits, while the X/Z positions
    follow the destination, just as in _commit.
    """
    controls = anchors(pack.plan.c)
    pins = [tuple(_pins(pack, g, controls)) for g in groups]
    moving = {key for row in pins for key, _ in row}
    blocked = set()
    for key, lane in pack.fixed.items():
        if key in moving or key not in pack.left:
            continue
        xy = (2 * pack.left[key], 2 * lane)
        blocked.add((key[0], xy[::-1] if key[0] % 2 else xy))
    valid = np.zeros((len(groups), len(groups)), dtype=bool)
    for i, row in enumerate(pins):
        for j, site in enumerate(pins):
            valid[i, j] = len(row) == len(site) and all(
                (key[0], xy) not in blocked
                for (key, _), (_, xy) in zip(row, site, strict=True)
            )
    if not np.all(valid.diagonal()):
        raise ValueError("register landing overlaps a fixed contact")
    return valid


def _pairs(classes):
    swaps = []
    start = 0
    for group in classes:
        end = start + len(group)
        swaps.extend((a, b) for a in range(start, end) for b in range(start, a))
        start = end
    return np.asarray(swaps, dtype=np.intp).reshape(-1, 2).T


def _exchange(energy, positions, pairs, valid=None):
    """Apply the largest exact gain, including interactions of the two objects."""
    a, b = pairs
    graph, offset = energy[:-2, :-2], energy[:-2, -2:]
    diagonal = graph.diagonal()
    curvature = diagonal[a] + diagonal[b] - 2 * graph[a, b]
    order = np.arange(len(positions))
    pos = positions.copy()
    gradient = graph @ pos + offset
    for _ in range(4 * len(positions)):
        move = pos[b] - pos[a]
        gain = 2 * (gradient[b] - gradient[a]) - curvature[:, None] * move
        benefits = np.einsum("ij,ij->i", move, gain)
        if valid is not None:
            benefits[~(valid[a, order[b]] & valid[b, order[a]])] = -np.inf
        index = int(np.argmax(benefits))
        if benefits[index] <= 1e-6:
            break
        i, j = a[index], b[index]
        order[i], order[j] = order[j], order[i]
        pos[[i, j]] = pos[[j, i]]
        gradient += (graph[:, i] - graph[:, j])[:, None] * move[index]
    return order


def _commit(pack, groups, order, *, joint=False):
    sites = pack.sites.copy()
    fixed, left = pack.fixed.copy(), pack.left.copy()
    controls = anchors(pack.plan.c)
    lower = pack.lower_pins.copy() if joint else {}
    for index, other in enumerate(order):
        if index == other:
            continue
        names, new = groups[index], groups[other]
        for name, peer in zip(names, new, strict=True):
            sites[name] = pack.sites[peer]
            if name in lower:
                before = pack.sites[name]
                lower[name] = tuple(v + b - a for v, a, b in
                                    zip(lower[name], before, sites[name], strict=True))
        for (key, _), (_, xy) in zip(
            _pins(pack, names, controls), _pins(pack, new, controls), strict=True
        ):
            axis = key[0] % 2
            left[key], fixed[key] = xy[axis] // 2, xy[1 - axis] // 2
    gated_word.validate(pack.plan.c, sites)
    if joint:
        if len(set(lower.values())) != len(lower):
            raise ValueError("register exchange merged two write-deck contacts")
        pack.lower_pins = lower
    pack.sites, pack.fixed, pack.left = sites, fixed, left


def _budget(pack, classes, edges):
    """Bound dense workspace by retaining the highest-demand complete groups.

    A row of the harmonic basis is held at each cell and at each incidence
    of the compressed graph. Limit the largest temporary to about 48 MiB.
    Omitted groups stay at their original physical coordinates.
    """
    limit = min(256, 6_000_000 // max(len(pack.keys), 2 * edges, 1) - 2)
    if sum(map(len, classes)) <= limit:
        return classes
    if limit < 2:
        return ()
    controls = anchors(pack.plan.c)

    def demand(group):
        return sum(len(pack.sources[k]) + len(pack.sinks[k])
                   for k, _ in _pins(pack, group, controls))

    candidates = sorted((g for cohort in classes for g in cohort), key=demand, reverse=True)
    keep = set(candidates[:limit])
    return tuple(part for cohort in classes if len(part := tuple(g for g in cohort if g in keep)) > 1)


def optimize(pack):
    """Refine anchors before continuous placement and return the moved bit count.

    The complete boundary updates both axes of Q, D and WE together.
    Move a write-deck copy only when its destination has a clear passage.
    The clock tree is constructed after these exchanges, retaining each
    state's capture elevation and the widths of the physical strips.
    """
    if not getattr(pack, "sites", None) or getattr(pack, "front", False):
        return 0
    c = pack.plan.c
    joint = bool(getattr(pack, "lower_targets", None) and getattr(pack, "areas", None)
                 and getattr(c, "partition", None) and getattr(c, "word_strips", None))
    classes = _groups(pack, joint=joint)
    if not classes:
        return 0
    graph = _connections(pack)
    edges = len(graph[0])
    if joint:
        edges = max(edges, len(c.ingress.outputs) + sum(len(g.args) for g in c.ingress.gates.values()))
    classes = _budget(pack, classes, edges)
    if not classes or not len(graph[0]):
        return 0
    gated_word.validate(pack.plan.c, pack.sites)
    groups = [g for cohort in classes for g in cohort]
    points, fixed, pos = _boundary(pack, groups)
    energy = _energy(points, fixed, *graph)
    valid = None
    if joint:
        # Both Q and D attach to the compute graph. Only the single
        # downward copy attaches to the write graph.
        energy += .5 * _write_energy(pack, groups)
        valid = _openings(pack, groups)
    if getattr(pack.plan, "state_layers", None):
        clear = _clear_contacts(pack, groups)
        valid = clear if valid is None else clear & valid
    order = _exchange(energy, pos, _pairs(classes), valid)
    moved = sum(len(group) for i, group in enumerate(groups) if i != order[i])
    if moved:
        _commit(pack, groups, order, joint=joint)
    return moved
