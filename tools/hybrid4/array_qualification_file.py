"""Matched 31×32 qualification payloads and the unchanged physical Q cuts.

Word 0 is a hole. All external pins are low on save, so unlike a dense
address-zero array the lamps alone cannot distinguish parked images.
Every save and cold start must reproduce all 992 binary bits or 248
physical voltage samples and the complete material projection.
"""

from __future__ import annotations

from dataclasses import replace

from tools.weave3_micro.meter import require
from tools.weave3_micro.model import check_pair

from . import byte_lab_trace as all_gt, byte_lab_vectors as byte
from . import byte_rf_gt as gt, byte_rf_observe_board as board, byte_rf_observe_trace as probes
from . import lab, lab_io as io

WARMUP = byte.PREFIX
OPERATIONS = 127
PHASES = 2 * OPERATIONS
SPAN = board.HALF_GT
RAW_LIMIT = 3_000_000


def apply(spec, ops, before):
    """One simultaneous setup and one positive clock hold for each full word."""
    board.contract(spec)
    words = tuple(before)
    require(
        len(words) == spec.depth
        and all(type(v) is int and 0 <= v < 1 << spec.width for v in words),
        "invalid initial retained state",
    )
    wslot = {code: i for i, code in enumerate(spec.write_codes)}
    rslot = {code: i for i, code in enumerate(spec.read_codes[0])}
    phases = []
    for data, wa, ra, we in ops:
        w, r = wslot.get(wa), rslot.get(ra)
        low = board.Phase(data, wa, ra, we, False, words, w, r)
        if we and w is not None:
            words = (*words[:w], data, *words[w + 1 :])
        high = board.Phase(data, wa, ra, we, True, words, w, r)
        require(
            len(low.drive) == len(high.drive) == 44 and low.drive[:-1] == high.drive[:-1],
            "non-atomic data or selector update",
        )
        phases.extend((low, high))
    return phases


def park(words):
    return board.Phase(0, 0, 0, 0, False, tuple(words), None, None)


