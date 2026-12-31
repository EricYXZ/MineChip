"""Stream a signed independent-address controller using the existing GT delta reader."""

from __future__ import annotations

from collections import Counter, defaultdict

from tools.weave3_micro.meter import _csv, require

from . import byte_lab_trace as trace
from .byte_rf_observe_board import HALF_GT


def settings(board):
    result = trace.settings(board)
    # Harness timestamps are inclusive. A scheduled edge, a quiet period and
    # a settled sample must fit the same number of frames on both boards.
    result.update(minTicks=HALF_GT - 1, maxTicks=HALF_GT - 1)
    return result


class Tracker(trace.Tracker):
    """Preserve the original meter's per-device checks without its 8-row wiring table."""

    def __init__(self, path, board, phases):
        self.board, self.phases = board, phases
        self.probes = board.comparators + board.locks
        self.cmp_count = len(board.comparators)
        self.ids = {p: i for i, p in enumerate(self.probes)}
        self.values = [-1] * len(self.probes)
        self.deltas, self.clock = _csv(path / "levels.csv"), _csv(path / "wallclock.csv")
        self.notes = defaultdict(list)
        self.raw, self.first = {}, {}
        self.changes, self.minimum, self.extra = Counter(), Counter(), Counter()
        self.missing, self.sub_gt, self.wrong = Counter(), Counter(), Counter()
        self.ticks = self.calls = self.count = self.analog_edits = self.windows = 0
        self.parts = [0, 0]
        self.last_gt = -1
        self.old_q = phases[0].words
        self.leaves = {}
        self.analog = board.side == "B"
        if self.analog:
            for key, p in board.electrodes.items():
                self.leaves[key] = trace._expanded(board.union, p)
            require(
                len(self.leaves) == board.spec.lanes * (10 * board.depth + 19),
                "incomplete analog monitor",
            )
            for (r, j), p in board.q.items():
                self.leaves[j, "sample_q", r] = (p,)
            self.leaves[0, "strobe"] = (board.clocked.pulse,)
        else:
            for (r, j), p in board.q.items():
                self.leaves[j, "q", r] = (p,)
                self.leaves[j, "lock_gate", r] = (board.lock_drivers[p],)
            for i, p in enumerate(board.drivers):
                self.leaves[i, "output"] = (p,)
        self.targets = defaultdict(list)
        for key, parents in self.leaves.items():
            for p in parents:
                self.targets[p].append(key)
        self.guarded = set(self.targets)
        self.qids = {self.ids[p]: (r, j) for (r, j), p in board.q.items()}
        require(
            len(self.ids) == len(self.probes)
            and len(self.qids) == len(board.q)
            and self.guarded <= board.blocks.keys(),
            "unobservable or aliased GT monitor",
        )
        self.last, self.raw_flags = {}, {}

    def sample(self, index, timing, drive, lights, image, levels):
        require(
            int(timing["sample_tick"]) - int(timing["start_tick"]) == HALF_GT - 1,
            "incomplete or asymmetric half cycle",
        )
        super().sample(index, timing, drive, lights, image, levels)

    def summary(self):
        return dict(
            super().summary(),
            format="minechip/native-file-gt-1",
            width=self.board.spec.state_bits,
            roles=len(self.leaves),
            monitored_device_sites=len(self.guarded),
            half_gt=HALF_GT,
        )

    def result(self, calls):
        result = super().result(calls)
        require(
            result["frames"] == 1 + len(self.phases) * HALF_GT
            and result["windows"] == 2 * len(self.board.q),
            "short trace or missing real retention aperture",
        )
        return result
