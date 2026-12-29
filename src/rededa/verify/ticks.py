"""Deterministic game-tick event model for a bounded, extracted redstone network.

Values are signal strengths, not truth-table tokens. Observers watch *changes*.
This model does not order updates by chunk, simulate random ticks or certify a world.
"""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import count

KINDS = {
    "source",
    "torch",
    "repeater",
    "compare",
    "subtract",
    "observer",
    "bulb",
    "lamp",
    "rail",
    "wall",
    "trapdoor",
    "wire",
}
# Includes the physical observers in each return shaft. The large reference
# processor needs over a million devices even though its RTL is much smaller.
MAX_DEVICES = 1_500_000


@dataclass(frozen=True, slots=True)
class Device:
    kind: str
    rear: tuple = ()
    side: tuple = ()
    delay_rt: int = 1
    initial: int = 0
    powered: bool = False
    prioritize: bool = False


def _strength(value):
    if type(value) is not int or not 0 <= value <= 15:
        raise ValueError("expected an integer signal strength in 0..15")
    return value


def _gt(value):
    if type(value) is not int or not 0 <= value <= 10_000_000:
        raise ValueError("time must be an integer in 0..10000000 GT")
    return value


class Network:
    """One independent run. Equal-priority updates follow deterministic insertion order."""

    def __init__(
        self, devices, *, probes=None, event_limit=2_000_000, trace_limit=4096, monitor=None
    ):
        if not devices or len(devices) > MAX_DEVICES:
            raise ValueError(f"tick model requires 1..{MAX_DEVICES} devices")
        if not 1 <= event_limit <= 10_000_000 or not 2 <= trace_limit <= 100_000:
            raise ValueError("invalid update or trace limit")
        self.monitor = monitor
        self.devices = dict(devices)
        self.probes = dict(probes or {})
        self.watched = defaultdict(list)
        self.probe_values = {}
        for name, p in self.probes.items():
            if p not in self.devices:
                raise ValueError(f"unknown tick probe {name}")
            self.watched[p].append(name)
        self.fanout = defaultdict(list)
        self.values = {}
        self.powered = set()
        for p, d in self.devices.items():
            if d.kind not in KINDS or type(d.delay_rt) is not int or not 1 <= d.delay_rt <= 4:
                raise ValueError(f"invalid device or repeater delay at {p}")
            if (d.kind == "source" and (d.side or d.rear)) or (
                d.kind == "observer" and len(d.rear) != 1
            ):
                raise ValueError(f"invalid driver count at {p}")
            if d.side and d.kind not in ("repeater", "compare", "subtract"):
                raise ValueError(f"unexpected side input at {p}")
            for source in dict.fromkeys((*d.rear, *d.side)):
                if source not in self.devices:
                    raise ValueError(f"missing tick driver {source} at {p}")
                self.fanout[source].append(p)
            self.values[p] = _strength(d.initial)
            for name in self.watched.get(p, ()):
                self.probe_values[name] = d.initial
            if d.powered:
                self.powered.add(p)
        self.now = 0
        self.queue = []
        self.pending = set()
        self.order = count()
        self.recent = defaultdict(deque)
        self.cooldown = {}
        self.alerts = []
        self.warning_counts = Counter()
        self.histogram = Counter()
        self.counts = Counter()
        self.changes = 0
        self.updates = 0
        self.trace_limit = trace_limit
        self.event_limit = event_limit
        self.trace = []
        self._dirty = False
        self._used = False
        self._last_change = {}
        self._last_drive = 0

    def _alert(self, kind, p, **extra):
        self.warning_counts[kind] += 1
        if len(self.alerts) < 256:
            self.alerts.append(dict(kind=kind, gt=self.now, position=p, **extra))

    def _schedule(self, p, delay, priority=0):
        if p not in self.pending:
            self.pending.add(p)
            heappush(self.queue, (self.now + delay, priority, next(self.order), p, None))

    def _target(self, d):
        rear = max((self.values[x] for x in d.rear), default=0)
        if d.kind == "torch":
            return 0 if rear else 15
        if d.kind in ("subtract", "compare"):
            side = max((self.values[x] for x in d.side), default=0)
            if d.kind == "subtract":
                return max(0, rear - side)
            return rear if rear >= side else 0
        if d.kind == "wire":
            return rear
        return 15 if rear else 0

    def _locked(self, d):
        return any(self.values[x] for x in d.side)

    def _change(self, p, value):
        # Breadth-first propagation avoids recursion through tall wall shafts.
        changes = deque([(p, value)])
        while changes:
            q, v = changes.popleft()
            old = self.values[q]
            if old == v:
                continue
            self.values[q] = v
            if self.monitor is not None:
                self.monitor.changed_at(self, q, v)
            kind = self.devices[q].kind
            if kind != "source":
                self.changes += 1
                self.histogram[self.now] += 1
                self.counts[kind] += 1
            if q in self.watched:
                for name in self.watched[q]:
                    self.probe_values[name] = v
                self._dirty = True
                if kind != "source":
                    last = self._last_change.get(q)
                    if (
                        last is not None
                        and last >= self._last_drive
                        and kind not in ("observer", "bulb")
                        and (self.monitor is None or q not in self.monitor.pulse_nodes)
                    ):
                        self._alert("GLITCH", q, width_gt=self.now - last)
                    self._last_change[q] = self.now
            self._charge()
            for dest in self.fanout.get(q, ()):
                d = self.devices[dest]
                k = d.kind
                current = self.values[dest]
                if k == "observer":
                    if dest in self.pending or current:
                        # The trailing edge of a previous observer pulse is expected.
                        restored = (
                            kind == "rail"
                            and not v
                            and len(self.devices[q].rear) == 1
                            and self.devices[self.devices[q].rear[0]].kind == "observer"
                        )
                        if kind != "observer" and not restored:
                            self._alert("OBSERVER_BUSY", dest)
                    else:
                        self._schedule(dest, 2)
                    continue
                target = self._target(d)
                if k == "bulb":
                    if target and dest not in self.powered:
                        self.powered.add(dest)
                        changes.append((dest, 0 if current else 15))
                    elif not target:
                        self.powered.discard(dest)
                elif k == "repeater":
                    if not self._locked(d) and target != current:
                        self._schedule(
                            dest, 2 * d.delay_rt, -3 if d.prioritize else (-2 if current else -1)
                        )
                elif k == "torch":
                    if target != current and dest not in self.cooldown:
                        self._schedule(dest, 2)
                elif k in ("compare", "subtract"):
                    if target != current:
                        self._schedule(dest, 2, -1 if d.prioritize else 0)
                elif k == "lamp" and not target:
                    if current:
                        self._schedule(dest, 4)
                elif target != current:
                    changes.append((dest, target))

    def _tick(self, p):
        d = self.devices[p]
        current = self.values[p]
        kind = d.kind
        if kind == "observer":
            if not current:
                self._schedule(p, 2)
            self._change(p, 0 if current else 15)
            return
        target = self._target(d)
        if kind == "repeater":
            if self._locked(d):
                return
            # A short positive pulse is stretched to the selected delay.
            if not current and not target:
                self._schedule(p, 2 * d.delay_rt, -2)
                target = 15
        elif kind == "torch":
            self.cooldown.pop(p, None)
            if current and not target:
                recent = self.recent[p]
                while recent and self.now - recent[0] > 60:
                    recent.popleft()
                recent.append(self.now)
                if len(recent) >= 8:
                    self.cooldown[p] = self.now + 160
                    self._alert("TORCH_BURNOUT", p, recover_gt=self.now + 160)
                    self._schedule(p, 160)
        self._change(p, target)

    def _charge(self):
        self.updates += 1
        if self.updates > self.event_limit:
            raise ValueError(
                "tick simulation event budget exceeded; shorten the trace or check feedback"
            )

    def _sample(self, gt):
        self._dirty = False
        if len(self.trace) < self.trace_limit:
            self.trace.append(dict(gt=gt, signals=self.probe_values.copy()))
        elif not self.warning_counts["TRACE_TRUNCATED"]:
            self._alert("TRACE_TRUNCATED", None)

    def run(self, drives, until):
        """Drives are (GT, source, strength). Device initial levels must be at rest."""
        if self._used:
            raise ValueError("create a new tick network for an independent experiment")
        self._used = True
        until = _gt(until)
        used = set()
        for gt, p, value in drives:
            if (
                _gt(gt) > until
                or p not in self.devices
                or self.devices[p].kind != "source"
                or (gt, p) in used
                or len(used) >= min(self.event_limit, 100_000)
            ):
                raise ValueError(f"invalid, duplicate or excessive drive at {gt} GT for {p}")
            used.add((gt, p))
            heappush(self.queue, (gt, -4, next(self.order), p, _strength(value)))
        # Always record the GT 0 frame, even if the only drive repeats an idle level.
        self._dirty = True
        while self.queue and self.queue[0][0] <= until:
            gt, _, _, p, value = heappop(self.queue)
            if self.now != gt and self._dirty:
                self._sample(self.now)
            self.now = gt
            self._charge()
            if value is not None:
                if self.values[p] != value:
                    self._last_drive = gt
                    self._change(p, value)
            else:
                self.pending.remove(p)
                self._tick(p)
        if self._dirty:
            self._sample(self.now)
        if not self.trace or self.trace[-1]["gt"] != until:
            self._sample(until)
        if self.pending:
            self.now = until
            self._alert("PENDING", None, at_horizon_gt=until, devices=len(self.pending))
        return dict(
            format="minechip/gt-preview-1",
            scope="offline-prediction",
            until_gt=until,
            predicted_changes=self.changes,
            peak_changes_per_gt=max(self.histogram.values(), default=0),
            changes_by_kind=dict(self.counts),
            pending=len(self.pending),
            warnings=self.alerts,
            warning_counts=dict(self.warning_counts),
            samples=self.trace,
            final=self.probe_values.copy(),
        )
