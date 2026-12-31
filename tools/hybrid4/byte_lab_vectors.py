"""Matched asynchronous read and positive-edge byte write workloads.

The old lab defines one observation group per allowed output aperture. These
arrays have two genuine apertures per word operation. We use two such groups,
with a sealed phase-to-operation map, and report per transaction independently
of the inherited phase counters. The unscored final low phase is a sentinel.
"""

from __future__ import annotations

from dataclasses import dataclass
from random import Random

from tools.weave3_micro.meter import require

from . import banked_voltage_gt, lab_io as io

DEPTH = 8
WIDTH = 32
LANES = WIDTH // 4
GROUPS = WIDTH // 8
PINS = WIDTH + 6 + GROUPS + 1
HALF_GT = 350
WARMUP = 32
SEED = 0xC6119
PREFIX = 2 * WARMUP + 1
COLD_ROUNDS = 4


def bits(value, n):
    require(type(value) is int and 0 <= value < (1 << n), "port width mismatch")
    return format(value, f"0{n}b")[::-1]


def update(words, data, wa, mask):
    """Independent byte strobes on a shared unsigned write word."""
    require(
        len(words) == DEPTH and all(type(v) is int and 0 <= v < 1 << WIDTH for v in words),
        "invalid retained memory",
    )
    bits(wa, 3)
    bits(data, WIDTH)
    bits(mask, GROUPS)
    selected = sum(((mask >> j) & 1) * (255 << (8 * j)) for j in range(GROUPS))
    result = (*words[:wa], words[wa] ^ ((data ^ words[wa]) & selected), *words[wa + 1 :])
    require(
        result == banked_voltage_gt.transition(words, data, wa, mask, WIDTH),
        "write mask disagrees with independent reference",
    )
    return result


@dataclass(frozen=True)
class Phase:
    data: int
    wa: int
    ra: int
    mask: int
    rising: bool
    words: tuple

    @property
    def drive(self):
        return (
            bits(self.data, WIDTH)
            + bits(self.wa, 3)
            + bits(self.ra, 3)
            + bits(self.mask, GROUPS)
            + str(int(self.rising))
        )

    @property
    def lamps(self):
        return bits(self.words[self.ra], WIDTH)

    @property
    def pins(self):
        return self.drive, self.lamps

    @property
    def q(self):
        return "".join(bits(v, WIDTH) for v in self.words)

    def enabled(self, row, lane):
        return self.rising and self.wa == row and bool(self.mask >> (lane // 2) & 1)


def park(words):
    return Phase(0, 0, 0, 0, False, tuple(words))


def apply(ops, before=None):
    words = (0,) * DEPTH if before is None else tuple(before)
    rows = []
    for data, w, r, mask in ops:
        bits(r, 3)
        rows.append(Phase(data, w, r, mask, False, words))
        words = update(words, data, w, mask)
        rows.append(Phase(data, w, r, mask, True, words))
    return rows


def operations():
    cases = banked_voltage_gt.operations(WIDTH)
    ordered = {(w, r, mask) for _, w, r, mask in cases}
    covered = set()
    for left, right in zip(cases, cases[1:]):
        a, i, r, u = left
        b, k, s, v = right
        if i == r == k == s and u == v == (1 << GROUPS) - 1:
            covered.update((a >> (4 * j) & 15, b >> (4 * j) & 15, j) for j in range(LANES))
    require(
        len(ordered) == DEPTH**2 * (1 << GROUPS)
        and len(covered) == LANES * 256
        and cases[-1] == (0, 0, 0, 0),
        "missing address, byte mask, amplitude pair or final idle",
    )
    return cases


def timed():
    rng = Random(SEED)
    ops = [
        (rng.getrandbits(WIDTH), n % DEPTH, (n * 3 + 1) % DEPTH, rng.randrange(1 << GROUPS))
        for n in range(WARMUP - DEPTH)
    ]
    ops.extend((0, row, 0, (1 << GROUPS) - 1) for row in range(DEPTH))
    warm = apply(ops)
    require(len(warm) == PREFIX - 1 and not any(warm[-1].words), "warmup must leave no warm state")
    body = apply(operations())
    return [*warm, park(warm[-1].words), *body, park(body[-1].words)]


def cold():
    """Replay the complete frozen workload in four parts, with exact prefix state.

    Each restarted process first reads every previous word without a write,
    then restores the expected program-prefix state through the live pins.
    Added parking/read/restore operations are unscored and never enter ABBA.
    """
    cases = operations()
    stages = []
    observed = []
    carry = prior = (0,) * DEPTH
    for n in range(COLD_ROUNDS):
        prefix = [(0, 7 - i, i, 0) for i in range(DEPTH)]
        prefix.extend((value, i, i, 15) for i, value in enumerate(carry))
        opening = apply(prefix, prior)
        require(opening[-1].words == carry, "could not restore signed program-prefix image")
        chunk = cases[n * len(cases) // COLD_ROUNDS : (n + 1) * len(cases) // COLD_ROUNDS]
        body = apply(chunk, carry)
        observed.extend(chunk)
        carry = body[-1].words
        # Across the four saves each lane covers all sixteen strengths.
        parked = tuple(
            sum(((r + 8 * n + 3 * j + n // 2) % 16) << (4 * j) for j in range(LANES))
            for r in range(DEPTH)
        )
        tail = [(value, r, r, 15) for r, value in enumerate(parked)]
        tail.extend((0, 7 - i, i, 0) for i in range(DEPTH))
        finish = apply(tail, carry)
        require(finish[-1].words == parked, "failed to program a parking image")
        stages.append([park(prior), *opening, *body, *finish, park(parked), park(parked)])
        prior = parked
    require(
        observed == cases
        and all(
            {word >> (j * 4) & 15 for stage in stages for word in stage[-1].words} == set(range(16))
            for j in range(LANES)
        ),
        "lost a cold exposure or nibble level",
    )
    return stages


def inventory(stages, measured):
    cases = operations()
    require(
        len(measured) == PREFIX + 2 * len(cases) + 1
        and measured[PREFIX:-1] == apply(cases)
        and measured[-1] == park(measured[-2].words)
        and len(stages) == COLD_ROUNDS,
        "changed warmup, operation phases or sentinel",
    )
    return dict(
        depth=DEPTH,
        width=WIDTH,
        byte_enables=GROUPS,
        logical_pins=PINS,
        operations=len(cases),
        scored_phases=2 * len(cases),
        warmup=PREFIX,
        sentinels=1,
        cold_phases=[len(stage) for stage in stages],
        operations_sha256=io.sha(cases),
        cold_sha256=io.sha([[p.pins for p in stage] for stage in stages]),
        timed_sha256=io.sha([p.pins for p in measured]),
        order=["data", "write_address", "read_address", "byte_enable", "clock"],
        apertures=["asynchronous_read", "positive_edge_write"],
        simultaneous_fall_and_setup=True,
    )
