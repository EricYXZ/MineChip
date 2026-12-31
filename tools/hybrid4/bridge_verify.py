"""Integer differential oracle for both bridge apertures and all internal masks."""

from __future__ import annotations

from hashlib import sha256

import numpy as np

from tools.weave3_micro.meter import require

from .extract import _word


def _patterns(width):
    """All local digit pairs and all eight control combinations at every lane.

    A separate set makes each Boolean result bit the only possible branch
    source. Unconstrained prior register contents are the RedProof inputs.
    """
    dtype = np.uint64 if width == 64 else np.int64
    r = np.arange(2048, dtype=dtype)
    low, high = r & 15, r >> 4 & 15
    sel, sample, commit = ((r >> k) & 1 for k in (8, 9, 10))

    def spread(x, step):
        return sum(((x + step * j) & 15) << (4 * j) for j in range(width // 4))

    a, i, old_x, old_t = spread(low, 3), spread(high, 5), spread(high, 7), spread(low, 11)
    rng = np.random.default_rng(27521 + width)
    limit = 1 << width
    base = (
        a,
        i,
        sel,
        sample,
        commit,
        old_x,
        old_t,
        rng.integers(0, limit, r.size, dtype=dtype),
        rng.integers(0, limit, r.size, dtype=dtype),
        rng.integers(0, 2, r.size, dtype=dtype),
    )
    unit = np.concatenate((np.array([0], dtype=dtype), dtype(1) << np.arange(width, dtype=dtype)))
    zero, one = np.zeros_like(unit), np.ones_like(unit)
    unique = (unit, unit, zero, one, one, zero, zero, zero, zero, one)
    random = tuple(
        rng.integers(0, k, 2048, dtype=dtype)
        for k in (limit, limit, 2, 2, 2, limit, limit, limit, limit, 2)
    )
    return tuple(np.concatenate(v).astype(dtype) for v in zip(base, unique, random, strict=True))


def _bits(word, width):
    return [(word >> k) & 1 for k in range(width)]


def _oracle(width, patterns):
    a, i, sel, sample, commit, old_x, old_t, old_w, old_y, old_branch = patterns
    chosen = np.where(sel, i, a)
    x, t = np.where(sample, a, old_x), np.where(sample, chosen, old_t)
    y = x & t
    branch = (y != 0).astype(np.int64)
    raw = [*_bits(a, width), *_bits(chosen, width), *_bits(t, width), *_bits(y, width), branch]
    retained = [
        *_bits(old_x, width),
        *_bits(old_t, width),
        *_bits(old_w, width),
        *_bits(old_y, width),
        old_branch,
    ]
    current = [
        *_bits(x, width),
        *_bits(t, width),
        *_bits(np.where(commit, t, old_w), width),
        *_bits(np.where(commit, y, old_y), width),
        np.where(commit, branch, old_branch),
    ]
    targets = {}
    coverage = []
    for lane in range(width // 4):
        shift = 4 * lane
        for port, word, enable in (("a", a, 1 - sel), ("i", i, sel)):
            digit = word >> shift & 15
            targets["packed", port, lane] = digit
            targets["arm", port, lane] = enable * digit
            targets["inhibit", port, lane] = (1 - enable) * 15
            for k in range(4):
                bit = shift + k
                targets["weight", port, bit] = (1 - (digit >> k & 1)) << k
                targets["partial", port, bit] = digit | (15 & ~((2 << k) - 1))
        for port, word in (("x", a), ("t", chosen)):
            digit = (word >> shift & 15).astype(np.int64)
            targets["bus", port, lane] = digit
            for weight in (8, 4, 2):
                targets["adc", port, lane, weight] = digit % weight
                targets["correction", port, lane, weight] = digit & weight
                targets["gap", port, lane, weight] = np.maximum(weight - digit % (2 * weight), 0)
        targets["any", lane] = 15 * ((y & ((16 << shift) - 1)) != 0)
        cases = (
            ((a >> shift) & 15)
            | (((i >> shift) & 15) << 4)
            | (sel << 8)
            | (sample << 9)
            | (commit << 10)
        )
        coverage.append(int(np.unique(cases).size))
    for k in range(width):
        targets["front", "x", k] = 15 * (x >> k & 1)
        targets["front", "t", k] = 15 * (t >> k & 1)
        targets["and", k] = 15 * (y >> k & 1)
    require(set(coverage) == {2048}, "incomplete bridge digit or control sweep")
    require(
        set(y[2048 : 2048 + width + 1]) == {0, *(1 << k for k in range(width))},
        "unexercised branch input",
    )
    return targets, raw, retained, current, coverage


def integer_check(e):
    patterns = _patterns(e.width)
    expected, raw, old, new, coverage = _oracle(e.width, patterns)
    require(expected.keys() == e.points.keys(), "unobserved or foreign interior bridge terminal")
    a, i, sel, sample, commit = patterns[:5]
    levels = {
        q: (15 * row).astype(np.int16)
        for q, row in zip(
            e.inputs, [*_bits(a, e.width), *_bits(i, e.width), sel, sample, commit], strict=True
        )
    }
    previous = {q: (15 * row).astype(np.int16) for q, row in zip(e.locks, old, strict=True)}
    watches = {}

    def tap(q, tag, goal, binary=False):
        watches.setdefault(q, []).append((tag, goal, binary))

    for key, q in sorted(e.points.items(), key=lambda item: repr(item[0])):
        tap(q, key, expected[key])
    for k, (p, (_, (data, control), _, _)) in enumerate(e.locks.items()):
        tap(data, ("lock-data", k), raw[k], True)
        tap(control, ("inhibit-register", k), 15 * (1 - (sample if k < len(e.front) else commit)))
        tap(p, ("stored", k), 15 * new[k])
    for k, q in enumerate(e.outputs):
        tap(q, ("lamp", k), 15 * new[len(e.front) + k])
    h = sha256()
    remaining = {q: 0 for q in e.eq}
    for parents in e.deps.values():
        for q in parents:
            remaining[q] += 1
    for p in e.order:
        kind, parents, arg, _ = e.eq[p]
        xs = [levels[q] for q in parents]
        if p in levels:
            value = levels[p]
        elif kind == "constant":
            value = np.int16(arg)
        elif kind in ("lamp", "max"):
            value = xs[0]
            for v in xs[1:]:
                value = np.maximum(value, v)
        elif kind in ("torch", "repeater", "lock"):
            restored = 15 * np.asarray(
                (xs[0] == 0 if kind == "torch" else xs[0] > 0), dtype=np.int16
            )
            value = np.where(xs[1], previous[p], restored) if kind == "lock" else restored
        else:
            require(kind in ("compare", "subtract") and arg < 0, "unknown strength device")
            side = 0
            for v in xs[1:]:
                side = np.maximum(side, v)
            value = (
                np.maximum(xs[0] - side, 0)
                if kind == "subtract"
                else np.where(xs[0] >= side, xs[0], 0)
            )
        levels[p] = value
        for key, target, binary in watches.get(p, ()):
            actual = (value > 0) if binary else value
            wrong = np.flatnonzero(actual != target)
            if wrong.size:
                k = wrong[0]
                got = np.broadcast_to(actual, a.shape)[k]
                raise ValueError(
                    f"wrong bridge {key} at {p}, A={a[k]}, I={i[k]}, "
                    f"select/sample/commit={sel[k]}/{sample[k]}/{commit[k]}, "
                    f"got {got}, want {target[k]}"
                )
            h.update(np.asarray(target, dtype=np.uint8).tobytes())
        for q in parents:
            remaining[q] -= 1
            if not remaining[q]:
                del levels[q]
    return dict(
        status="PASS",
        rows=a.size,
        combinations_per_lane=coverage,
        singleton_branch_bits=e.width,
        sha256=h.hexdigest(),
    )


def observed(e):
    """The meter reads each physical register. Front and held are post-phase bits."""
    pins = (*e.front, *e.back)
    w = e.width

    def expected(drive, held, front):
        _word(drive, 2 * w + 3)
        _word(front, 2 * w)
        _word(held, 2 * w + 1)
        if drive[-2] == "1":
            require(
                front == drive[:w] + (drive[w : 2 * w] if drive[-3] == "1" else drive[:w]),
                "bridge sample is not the packed input",
            )
        if drive[-1] == "1":
            x, t = front[:w], front[w:]
            y = "".join(str(int(a == b == "1")) for a, b in zip(x, t, strict=True))
            require(held == t + y + str(int("1" in y)), "bridge commit disagrees with sampled data")
        return (front + held).translate(str.maketrans({"0": "0", "1": "f"}))

    return pins, expected
