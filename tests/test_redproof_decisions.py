"""The wide-cone picker must preserve RedProof search and evidence order."""

from __future__ import annotations

import json
from random import Random
from time import monotonic

import pytest

from rededa.redproof_solver import _HEAP_MIN_VARS, Prover, derive


class _Linear(Prover):
    """Decision rule used by the original single-cone certificates."""

    def _decide(self):
        best = -1
        pick = 0
        for i in range(1, self.n + 1):
            if not self.value[i] and self.activity[i] > best:
                best = self.activity[i]
                pick = self.phase[i]
        return pick


@pytest.mark.parametrize("n", [19, _HEAP_MIN_VARS - 1, _HEAP_MIN_VARS, 513])
def test_ties_phase_and_backjump_match_linear_picker(n):
    p = Prover(n, [], monotonic() + 5, lambda row: None)
    p.activity[2] = p.activity[5] = 17
    p.phase[2] = 2
    assert p._decide() == p._decide() == 2
    assert (p._choices is not None) == (n >= _HEAP_MIN_VARS)
    p.limits.append(0)
    p._assign(2, -1)
    p._assign(9, 0)
    assert p._decide() == -5
    p.limits.append(len(p.trail))
    p._assign(-5, -1)
    p.activity[9] += 21
    p.activity[5] += 1
    p._rewind(1)
    assert p._decide() == -5
    p._rewind(0)
    assert p._decide() == 9

    # Repeatedly bump decisions and implied literals before a nonlocal jump.
    rng = Random(192)
    for _ in range(500):
        assert p._decide() == _Linear._decide(p)
        if p.limits and (rng.randrange(4) == 0 or len(p.trail) == n):
            for lit in rng.choices(p.trail, k=4):
                p.activity[abs(lit)] += rng.randrange(4)
            p._rewind(rng.randrange(len(p.limits)))
        else:
            p.limits.append(len(p.trail))
            p._assign(p._decide(), -1)
            if len(p.trail) < n:
                p._assign(-p._decide(), 0)
        if p._choices is not None:
            assert len(p._choices) <= 2 * n


def test_repeated_rewinds_bound_duplicate_entries():
    p = Prover(256, [], monotonic() + 5, lambda row: None)
    for _ in range(3 * p.n):
        assert p._decide() == -1
        p.limits.append(0)
        p._assign(-1, -1)
        p._rewind(0)
        assert p._choices is None or len(p._choices) <= 2 * p.n


def _solve(cls, n, clauses, bump):
    trace = []
    p = cls(n, clauses, monotonic() + 5, trace.append)
    p.bump = bump
    model = p.solve()
    assert p.conflicts > 0
    if bump == 1e80:
        assert p.bump < 1e10  # At least one global activity rescale.
    if model is None:
        checked = list(clauses)
        for parents in trace[:-1]:
            checked.append(derive(checked, parents))
        assert trace[-1][0] == "empty" and checked[trace[-1][1]] == ()
    else:
        assert all(model[i] in (1, -1) for i in range(1, n + 1))
        assert all(any(model[v] == 1 for v in row) for row in clauses)
    proof = b"".join(json.dumps(row, separators=(",", ":")).encode() + b"\n" for row in trace)
    return model, p.decisions, p.conflicts, proof


@pytest.mark.parametrize("n", [32, _HEAP_MIN_VARS, 1024])
@pytest.mark.parametrize("bump", [1.0, 1e80])
@pytest.mark.parametrize("unsat", [False, True])
def test_model_and_resolution_bytes_match_scan_after_conflicts(n, bump, unsat):
    # Negative decisions on odd variables cause propagation conflicts. Equal
    # occurrence counts leave several tied variables at every decision.
    clauses = [(i, j) for i in range(1, 21, 2) for j in (i + 1, -i - 1)]
    if unsat:
        clauses.extend([(21, 22), (21, -22), (-21, 22), (-21, -22)])
    expected = _solve(_Linear, n, clauses, bump)
    assert (expected[0] is None) == unsat
    assert _solve(Prover, n, clauses, bump) == expected
