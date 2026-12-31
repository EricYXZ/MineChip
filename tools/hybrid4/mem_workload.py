"""M2 writes and same-cycle paired reads on five- or six-phase binary ports."""

from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from random import Random

from tools.weave3_micro.meter import require
from .workload import bits

DEPTH = 16
GROUP = 6
CAPTURE = 4
JOINT_GROUP = 5
WARMUP = 32
SCORED = 512
SEED = 290644


@dataclass(frozen=True)
class Phase:
    drive: str
    held: str
    words: tuple[int, ...]

    @property
    def pins(self):
        return self.drive, self.held


def transactions(width, reads):
    """Every read pair (or RAM read/write pair) occurs once per write mode."""
    rng = Random(SEED)
    mask = (1 << width) - 1
    for n in range(WARMUP):
        d = rng.getrandbits(width)
        if n >= 16:
            d = [mask, 0, mask // 15, mask // 15 * 14][n % 4]
        yield d, n % 16, (n // 2, 15 - n // 2)[:reads], 1
    cases = list(product(range(16), range(16), range(2)))
    rng.shuffle(cases)
    for step, (a, b, we) in enumerate(cases):
        address = (a + 3 * b) % 16
        data = rng.getrandbits(width)
        if step % 31 == 0:
            data = [mask, mask // 15, 0, mask // 3][step // 31 % 4]
        yield data, address, (a, b)[:reads], we
    yield 0, 0, (0,) * reads, 0


def coverage(width, reads):
    cases = list(transactions(width, reads))[WARMUP:-1]
    require(len(cases) == SCORED, "incomplete memory sweep")
    pairs = {(rd[0], rd[1] if reads == 2 else wa, we) for _, wa, rd, we in cases}
    require(len(pairs) == SCORED, "missing address pair or write mode")
    changed = {wa for _, wa, _, we in cases if we}
    require(changed == set(range(16)), "untouched row")
    aliases = [sum(bool(we and wa == rd[j]) for _, wa, rd, we in cases) for j in range(reads)]
    require(all(aliases), "read-after-write collision untested")
    return dict(
        address_pairs_and_modes=len(pairs),
        written_rows=len(changed),
        immediate_reads=aliases,
        parallel_same=sum(len(set(rd)) == 1 for _, _, rd, _ in cases) if reads == 2 else None,
    )


def apply(width, reads, ops, before=None, *, joint=False):
    """All operands latch on real controls. No writes from address changes."""
    if before is None:
        before = Phase("0" * (width + 4 * (reads + 1) + 3), "0" * (width * reads), (0,) * DEPTH)
    words, held = before.words, before.held
    result = []
    for d, wa, rd, we in ops:
        require(
            len(rd) == reads
            and 0 <= d < 1 << width
            and we in (0, 1)
            and all(0 <= x < DEPTH for x in (wa, *rd)),
            "bad memory operation",
        )
        pins = bits(d, width) + bits(wa, 4) + "".join(bits(x, 4) for x in rd)
        release = () if joint else ((we, 0, 0),)
        for enable, clock, capture in (
            (we, 0, 0),
            (we, 1, 0),
            *release,
            (0, 0, 0),
            (0, 0, 1),
            (0, 0, 0),
        ):
            if enable and clock:
                words = (*words[:wa], d, *words[wa + 1 :])
            if capture:
                held = "".join(bits(words[x], width) for x in rd)
            result.append(Phase(pins + f"{enable}{clock}{capture}", held, words))
    return result


def timed(width, reads, *, joint=False):
    coverage(width, reads)
    rows = apply(width, reads, transactions(width, reads), joint=joint)
    group = JOINT_GROUP if joint else GROUP
    require(len(rows) == group * (SCORED + WARMUP + 1), "bad timed frame")
    return rows


def cold(width, reads, *, joint=False):
    """Read before writing. Every save holds all 16 levels in every lane."""
    idle = "0" * (width + 4 * (reads + 1) + 3)
    before = Phase(idle, "0" * (width * reads), (0,) * DEPTH)
    stages = []
    group = JOINT_GROUP if joint else GROUP
    for n in range(4):

        def pair(row):
            return (row, 15 - row)[:reads]

        start = [(0, 15 - r, pair(r), 0) for r in range(16)]
        one = ((1 << width) - 1) // 15
        changes = [(one * x, 3, (3,) * reads, 1) for x in (15, 1, 15, 0)]
        final = [
            sum(((5 * r + 3 * j + 4 * n + 2) % 16) << (j * 4) for j in range(width // 4))
            for r in range(16)
        ]
        fills = [(d, r, pair(r), 1) for r, d in enumerate(final)]
        tail = [(0, r, pair(r), 0) for r in range(16)]
        body = apply(width, reads, [*start, *changes, *fills, *tail], before, joint=joint)
        parked = Phase(idle, body[-1].held, body[-1].words)
        require(
            parked.words == tuple(final)
            and all(
                {(w >> (4 * j)) & 15 for w in final} == set(range(16)) for j in range(width // 4)
            ),
            "incomplete retained amplitude range",
        )
        require(
            all(set(values) == {"0", "1"} for values in zip(*(f.held for f in body))),
            "unexercised cold receiver",
        )
        # Drive back to idle in its own group. The final full group must
        # remain completely quiet, including the very first sample.
        stages.append([*([before] * group), *body, *([parked] * (2 * group))])
        before = parked
    return stages
