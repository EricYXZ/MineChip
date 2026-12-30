"""Analytical placement of 3-D cells, their vertical trunks and local branches.

Include the intermediate routing load of long connections in the field
solve. Charging just the two endpoints leaves a central window in which
many unrelated through nets compete for the same handful of columns.
"""

from __future__ import annotations

import numpy as np

from .field_place import _density


def _accumulate(index, vectors, n):
    return np.column_stack([np.bincount(index, col, minlength=n) for col in vectors.T])


def _circuit(pack):
    count = len(pack.keys)
    layers = np.array([k[0] for k in pack.keys], dtype=np.intp)
    links = [(pack.table[u], i) for i, k in enumerate(pack.keys) for u in pack.sources[k]]
    src, dst = np.array(links, dtype=np.intp).reshape(-1, 2).T
    fanout = np.bincount(src, minlength=count)
    fanin = np.bincount(dst, minlength=count)
    return layers, src, dst, fanout, fanin


def _initial(pack, src, dst, weight, degree):
    """Start with a harmonic embedding of the actual fixed circuit boundary."""
    n = len(pack.keys)
    size = np.asarray(pack.grid) - 1
    pos = np.broadcast_to(size / 2, (n, 2)).copy()
    fixed = np.zeros_like(pos, dtype=bool)
    for key, i in pack.table.items():
        axis = key[0] % 2
        if key in pack.fixed:
            pos[i, 1 - axis] = pack.fixed[key]
            fixed[i, 1 - axis] = True
        if key in pack.left:
            pos[i, axis] = pack.left[key]
            fixed[i, axis] = True
    # Deterministic symmetry breaking for unanchored IO and parallel lanes.
    rng = np.random.default_rng(pack.seed)
    noise = rng.uniform(-0.5, 0.5, pos.shape)
    pos[~fixed] += (size * noise)[~fixed]
    for _ in range(min(120, max(24, 3*pack.plan.depth))):
        dx = weight * (pos[dst] - pos[src])
        force = (_accumulate(src, dx, n) - _accumulate(dst, dx, n)) / degree
        force[fixed] = 0
        pos += .8 * force
    pos[~fixed] += noise[~fixed] * 1.2
    return np.clip(pos, 0, size), fixed


def _samples(layers, src, dst, fanout):
    """Sample actual occupied ranks, discounting a possible shared prefix.

    Early portions of the same fanout tree share a trunk. Model that trunk
    once at the source, then fan out to the individual destination loads.
    """
    span = layers[dst] - layers[src]
    if np.any(span < 1):
        raise ValueError("mesh edges must advance to a later contact")
    counts = np.minimum(span + 1, 9)
    edge = np.repeat(np.arange(len(src)), counts)
    index = np.arange(len(edge)) - np.repeat(np.cumsum(counts) - counts, counts)
    t = (index + 0.5) / counts[edge]
    rank = layers[src[edge]] + np.rint(t * span[edge]).astype(np.intp)
    # A long trunk can cross a boundary without owning a gate there.
    # Normalize the deposited weight so a thin and a tall net cannot
    # accidentally have the same cost.
    share = 1 / (1 + (1 - t) * np.sqrt(fanout[src[edge]] - 1))
    return edge, t, rank, share / counts[edge], 2 * span - 1


def place(pack, *, steps=135, capacity=.45, pressure=.86, pull=.45):
    """Return fractional X/Z launch coordinates for an independent site solve."""
    layers, src, dst, fanout, fanin = _circuit(pack)
    n = len(layers)
    frames = np.asarray(pack.grid) - 1
    weight = (np.maximum(fanout[src], 1.0) ** -pull)[:, None]
    # A single transition between two decks has only two usable faces.
    # A long arc there has no intermediate escape layer. Pull both ends
    # together most strongly when their routing window is shallow.
    span = (layers[dst] - layers[src])[:, None]
    weight *= 1 + 1.6 / np.maximum(1, span)**2
    if private := getattr(pack.plan.c, "native_links", ()):
        weight *= np.asarray([1.4 if (pack.keys[a][1], pack.keys[b][1]) in private else 1.0
                              for a, b in zip(src, dst, strict=True)])[:, None]
    degree = np.maximum(0.1, np.bincount(src, weight[:, 0], minlength=n)
                        + np.bincount(dst, weight[:, 0], minlength=n))[:, None]
    pos, fixed = _initial(pack, src, dst, weight, degree)
    if len(src):
        edge, t, rank, share, rise = _samples(layers, src, dst, fanout)
        first, last = src[edge], dst[edge]
        ratio = t[:, None]
        velocity = np.zeros_like(pos)
        field = {}
        total = max(24, int(steps))
        fixed_pos = pos[fixed].copy()
        for i in range(total):
            q = i / total
            pitch = 10 if q < .30 else 6 if q < .68 else 4
            if pitch not in field:
                field[pitch] = _density(pack.grid, pack.plan.depth + 1, pitch, .35)
            delta = pos[dst] - pos[src]
            slope = weight * delta / np.sqrt(delta**2 + (0.45 + 5*(1-q)**2)**2)
            slope *= 1 + np.minimum(3., np.maximum(0., np.abs(delta) - 8*span) / (14*span))
            pull_xy = (_accumulate(src, slope, n) - _accumulate(dst, slope, n)) / degree
            if i % 2 == 0 or i + 1 == total:
                samples = pos[first] * (1 - ratio) + pos[last] * ratio
                mass = share * (rise + np.abs(delta).sum(axis=1))[edge]
                charge = np.concatenate((mass, 1 + (fanin > 1) * 0.5))
                force = field[pitch](
                    np.vstack((samples, pos)), np.concatenate((rank, layers)),
                    charge, max(1., 2 * capacity * pitch**2),
                )
                at, anchors = force[:len(edge)], force[len(edge):]
                left, right = (1 - t) * mass, t * mass
                push_xy = (_accumulate(first, at * left[:, None], n)
                           + _accumulate(last, at * right[:, None], n) + anchors)
                push_xy /= (1 + np.bincount(first, left, minlength=n)
                            + np.bincount(last, right, minlength=n))[:, None]
            velocity = .73 * velocity + np.clip(pull_xy + pressure * push_xy, -2, 2)
            velocity[fixed] = 0
            pos += (.16 + .83 * (1-q)**1.5) * np.clip(velocity, -3, 3)
            np.clip(pos, 0, frames, out=pos)
        if not np.isfinite(pos).all() or not np.array_equal(pos[fixed], fixed_pos):
            raise ValueError("invalid analytical contact position")
    return {key: (float(x), float(z)) for key, (x, z) in zip(pack.keys, pos, strict=True)}