def _pattern(spec, stage):
    # Every lane sees all 16 physical levels in every save. The second
    # non-power-of-two run deliberately uses a different permutation.
    return tuple(
        sum(
            ((5 * (r % 16) + 3 * j + stage * 7 + (r // 16) * (j + 1)) % 16) << (4 * j)
            for j in range(spec.lanes)
        )
        for r in range(spec.depth)
    )


def _read(spec):
    return [(0, 0, code, 0) for code in spec.read_codes[0]]


def _fill(spec, words):
    return [
        (word, w, r, 1)
        for word, w, r in zip(words, spec.write_codes, spec.read_codes[0], strict=True)
    ]


def programs(spec):
    board.contract(spec)
    ops = gt.operations(spec)
    signed = board.workload(spec, ops)
    initial = (0,) * spec.depth
    body = apply(spec, ops, initial)
    require(
        len(ops) == OPERATIONS and tuple(body) == signed[1:-2], "not the original signed operations"
    )
    warm = apply(spec, [*_read(spec), (0, 0, 0, 0)], initial)
    timed = [*warm, park(initial), *body, park(body[-1].words)]
    require(
        len(warm) + 1 == WARMUP
        and not any(p.mask or any(p.words) for p in warm)
        and len(timed) == WARMUP + PHASES + 1
        and tuple(timed[WARMUP:-1]) == signed[1:-2],
        "shortened timing, uninitialized warmup or measured sentinel",
    )
    stages, recovered, parked = [], [], []
    prior = carry = initial
    for n in range(4):
        head = apply(spec, [*_read(spec), *_fill(spec, carry)], prior)
        require(
            head[-1].words == carry
            and all(not p.we and p.words == prior for p in head[: 2 * spec.depth]),
            "incomplete cold read before restoration",
        )
        part = ops[n * len(ops) // 4 : (n + 1) * len(ops) // 4]
        segment = apply(spec, part, carry)
        recovered.extend(segment)
        carry = segment[-1].words
        image = _pattern(spec, n)
        tail = apply(spec, [*_fill(spec, image), *_read(spec)], carry)
        require(
            tail[-1].words == image
            and len(set(image)) == spec.depth
            and all(
                {x >> (4 * j) & 15 for x in image} == set(range(16)) for j in range(spec.lanes)
            ),
            "insufficient analog parking coverage",
        )
        stages.append([park(prior), *head, *segment, *tail, park(image), park(image)])
        parked.append(image)
        prior = image
    require(
        recovered == body
        and len(set(parked)) == 4
        and all(a[-1] == b[0] for a, b in zip(stages, stages[1:]))
        and all(
            p[0].drive == p[-1].drive == "0" * 44 and p[0].lamps == p[-1].lamps == "0" * 32
            for p in stages
        ),
        "missing payload, nonzero port or broken save chain",
    )
    return stages, timed


def targets(board_, phases):
    """One settled, direct measurement per real binary bit or per ring comparator."""
    spec = board_.spec
    require(
        len(board_.probes) == len(set(board_.probes)) == spec.state_bits
        and len(board_.inputs) == 44
        and not board_.fixture.watches,
        "unequal native timing witnesses",
    )
    if board_.side == "A":
        wanted = [board_.q[divmod(i, spec.width)] for i in range(spec.state_bits)]
        require(
            wanted == list(board_.probes) and set(wanted) == set(board_.lock_drivers),
            "binary timing is not in physical Q order",
        )
        return [
            "".join(byte.bits(n, spec.width) for n in p.words).translate(str.maketrans("1", "f"))
            for p in phases
        ]
    require(board_.side == "B", "unknown native monitor")
    groups = []
    ordered = []
    for (r, j), cell in sorted(board_.bank.cells.items()):
        ring = sorted(p for p in cell.loop if board_.bank.eq[p][0] in ("compare", "subtract"))
        require(
            len(ring) == 4 and board_.q[r, j] in ring and cell.feedback in ring,
            "missing comparison inside a real four-RT memory",
        )
        ordered.extend(ring)
        groups.append((r, j))
    require(ordered == list(board_.probes), "extra, repeated or reordered voltage contact")
    return [
        "".join(format(phase.words[r] >> (4 * j) & 15, "x") * 4 for r, j in groups)
        for phase in phases
    ]


def timing(pair, phases):
    """Fixed span, matched public loads and original per-phase audit. No wall-clock inference."""
    require(
        [b.side for b in pair] == ["A", "B"] and len(phases) == WARMUP + PHASES + 1,
        "reversed control or incomplete payload",
    )
    fixtures = [replace(b.fixture, vectors=[p.pins for p in phases]) for b in pair]
    check_pair(fixtures, len(phases))
    specs, trials = {}, {}
    for b, fixture in zip(pair, fixtures, strict=True):
        cfg = io.settings(fixture, False, RAW_LIMIT)
        cfg.update(minTicks=SPAN - 1, maxTicks=SPAN - 1, quietTicks=24, settleTicks=4 * SPAN)
        require(
            fixture.period_gt == SPAN
            and fixture.group == 1
            and "levelTrace" not in cfg
            and "romProbe" not in cfg
            and len(phases) * SPAN <= RAW_LIMIT,
            "unmatched instrumentation or timing capacity",
        )
        spec, args = lab._trial(fixture, b.probes, targets(b, phases), cfg, 0)
        specs[b.side], trials[b.side] = spec, args
    require(
        specs["A"]["config"] == specs["B"]["config"]
        and len(specs["A"]["probes"]) == len(specs["B"]["probes"]) == 992,
        "different timing constraints or probe loads",
    )
    header = dict(
        format="minechip/array-file-timing-1",
        base=io.BASE,
        game="Java 26.4",
        boards=specs,
        capture=0,
        warmup=WARMUP,
        cycles=PHASES,
        vectors_sha256=io.sha(fixtures[0].vectors),
        orders=list(lab.ORDERS),
        max_jitter="1/10",
        half_gt=SPAN,
        transactions=OPERATIONS,
        warmup_transactions=32,
        sentinels=1,
        scored_gt=PHASES * SPAN,
    )
    return header, trials


class ColdTracker(probes.Tracker):
    """The parked partitions have different write counts from the original exposure."""

    def result(self, calls):
        result = all_gt.Tracker.result(self, calls)
        required = sum(p.rising and bool(p.we) and p.write_slot is not None for p in self.phases)
        per_word = self.board.spec.lanes if self.analog else self.board.width
        require(
            result["frames"] == 1 + len(self.phases) * SPAN
            and result["windows"] == required * per_word,
            "missing settled GTs, byte window or per-bit opening",
        )
        return result
