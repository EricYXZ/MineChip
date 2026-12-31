"""Full local bridge excitation with paired physical send/receive and commit phases."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from random import Random

from tools.weave3_micro.meter import require
from .workload import bits

GROUP = 5
SAMPLE = 1
CAPTURE = 3
WARMUP = 32
SCORED = 32 + 512
SEED = 7346201


@dataclass(frozen=True)
class Phase:
    drive: str
    held: str
    front: str

    @property
    def pins(self):
        return self.drive, self.held


def initial(width):
    return Phase("0" * (2 * width + 3), "0" * (2 * width + 1), "0" * (2 * width))


def oracle(width, a, imm, sel):
    mask = (1 << width) - 1
    require(0 <= a <= mask and 0 <= imm <= mask and sel in (0, 1), "invalid transfer")
    t = imm if sel else a
    y = a & t
    return bits(a, width) + bits(t, width), bits(t, width) + bits(y, width) + str(int(bool(y)))


def apply(width, ops, previous=None):
    previous = previous or initial(width)
    held, front = previous.held, previous.front
    result = []
    for a, imm, sel in ops:
        operand = bits(a, width) + bits(imm, width) + str(sel)
        sample, commit = oracle(width, a, imm, sel)
        for n in range(GROUP):
            if n == SAMPLE:
                front = sample
            if n == CAPTURE:
                held = commit
            drive = operand + str(int(n == SAMPLE)) + str(int(n == CAPTURE))
            result.append(Phase(drive, held, front))
    return result


def boundaries(width):
    m = (1 << width) - 1
    plain = [
        (0, 0, 0),
        (m, m, 1),
        (0, m, 1),
        (m, 0, 1),
        (m, 0, 0),
        (0, m, 0),
        (m // 3, m // 3 * 2, 1),
        (m // 3 * 2, m // 3, 1),
    ]
    for i in range(24):
        v = 1 << (i % width)
        plain.append(((v, m, 1), (m ^ v, v, 1), (v, v, 0), (m, m ^ v, 1))[i % 4])
    return plain


def combinations(width, seed=SEED):
    """Each nibble sees the full 16 by 16 by 2 Cartesian product exactly once."""
    rng = Random(seed)
    ops = []
    for mode in range(2):
        lanes = []
        for _ in range(width // 4):
            pairs = list(product(range(16), repeat=2))
            rng.shuffle(pairs)
            lanes.append(pairs)
        for row in zip(*lanes, strict=True):
            a, i = (sum(pair[k] << (4 * j) for j, pair in enumerate(row)) for k in range(2))
            ops.append((a, i, mode))
    rng.shuffle(ops)
    return ops


def coverage(width, ops):
    require(4 <= width <= 64 and width % 4 == 0 and len(ops) == 512, "wrong transfer sweep")
    cases = []
    for shift in range(0, width, 4):
        values = {(a >> shift & 15, b >> shift & 15, op) for a, b, op in ops}
        require(values == set(product(range(16), range(16), range(2))), "missing lane combination")
        cases.append(len(values))
    return cases


def transitions(width, seed=SEED + 23):
    """Visit all 256 old/new levels per lane while switching between equal sources."""
    rng = Random(seed)
    lanes = []
    for _ in range(width // 4):
        edges = [list(range(16)) for _ in range(16)]
        for outgoing in edges:
            rng.shuffle(outgoing)
        stack = [0]
        path = []
        while stack:
            if edges[stack[-1]]:
                stack.append(edges[stack[-1]].pop())
            else:
                path.append(stack.pop())
        require(len(path) == 257 and len(set(zip(path, path[1:]))) == 256, "incomplete level walk")
        lanes.append(path)
    encoded = [
        sum(x << (4 * j) for j, x in enumerate(values)) for values in zip(*lanes, strict=True)
    ]
    return [(x, x, index % 2) for index, x in enumerate(encoded)]


def observed(width):
    ops = combinations(width)
    coverage(width, ops)
    # Include a zero test preceded by a single sensitized bit at every branch input.
    walking = [case for i in range(width) for case in ((1 << i, 1 << i, 1), (0, 1 << i, 1))]
    return apply(width, [*boundaries(width), *walking, *ops, *transitions(width)])


def observed_coverage(width, frames):
    commands = frames[::GROUP]
    tables = {
        k: [set() for _ in range(width // 4)] for k in ("packed_a", "packed_i", "bus_x", "bus_t")
    }
    previous = dict.fromkeys(tables, 0)
    for f in commands:
        a, i, sel = (
            int(f.drive[:width][::-1], 2),
            int(f.drive[width : 2 * width][::-1], 2),
            int(f.drive[-3]),
        )
        for key, value in zip(tables, (a, i, a, i if sel else a), strict=True):
            for j, table in enumerate(tables[key]):
                table.add((previous[key] >> (4 * j) & 15, value >> (4 * j) & 15))
            previous[key] = value
    require(
        all(len(tab) == 256 for lanes in tables.values() for tab in lanes),
        "unseen directed transition",
    )
    return {k: [len(t) for t in lanes] for k, lanes in tables.items()}


def timed(width):
    ops = combinations(width)
    coverage(width, ops)
    rng = Random(SEED + 11)
    warm = [
        (rng.getrandbits(width), rng.getrandbits(width), rng.randrange(2)) for _ in range(WARMUP)
    ]
    result = apply(width, [*warm, *boundaries(width), *ops, (0, 0, 0)])
    require(len(result) == GROUP * (SCORED + WARMUP + 1), "truncated transfer schedule")
    return result


def cold(width):
    m = (1 << width) - 1
    one = m // 15
    state = initial(width)
    out = []
    for s in range(4):
        rows = [(one * i, one * ((i * 7 + 3 * s + 5) & 15), i & 1) for i in range(16)]
        tail = (one * (3 + s), one * (13 - s), 1)
        body = apply(width, [*boundaries(width)[:8], *rows, tail], state)
        parked = Phase("0" * len(state.drive), body[-1].held, body[-1].front)
        stage = [*([state] * GROUP), *body, *([parked] * (2 * GROUP))]
        require(
            all(set(col) == {"0", "1"} for col in zip(*(p.held for p in body))),
            "inactive bridge output",
        )
        require(
            all(set(col) == {"0", "1"} for col in zip(*(p.front for p in body))),
            "inactive first bank",
        )
        out.append(stage)
        state = parked
    return out
