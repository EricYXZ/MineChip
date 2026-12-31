"""Reassign individual physical bit lanes within a shared write strip.

The enable source, its physical centre tap, the reserved read shafts and every
capture level remain unchanged. Only the correspondence between a bit's real
D/Q pair and an available lane can change. No spelling, declared subscript or
recorded activity is used. All three-dimensional routes are rebuilt afterwards.
"""

from __future__ import annotations

from contextlib import contextmanager
from unittest.mock import patch

import numpy as np

from rededa.pnr import gated_word
from rededa.pnr import mesh_registers as registers
from rededa.synth.word_gate import anchors
from tools.weave3_micro.meter import require


def classes(c, guards, end):
    """Protect the centre WE, all directly exported bits and decoder contacts."""
    frozen = set(guards) | set(anchors(c)) | set(c.partition.main.fixed_registers)
    frozen.update((getattr(c, "program", None) or {}).get("address", ()))
    outputs = set(c.outputs.values())
    frozen.update(k for k, n in c.state.items() if n in outputs or c.next[k] in outputs)
    result = []
    for bits in c.word_strips.values():
        group = tuple((k,) for k in bits if k not in frozen)
        if len(group) >= 2 and len({end(k) for k in bits}) == 1:
            result.append(group)
    return tuple(result)


def permute(groups, order, strips):
    """Return rank-by-rank physical order without a logical state permutation."""
    require(sorted(map(int, order)) == list(range(len(groups))), "not a bit permutation")
    inverse = {groups[int(other)][0]: groups[i][0] for i, other in enumerate(order)}
    result = {}
    for tap, bits in strips.items():
        fresh = [inverse.get(k, k) for k in bits]
        require(len(set(fresh)) == len(bits) and set(bits) == set(fresh), "crossed enable boundary")
        result[tap] = tuple(fresh) if isinstance(bits, tuple) else fresh
    return result


def exchange(pack, write):
    from rededa.pnr.toggle_copy import read_launches

    c = pack.plan.c
    if not (getattr(pack, "areas", None) and getattr(pack, "lower_targets", None)
            and getattr(c, "word_strips", None) and getattr(c, "partition", None)):
        return None
    gated_word.validate(c, pack.sites)
    graph = registers._connections(pack)
    selected = registers._budget(pack, classes(c, read_launches(c), pack.plan.end), len(graph[0]))
    if not selected:
        return None
    groups = [lane for group in selected for lane in group]
    boundary, frozen, pos = registers._boundary(pack, groups)
    energy = registers._energy(boundary, frozen, *graph) + write * registers._write_energy(pack, groups)
    valid = registers._openings(pack, groups) & registers._clear_contacts(pack, groups)
    assignment = registers._exchange(energy, pos, registers._pairs(selected), valid)
    require(all(valid[i, j] for i, j in enumerate(assignment)), "illegal launch aperture")
    before = np.vstack([pos, np.eye(2)])
    after = np.vstack([pos[assignment], np.eye(2)])
    scores = [float(np.trace(v.T @ energy @ v)) for v in (before, after)]
    require(scores[1] <= scores[0] + 1e-5, "the proposed reassignment increases energy")
    moved = int(np.count_nonzero(assignment != np.arange(len(groups))))
    if moved:
        old = c.word_strips
        controls = anchors(c)
        c.word_strips = permute(groups, assignment, old)
        try:
            require(anchors(c) == controls, "changed shared aperture")
            registers._commit(pack, groups, assignment, joint=True)
        except Exception:
            c.word_strips = old
            raise
    return dict(candidates=len(groups), groups=len(selected), moved=moved, energy=scores,
                assignment=assignment.tolist())


@contextmanager
def optimize(*, write=.5):
    if type(write) not in (int, float) or not 0 <= write <= 8:
        raise ValueError("invalid write deck price")
    original = registers.optimize
    changes = []

    def apply(pack):
        initial = original(pack)
        choice = exchange(pack, write)
        if choice is None:
            return initial
        changes.append(choice)
        return initial + choice["moved"]

    with patch.object(registers, "optimize", apply):
        yield changes
