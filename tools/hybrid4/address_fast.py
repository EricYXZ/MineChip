"""Price actual return columns against the frozen all-bit read suffix.

Every decision depends on side-locked launches and measured timing arcs.
Names are descriptive metadata only. An unchanged long tail can be the
critical path even after every faster individual receiver is converted.
"""
from __future__ import annotations

from dataclasses import dataclass
from graphlib import TopologicalSorter

from rededa.verify import lvs

from .address_capture import GUARD, Wave, _combine, bounds
from .short_bank_proof import check
from .short_bank_wave import _restore


@dataclass(frozen=True)
class Column:
    """A complete upward-facing stack from a real bulb to a clocked door."""

    bulb: tuple
    sensor: tuple
    actuator: tuple
    launch: tuple
    source: tuple
    stages: int
    late_rt: int
    required_rt: int


def ceiling(summary, suffix, half_rt):
    """The latest admissible *raw* address transition at this bank."""
    check(type(half_rt) is int and half_rt > 0, "invalid target half-period")
    timing = summary["timing"]
    read = [n - timing["release_rt"] for n in timing["output_rt"]]
    check(read and min(read) > 0 and timing["setup_rt"] >= GUARD,
          "incorrect original release offset")
    records = []
    for mode, legs in suffix["suffix"].items():
        check(len(legs["delay_rt"]) == len(read), "incomplete downstream timing table")
        for bit, (transfer, cost) in enumerate(zip(read, legs["delay_rt"], strict=True)):
            if cost is not None:
                check(type(cost) is int and cost >= 0, "invalid physical load")
                records.append((transfer + cost, bit, mode))
    check(bool(records), "no connected downstream endpoint")
    path, bit, mode = max(records)
    last = 2 * half_rt - 12 - path - GUARD
    check(last >= 0, "even an immediate read cannot meet this budget")
    return dict(half_rt=half_rt, controlling_bit=bit, controlling_path=mode, tail_rt=path,
                last_rt=last, guard_rt=GUARD, old_shortfall_rt=timing["release_rt"]-last-GUARD)


def _origins(projection):
    """Back-propagate each worst-case terminal deadline through the full cone."""
    devices, outputs, sources = _restore(projection)
    expected = bounds(projection)
    order = tuple(TopologicalSorter({q: d.rear for q, d in devices.items()}).static_order())
    signals = {}
    weight = {}
    for q, (_, _, d, lo, hi) in zip(sources, projection["sources"], strict=True):
        signals[q] = Wave(d + lo, d + hi, True, True, True, 1, 1)
    for q in order:
        if q in signals:
            continue
        rule = devices[q]
        dt = rule.delay_rt if rule.kind == "repeater" else int(
            rule.kind in ("compare", "observer", "torch")
        )
        inputs = [signals[p] for p in rule.rear]
        signals[q] = _combine(inputs, rule.kind, dt)
        weight[q] = signals[q].late - max(s.late for s in inputs)
    tail = dict.fromkeys(outputs, 0)
    for q in reversed(order):
        for u in devices[q].rear:
            tail[u] = max(tail.get(u, 0), tail[q] + weight[q])
    check(max(signals[q].late + tail[q] for q in sources) == expected["last_rt"],
          "forward and backward raw timing disagree")
    return devices, signals, tail, sources


def columns(projection, target):
    """Only a monotone wire directly after a real slave is allowed to move."""
    devices, signals, tail, sources = _origins(projection)
    candidates = []
    for bulb, dev in sorted(devices.items()):
        if dev.kind != "bulb":
            continue
        sensor, = dev.rear
        result = sensor
        count = 0
        while devices[result].kind == "observer":
            prev, = devices[result].rear
            check(prev == lvs.shift(result, lvs.UP), "misdirected launch observer")
            result = prev
            count += 1
        if count < 2 or devices[result].kind != "trapdoor":
            continue
        launcher, = devices[result].rear
        if devices[launcher].kind != "repeater" or len(devices[launcher].rear) != 1:
            continue
        source, = devices[launcher].rear
        if source not in sources or not signals[bulb].single:
            continue
        check(sensor == lvs.shift(bulb, lvs.UP)
              and result == lvs.shift(sensor, lvs.UP, count), "nonvertical bulb return")
        delay = signals[bulb].late + tail[bulb]
        candidates.append(Column(
            bulb, sensor, result, launcher, source, count, delay,
            max(0, delay - target["last_rt"]),
        ))
    required = {q: signals[q].late + tail[q] - target["last_rt"] for q in sources
                if signals[q].late + tail[q] > target["last_rt"]}
    selected = [c for c in candidates if c.required_rt]
    covered = {c.source for c in selected if c.stages - 1 >= c.required_rt}
    return tuple(selected), dict(
        observed=len(sources), available=len(candidates), required=len(required),
        unsupported=sorted(set(required) - covered),
        demands=[(q, signals[q].late + tail[q]) for q in sorted(sources)],
    )
