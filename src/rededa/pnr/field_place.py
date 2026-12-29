"""Congestion-aware placement prior for the two alternating routing planes.

The movable variables are real collector/drive junctions. An edge pulls its
ends together along both physical axes. Excess junction load is deposited
on a mirrored density grid for each stage. A discrete Poisson solve spreads
hot regions into nearby free lanes. The result is only a starting point.
Negotiation, fixed-contact validation and the independent voxel checks follow.
"""

from __future__ import annotations

import numpy as np


def _density(width, depth, pitch, coupled):
    nx, nz = (int(np.ceil(n / pitch)) + 1 for n in width)
    # Reflect the box to avoid attraction through the opposite die boundary.
    a = np.fft.fftfreq(2 * nx) * (2 * np.pi)
    b = np.fft.rfftfreq(2 * nz) * (2 * np.pi)
    scale = 4 * (np.sin(a[:, None] / 2) ** 2 + np.sin(b[None, :] / 2) ** 2)
    scale[0, 0] = 1.0
    inverse = 1.0 / scale
    inverse[0, 0] = 0.0
    table = np.zeros((depth, 2 * nx, 2 * nz))

    def field(xy, layers, mass, capacity):
        x, z = (xy / pitch).T
        a, b = x.astype(int), z.astype(int)
        fx, fz = x - a, z - b
        ij = (layers * nx + a) * nz + b
        deposits = (
            (ij, (1 - fx) * (1 - fz)),
            (ij + nz, fx * (1 - fz)),
            (ij + 1, (1 - fx) * fz),
            (ij + nz + 1, fx * fz),
        )
        load = sum(
            np.bincount(k, mass * w, minlength=depth * nx * nz) for k, w in deposits
        ).reshape(depth, nx, nz)
        load[:, (0, -1), :] *= 2.0
        load[:, :, (0, -1)] *= 2.0
        excess = np.maximum(0.0, load / capacity - 1.0)
        if coupled:
            # In adjacent layers a pressured crossing moves most readily
            # when both its legs are translated in the same direction.
            shared = np.pad(excess, ((1, 1), (0, 0), (0, 0)), mode="edge")
            excess += coupled * (shared[:-2] + shared[2:] - 2 * excess) / 2
        table[:, :nx, :nz] = excess
        table[:, :nx, nz:] = excess[:, :, ::-1]
        table[:, nx:, :] = table[:, nx - 1 :: -1, :]
        voltage = np.fft.irfft2(np.fft.rfft2(table, axes=(1, 2)) * inverse, axes=(1, 2))
        forces = []
        for axis in (1, 2):
            slope = (np.roll(voltage, 1, axis) - np.roll(voltage, -1, axis)) * 0.5
            packed = slope[:, :nx, :nz].reshape(-1)
            forces.append(sum(w * packed[k] for k, w in deposits))
        return np.column_stack(forces)

    return field


def spread(pack, seed, *, steps=230, target=None, coupled=0.0, pull=0.0):
    """Spread a legal register lattice and guide both X and Z via endpoints."""
    n = len(pack.keys)
    if target is None:
        target = getattr(pack.plan.c, "field_target", None)
    if target is None:
        target = (
            4.9
            if getattr(pack.plan.c, "cluster_cover", None) in ("shared", "grouped", "native")
            else 4.6
        )
    layers = np.array([d for d, _ in pack.keys], dtype=int)
    pairs = [(pack.table[t], i) for i, k in enumerate(pack.keys) for t in pack.sources[k]]
    if not pairs:
        return seed
    source, sink = np.asarray(pairs, dtype=int).T
    fanin, fanout = [np.bincount(side, minlength=n) for side in (sink, source)]
    mass = 0.46 + (fanin + fanout) * 0.22
    weights = 1.0 / np.sqrt(np.maximum(fanout[source], fanin[sink]))
    if getattr(pack.plan.c, "cluster_cover", None) == "native" and (
        links := getattr(pack.plan.c, "native_links", None)
    ):
        # Balance wire pressure on the private trunk of each chosen cut.
        # A shared external fanout never receives the private-arc bonus.
        weights *= np.array(
            [1.45 if (pack.keys[i][1], pack.keys[j][1]) in links else 1.0 for i, j in pairs]
        )
    degree = np.maximum(1.0, sum(np.bincount(w, weights, minlength=n) for w in (source, sink)))
    initial = np.zeros((n, 2))
    fixed = np.zeros((n, 2), dtype=bool)
    for i, k in enumerate(pack.keys):
        dim = k[0] % 2
        initial[i, 1 - dim] = seed[k]
        touches = sorted(seed[t] for t in pack.neighbors(k))
        initial[i, dim] = pack.left.get(k, touches[len(touches) // 2] if touches else 0)
        fixed[i, 1 - dim] = k in pack.fixed
        fixed[i, dim] = k in pack.left
    rng = np.random.default_rng(pack.seed)
    xy = initial + rng.normal(0, 1.5, initial.shape)
    upper = np.array(pack.grid, dtype=float) - 1
    xy = np.clip(xy, 0, upper)
    xy[fixed] = initial[fixed]
    velocity = np.zeros_like(xy)
    fields = {k: _density(pack.grid, pack.plan.depth + 1, k, coupled) for k in (12, 7, 4)}
    for t in range(steps):
        q = t / steps
        pitch = 12 if q < 0.4 else 7 if q < 0.72 else 4
        diff = xy[sink] - xy[source]
        reach = 0.5 + 6 * (1 - q) ** 2
        force = weights[:, None] * diff / np.sqrt(diff**2 + reach**2)
        if pull:
            force += weights[:, None] * diff * pull / 32.0
        attraction = (
            np.column_stack(
                [
                    np.bincount(source, v, minlength=n) - np.bincount(sink, v, minlength=n)
                    for v in force.T
                ]
            )
            / degree[:, None]
        )
        repulsion = fields[pitch](xy, layers, mass, pitch**2 / target)
        # The final anneal reduces the spread radius without allowing a
        # compacted group to collapse onto one junction.
        delta = attraction + (0.95 + 0.9 * q) * repulsion
        velocity = 0.78 * velocity + np.clip(delta, -2, 2)
        xy += np.clip(velocity, -3, 3) * (0.2 + 0.95 * (1 - q) ** 1.2)
        xy = np.clip(xy, 0, upper)
        xy[fixed] = initial[fixed]
    lanes = np.rint(xy[np.arange(n), 1 - layers % 2]).astype(int)
    return {k: int(lanes[i]) for i, k in enumerate(pack.keys)}
