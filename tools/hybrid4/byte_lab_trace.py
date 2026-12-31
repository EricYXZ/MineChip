"""Streaming GT audit for a byte-addressed array using the original levelTrace reader.

The Java rig reports every comparator's OutputSignal and both sides of
all repeater locks. Other binary devices use the complete ordered block
watch. A strong solid is evaluated at the GT boundary from its physical
drivers. It is never interpreted as a Boolean block property.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from functools import lru_cache

from rededa.export import anvil
from tools.weave3_micro.meter import _csv, require

from . import byte_lab_vectors as v, lab_io as io
from .bridge_trace_gt import _flags, _frame, _physical


@lru_cache(maxsize=256)
def _value(raw):
    kind, attrs = anvil._parse(raw)
    if kind in {"comparator", "repeater"}:
        return _flags(raw)
    if kind in {"redstone_torch", "redstone_wall_torch", "redstone_lamp"}:
        return 15 * int(attrs.get("lit", "true" if kind != "redstone_lamp" else "false") == "true")
    require(kind == "lever", "non-electrical or missing watched state")
    return 15 * int(attrs.get("powered", "false") == "true")


def settings(board):
    """One attribution area plus all other receivers. Raw calls include air."""
    limit = 1_000_000
    config = io.settings(board.fixture, True, limit)
    config["levelTrace"] = dict(
        format="minechip/level-trace-1",
        mode="cold",
        probeCount=len(board.comparators) + len(board.locks),
        sections=[[list(p) for p in sorted(board.q.values())]],
    )
    return config


def _expanded(union, p, stack=()):
    require(p not in stack, "unbroken all-solid path")
    kind, parents, _, _ = union[p]
    if kind != "max":
        return (p,)
    require(parents, "floating contact")
    return tuple(dict.fromkeys(x for q in parents for x in _expanded(union, q, stack + (p,))))


def window(role, selected, prior, after, old, final):
    """Exact expected amplitude sequences, including the two apertures per pulse."""
    if role == "write":
        return [after, 0] if selected and after else []
    if role == "feedback":
        return ([0] if prior else []) + ([after] if after else []) if selected else []
    if role in ("word", "write_gate", "feedback_gate"):
        return ([0, 15] if role == "write_gate" else [15, 0]) if selected else []
    return [final] if old != final else []


class Tracker:
    standalone = False

    def __init__(self, path, board, phases):
        self.board = board
        self.phases = phases
        self.probes = board.comparators + board.locks
        self.cmp_count = len(board.comparators)
        self.ids = {p: i for i, p in enumerate(self.probes)}
        self.values = [-1] * len(self.probes)
        self.deltas = _csv(path / "levels.csv")
        self.clock = _csv(path / "wallclock.csv")
        self.notes = defaultdict(list)
        self.raw = {}
        self.changes = Counter()
        self.minimum = Counter()
        self.extra = Counter()
        self.missing = Counter()
        self.sub_gt = Counter()
        self.wrong = Counter()
        self.first = {}
        self.ticks = self.calls = self.count = self.analog_edits = self.windows = 0
        self.parts = [0, 0]
        self.last_gt = -1
        self.old_q = phases[0].words
        self.leaves = {}
        self.analog = board.side == "B"
        if self.analog:
            for key, p in board.electrodes.items():
                self.leaves[key] = _expanded(board.union, p)
            require(len(self.leaves) == 784, "partial voltage electrode registration")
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
        self.last = {}
        self.raw_flags = {}

    def start(self, states, tick, expected):
        require(
            self.last_gt < 0 and states.keys() == self.board.blocks.keys(),
            "duplicate tracker startup or partial image",
        )
        _frame(self.deltas, tick, -1, self.values, 2, self.cmp_count)
        for i, p in enumerate(self.probes):
            require(
                _physical(self.values[i]) == _flags(states[p])
                and expected[p] == self.values[i] & 15,
                "initial physical signal mismatch",
            )
            self.raw_flags[i] = _flags(states[p])
            self.raw[p] = self.values[i] & 15
        for p in self.guarded - self.ids.keys():
            if self.analog and p in self.board.union and self.board.union[p][0] == "constant":
                self.raw[p] = self.board.union[p][2]
            else:
                self.raw[p] = _value(states[p]) & 15
        self.last = {key: max(self.raw[p] for p in parents) for key, parents in self.leaves.items()}
        if self.analog:
            stable = self.board.values(self.phases[0])
            require(
                all(self.last[k] == stable[p] for k, p in self.board.electrodes.items()),
                "startup terminal differs from physical driver cone",
            )
        else:
            require(all(self.values[i] & 16 for i in self.qids), "unlocked binary startup")
        self.last_gt = tick

    def note(self, p, tick, before, after):
        if p not in self.guarded and p not in self.ids:
            return
        old, new = _value(before), _value(after)
        if old != new:
            self.notes[tick].append((p, old, new))

    def _issue(self, category, key, index, wanted, got):
        role = key[1]
        getattr(self, category)[role] += 1
        self.first.setdefault(
            category + "/" + role, dict(phase=index, endpoint=key, wanted=wanted, observed=got)
        )

    def _tick(self, tick, index, observed, locks):
        edits, calls = _frame(self.deltas, tick, index, self.values, 2, self.cmp_count)
        official = next(self.clock, None)
        require(
            official is not None
            and int(official["gt"]) == tick == self.last_gt + 1
            and int(official["segment"]) == index
            and int(official["neighbor_calls"]) == sum(calls),
            "missing GT or inconsistent section charges",
        )
        self.last_gt = tick
        self.ticks += 1
        self.calls += sum(calls)
        for k, n in enumerate(calls):
            self.parts[k] += n
        changed = set()
        flags = set()
        switched = set()
        for p, old, new in self.notes.pop(tick, ()):
            j = self.ids.get(p)
            if j is not None:
                require(self.raw_flags[j] == old, "broken physical watch continuity")
                self.raw_flags[j] = new
                flags.add(j)
            else:
                require(self.raw[p] == old & 15, "binary watch predecessor changed")
                self.raw[p] = new & 15
                changed.update(self.targets[p])
            if p in self.guarded:
                for mask in (15, 16):
                    if (old ^ new) & mask:
                        if (p, mask) in switched:
                            for key in self.targets[p]:
                                self._issue(
                                    "sub_gt",
                                    key,
                                    index,
                                    "one visible edge per GT",
                                    (tick, old, new),
                                )
                        switched.add((p, mask))
        for j, old, new in edits:
            p = self.probes[j]
            require(
                _physical(old) == _physical(new) or j in flags,
                "missing powered/locked block witness",
            )
            if j < self.cmp_count and old and new:
                self.analog_edits += 1
            if not self.analog:
                require((new & 15) in (0, 15), "non-binary magnitude on W3")
                if j in self.qids:
                    r, bit = self.qids[j]
                    if (old ^ new) & 16:
                        locks[bit, "locked", r].append(int(bool(new & 16)))
                    if (old ^ new) & 15 and new & 16:
                        self._issue("wrong", (bit, "locked_write", r), index, "open", (tick, new))
            self.raw[p] = new & 15
            changed.update(self.targets.get(p, ()))
        for j in flags:
            require(
                self.raw_flags[j] == _physical(self.values[j]), "GT and physical flags disagree"
            )
        for key in sorted(changed):
            value = max(self.raw[p] for p in self.leaves[key])
            if value != self.last[key]:
                observed[key].append((tick, value))
                self.last[key] = value

    def _compare(self, key, index, wanted, got):
        role = key[1]
        self.minimum[role] += len(wanted)
        self.changes[role] += len(got)
        if wanted != got:
            if len(got) > len(wanted):
                what = "extra"
            elif len(got) < len(wanted):
                what = "missing"
            else:
                what = "wrong"
            self._issue(what, key, index, wanted, got)
            if what != "wrong":
                getattr(self, what)[role] += abs(len(wanted) - len(got)) - 1

    def sample(self, index, timing, drive, lights, image, levels):
        phase = self.phases[index]
        require(index == self.count and phase.pins == (drive, lights), "substituted phase payload")
        start, end = int(timing["start_tick"]), int(timing["sample_tick"])
        old = dict(self.last)
        changed = defaultdict(list)
        locks = defaultdict(list)
        for tick in range(start, end + 1):
            self._tick(tick, index, changed, locks)
        require(not self.notes, "events outside the declared GT interval")
        for j, p in enumerate(self.probes):
            require(
                (self.values[j] & 15) == levels[p]
                and _physical(self.values[j]) == _flags(image[p]),
                f"probe or lock mismatch at phase {index}, {p}: raw {self.values[j]}, expected {levels[p]}",
            )
        stable = self.board.values(phase)
        for key, parents in self.leaves.items():
            j, role, *other = key
            row = other[0] if other else None
            activity = changed.get(key, [])
            actual = [value for _, value in activity]
            relative = [(tick - start, value) for tick, value in activity]
            if self.analog:
                if role == "strobe":
                    self._compare(key, index, [(6, 15), (14, 0)] if phase.rising else [], relative)
                    continue
                if role == "sample_q":
                    final = phase.words[row] >> (j * 4) & 15
                else:
                    final = stable[self.board.electrodes[key]]
                selected = phase.enabled(row, j)
                prior = self.old_q[phase.wa] >> (4 * j) & 15
                after = phase.words[phase.wa] >> (4 * j) & 15
                expected = window(role, selected, prior, after, old[key], final)
                if role in ("write_gate", "feedback_gate"):
                    e = self.board.channels[j]
                    if role == "write_gate":
                        a, b = e.open_rt, e.close_rt
                        self.windows += int(selected)
                    else:
                        a = b = e.inhibit_rt
                    moments = (
                        [(2 * (a + 3), expected[0]), (2 * (b + 7), expected[1])] if selected else []
                    )
                    self._compare(key, index, moments, relative)
                    continue
                if role in ("q", "retained", "sample_q") and not selected:
                    require(old[key] == final, "reference changed an unselected nibble")
            else:
                selected = phase.enabled(row, j // 4)
                final = stable[parents[0]]
                if role == "lock_gate":
                    expected = [0, 15] if selected else []
                    self.windows += int(selected)
                    if len(activity) == 2 and activity[1][0] - activity[0][0] != 8:
                        self._issue("wrong", key, index, "4 RT lock window", relative)
                else:
                    expected = [final] if old[key] != final else []
                if role == "q":
                    self._compare(
                        (j, "locked", row),
                        index,
                        [0, 1] if selected else [],
                        locks.get((j, "locked", row), []),
                    )
                    require(old[key] == final or selected, "reference changed an unselected bit")
            self._compare(key, index, expected, actual)
            require(self.last[key] == final, "settled voltage/contact mismatch")
        self.old_q = phase.words
        self.count += 1

    def summary(self):
        return dict(
            format="minechip/byte-gt-1",
            side=self.board.side,
            status="REJECT" if self.first else "OBSERVED",
            frames=self.ticks + int(self.last_gt >= 0),
            phases=self.count,
            voltage_endpoints=len(self.board.electrodes),
            physical_q=len(self.board.q),
            width=v.WIDTH * v.DEPTH,
            probe_count=len(self.probes),
            windows=self.windows,
            actual=dict(self.changes),
            minimum=dict(self.minimum),
            extra=dict(self.extra),
            missing=dict(self.missing),
            wrong=dict(self.wrong),
            sub_gt=dict(self.sub_gt),
            first=self.first,
            calls=self.calls,
            neighbor_call_split=self.parts,
            nonzero_amplitude_edits=self.analog_edits,
        )

    def result(self, calls):
        expected = sum(p.mask.bit_count() for p in self.phases if p.rising)
        expected *= 2 if self.analog else 8
        require(
            self.count == len(self.phases)
            and self.calls == calls
            and self.windows == expected
            and next(self.clock, None) is None
            and next(self.deltas, None) is None
            and not self.notes,
            "incomplete GT audit or unattributed neighbor calls",
        )
        return self.summary()
