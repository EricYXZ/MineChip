"""Experimental timing weights for an analytical XYZ solve.

The solver never receives a waveform, a benchmark name or coordinates from
an older placement. The calculation estimates the cost of an actual read
decoder, the fixed ROM lift and the gate-to-gate distance in this frame.
It does not change an emitter, reservation, deadline, validation or STA.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import numpy as np

from rededa.pnr import clustered, mesh_place, mesh_registers, program_rom
from rededa.pnr.voxel import deck_levels


def _delays(pack):
    """Projected arrival at the static input of each compute tree, in RT."""
    c = pack.plan.c
    delay = np.zeros(len(pack.keys))
    for key in pack.keys:
        if not pack.sources[key]:
            delay[pack.table[key]] = 8
    for bank in c.partition.banks:
        area = pack.areas[bank.name]
        spec = area.spec
        last = len(bank.rows) - 1
        # Topology-only lower bound for a memory address. Gate-to-contact
        # flight is at least the distance between the two anchored pins.
        incoming = c.ingress
        roots = {node: (1 << i) for i, node in enumerate(incoming.inputs.values())}
        for node, gate in incoming.gates.items():
            reach = 0
            for u in gate.args:
                reach |= roots.get(u, 0)
            roots[node] = reach
        address = 0
        for bit in range(spec.addr_bits):
            name = bank.pin(f"raddr[{bit}]" if spec.addr_bits > 1 else "raddr")
            x, y, z = area.input("raddr" if spec.addr_bits == 1 else f"raddr[{bit}]")
            mask = roots[incoming.outputs[name]]
            for j, pin in enumerate(incoming.inputs):
                if (mask >> j) & 1 and pin in pack.lower_pins:
                    u, v = pack.lower_pins[pin]
                    address = max(address, (abs(x-u) + abs(z-v)) / 2 + 2*bit)
        for bit, name in enumerate(bank.outputs()):
            key = 0, c.read_pins[name]
            if key not in pack.table:
                continue
            row = pack.read_lanes[name][1]
            turn = pack.read_turns.get(name, (row,))[0]
            _, y, z = area.output(name.rsplit(".", 1)[-1])
            reach = (abs(z-turn) + abs(turn-row) + abs(y)) / 2
            if spec.read_taps and spec.read_taps[bit] is not None:
                tail = (spec.words.leaves[-1] + 1 - spec.read_taps[bit]) / 2
                read = 18 + 2*last + 2*bit + tail
            elif spec.south_read:
                read = 17 + 2*last + 2*bit
            else:
                read = 19 + 4*last + 2*bit
            delay[pack.table[key]] = 10 + address + read + reach
    if (getattr(c, "program", None) or {}).get("direct"):
        shape = program_rom.Shape.circuit(c.program)
        for bit, n in enumerate(c.program_pins.values()):
            key = 0, n
            if key in pack.table:
                extra = 26 if shape.strength and bit < shape.width // 4 * 4 else 0
                delay[pack.table[key]] = shape.depth + 22 + pack.fixed[key] + extra
    return delay


def slack(src, dst, ranks, delta, starts):
    """Worst end-to-end flight containing each arc, through actual reconvergence."""
    if np.any(ranks[src] >= ranks[dst]) or np.any(delta <= 0):
        raise ValueError("invalid branch flow")
    earliest = starts.astype(float, copy=True)
    remain = np.zeros_like(earliest)
    for d in np.unique(ranks[dst]):
        i = np.flatnonzero(ranks[dst] == d)
        np.maximum.at(earliest, dst[i], earliest[src[i]] + delta[i])
    for d in np.unique(ranks[src])[::-1]:
        i = np.flatnonzero(ranks[src] == d)
        np.maximum.at(remain, src[i], remain[dst[i]] + delta[i])
    through = earliest[src] + delta + remain[dst]
    return float(earliest.max()), np.maximum(0., earliest.max() - through)


def weight(pack, src, dst, pos, amount):
    ranks = np.asarray([k[0] for k in pack.keys])
    levels = deck_levels(pack.plan, 0, clustered.clearances(pack.plan))
    y = np.asarray([s["y"] for s in levels])
    rise = (y[ranks[dst]] - y[ranks[src]]) / 2
    turn = np.array([int(bool(pack.plan.rows[d][n] and pack.plan.rows[d][n].inv))
                     for d, n in pack.keys])
    delta = np.abs(pos[dst] - pos[src]).sum(axis=1) + rise + turn[dst]
    high, headroom = slack(src, dst, ranks, delta, _delays(pack))
    # Keep the same unit for both directions of a shared branch. Even
    # near-static controls retain their distance and congestion penalties.
    return 1 + amount * np.exp(-headroom / max(12., .09*high))


@contextmanager
def trial(amount):
    if not 0 < amount <= 64:
        raise ValueError("out of range path weight")
    base = mesh_place._initial
    links = mesh_registers._connections

    def selected(pack):
        return bool(getattr(pack, "areas", None) and getattr(pack.plan.c, "partition", None)
                    and getattr(pack, "lower_pins", None))

    def initial(pack, src, dst, prices, degree):
        pos, fixed = base(pack, src, dst, prices, degree)
        if selected(pack):
            factors = weight(pack, src, dst, pos, amount)
            prices[:, 0] *= factors
            degree[:, 0] = np.maximum(.1, np.bincount(src, prices[:, 0], minlength=len(pos))
                                     + np.bincount(dst, prices[:, 0], minlength=len(pos)))
        return pos, fixed

    def connections(pack):
        src, dst, prices = links(pack)
        if selected(pack):
            n = len(pack.keys)
            degree = np.maximum(.1, np.bincount(src, prices, minlength=n)
                                + np.bincount(dst, prices, minlength=n))[:, None]
            pos, _ = base(pack, src, dst, prices[:, None], degree)
            prices = prices * weight(pack, src, dst, pos, amount)
        return src, dst, prices

    with patch.object(mesh_place, "_initial", initial), patch.object(
            mesh_registers, "_connections", connections):
        yield
