"""Device-order checks and a counterexample to unrestricted skew immunity.

Words for the isolated read sweep put an independent one-hot code into
each row and a common high bit into every row when there is room. They
are one legal valuation of the physical state already proved free. The
normal read/write trial starts at zero and drives only original contacts.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from struct import Struct

from rededa import lvs
from rededa.verify import levels, preview, ticks
from rededa.verify.memory_ticks import WordMonitor
from tools.weave3_micro.meter import digest, require

from . import banked_voltage_gt as wave, lab_io as io
from .byte_lab_vectors import bits


def tour(n):
    """Euler walk of the complete directed address graph, including every loop."""
    require(type(n) is int and 2 <= n <= 32, "unsupported address sweep")
    next_edge = [0] * n
    path, result = [0], []
    while path:
        x = path[-1]
        if next_edge[x] == n:
            result.append(path.pop())
        else:
            path.append(next_edge[x])
            next_edge[x] += 1
    result.reverse()
    require(
        len(result) == n * n + 1
        and len(set(zip(result, result[1:]))) == n * n
        and result[0] == result[-1] == 0,
        "incomplete address tour",
    )
    return tuple(result)


@dataclass(frozen=True)
class Step:
    drive: str
    words: tuple
    lamps: str
    address: int

    def enabled(self, row, lane):
        return False


def _read(view, words, code):
    s = view.master.spec
    w = s.width
    n = s.addr_bits
    value = dict(zip(s.rows, words, strict=True)).get(code, 0)
    return Step("0" * (w + n) + bits(code, n) + "0" * (s.groups + 1), words, bits(value, w), code)


def sweep(view):
    s = view.master.spec
    depth = len(s.rows)
    require(s.width >= depth, "every physical row needs a separate witness bit")
    shared = ((1 << s.width) - 1) ^ ((1 << depth) - 1)
    words = tuple((1 << i) | shared for i in range(depth))
    return tuple(_read(view, words, code) for code in tour(1 << s.addr_bits))


def staggered(view):
    """Two pins of one intended update, skewed by an entire settled phase."""
    rows = view.master.spec.rows
    for r, mid in enumerate(rows):
        for i, j in combinations(range(len(view.address)), 2):
            a, b = mid ^ (1 << i), mid ^ (1 << j)
            if a in rows and b in rows:
                words = tuple(int(k == r) for k in range(len(rows)))
                return tuple(_read(view, words, code) for code in (a, mid, b))
    raise ValueError("no occupied two-bit address corner for a staggered control")


def truth(view, words):
    """Independent bit-parallel evaluation of every actual read gate at every address."""
    n = 1 << len(view.address)
    mask = (1 << n) - 1
    width = view.master.spec.width
    table = {p: sum(1 << a for a in range(n) if a >> i & 1) for i, p in enumerate(view.address)}
    table.update(
        {p: mask if words[i // width] >> (i % width) & 1 else 0 for i, p in enumerate(view.q)}
    )
    for p in view.order:
        if p in table:
            continue
        f = 0
        for parent in view.graph[p]:
            f |= table[parent]
        table[p] = f ^ (mask if view.e.kind(p) in lvs.TORCH else 0)
    for j, p in enumerate(view.outputs):
        wanted = sum(
            1 << a for a, word in zip(view.master.spec.rows, words, strict=True) if word >> j & 1
        )
        require(table[p] == wanted, "wrong row, data bit, or missing-address default")
    return {p: 2 * x.bit_count() * (n - x.bit_count()) for p, x in table.items()}


def _drive(view, initial, phases, span):
    ops = []
    previous = initial.drive
    for k, step in enumerate(phases):
        now = 1 + k * span
        # A falling clock is the previously scheduled end of the high phase.
        if previous[-1] == "1" and step.drive[-1] == "0":
            ops.append((now, view.inputs[-1], 0))
        for p, a, b in zip(view.inputs[:-1], previous[:-1], step.drive[:-1], strict=True):
            if a != b:
                ops.append((now, p, 15 * int(b)))
        if previous[-1] == "0" and step.drive[-1] == "1":
            ops.append((now, view.inputs[-1], 15))
        previous = step.drive
    return ops


def _initial(view, phase):
    e = view.e
    inputs = {e.inputs[p]: int(c) for p, c in zip(view.inputs, phase.drive, strict=True)}
    width = view.master.spec.width
    state = {e.qpins[p]: phase.words[i // width] >> (i % width) & 1 for i, p in enumerate(view.q)}
    values = levels.settled(e, inputs, state)
    levels.passive_levels(e, values)
    devices = preview.devices_for(e, values)
    require(
        all(
            devices[p].initial == 15 * int(c)
            for p, c in zip(view.outputs, phase.lamps, strict=True)
        ),
        "physical starting word disagrees with the reference",
    )
    require(
        all(
            devices[p].initial == 15 * state[e.qpins[p]]
            and devices[p].side == (e.locks[p],)
            and devices[e.locks[p]].initial
            for p in view.q
        ),
        "Q cut differs from the actual locked storage",
    )
    return devices


def _roles(view):
    roles = {}
    frozen = {}
    for p in view.order:
        if p in view.e.qpins:
            frozen[p] = True
            roles[p] = "q"
        elif p in view.address:
            frozen[p] = False
            roles[p] = "public_address"
        else:
            static = [frozen[k] for k in view.graph[p]]
            frozen[p] = any(static)
            if p in view.outputs:
                roles[p] = "outlet"
            elif not frozen[p]:
                roles[p] = "literal" if len(view.timing.arrivals[p]) == 1 else "decode"
            elif p not in view.timing.dynamic:
                roles[p] = "stored_data"
            elif not all(static):
                roles[p] = "read_gate"
            else:
                roles[p] = "collector"
    return roles


def expose(view, rows, path, *, reverse, span, replay=False, mode="all_pairs"):
    """Record every changed device. Capture no time, output filtering or virtual drives."""
    require(
        mode in ("all_pairs", "staggered", "payload")
        and type(reverse) is bool
        and type(span) is int
        and span >= 16,
        "invalid stimulus or ordering",
    )
    first, phases = rows[0], rows[1:]
    require(phases and first.drive[-1] == "0", "missing stable initial state")
    q_index, width = {p: i for i, p in enumerate(view.q)}, view.master.spec.width
    if mode == "all_pairs":
        require(tuple(rows) == sweep(view), "not the full directed address sweep")
    if mode == "staggered":
        require(tuple(rows) == staggered(view), "different skew control")
    expected = truth(view, first.words) if mode == "all_pairs" else None
    devices = dict(sorted(_initial(view, first).items(), reverse=reverse))
    order = sorted(devices)
    index = {p: i for i, p in enumerate(order)}
    drives = _drive(view, first, phases, span)
    if reverse:
        drives.reverse()
    physical = WordMonitor(view.phy.stats, devices, {}, 65536, ()) if mode == "payload" else None
    roles = _roles(view)
    dynamic = view.timing.dynamic
    outputs = set(view.outputs)
    values = {p: d.initial for p, d in devices.items()}
    actual, timeline, anomalies = Counter(), Counter(), Counter()
    classes, all_counts, issues = Counter(), Counter(), {}
    previous = first
    seen = Counter()
    states = bytearray()
    active = 0
    now_high = 0
    wanted_edges = real_edges = 0
    raw = bytearray()
    codec = Struct("<IIB")

    def issue(tag, p, phase, extra):
        anomalies[tag] += 1
        issues.setdefault(tag, dict(site=p, phase=phase, detail=extra))

    def finish(k):
        nonlocal previous, wanted_edges
        phase = phases[k]
        for p, old, new in zip(view.outputs, previous.lamps, phase.lamps, strict=True):
            if values[p] != 15 * int(new):
                issue("unsettled_output", p, k, [new, values[p]])
            wanted_edges += int(old != new)
        if physical is not None:
            for i, p in enumerate(view.q):
                r, j = divmod(i, width)
                if values[p] != 15 * (phase.words[r] >> j & 1):
                    issue("wrong_word", p, k, [r, j, values[p]])
        value = sum(int(bool(values[p])) << j for j, p in enumerate(view.outputs))
        states.extend(value.to_bytes((width + 7) // 8, "little"))
        previous = phase
        seen.clear()

    class Watch:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, level):
            nonlocal active, now_high, real_edges
            k, dt = divmod(net.now - 1, span)
            while active < k:
                finish(active)
                active += 1
            if physical is not None:
                physical.changed_at(net, p, level)
            require(values[p] != level, "redundant physical event")
            values[p] = level
            now_high = max(now_high, dt)
            all_counts[devices[p].kind] += 1
            if p in roles:
                role = roles[p]
                classes[role] += 1
                actual[p] += 1
                seen[p] += 1
                if seen[p] > 1:
                    issue("repeat_" + role, p, k, [dt, level])
                if p in outputs:
                    real_edges += 1
                if p in q_index:
                    r, j = divmod(q_index[p], width)
                    if not phases[k].enabled(r, j // 4):
                        issue("unselected_write", p, k, [r, j, dt])
                if mode != "payload" and p in dynamic:
                    lo, hi = dynamic[p]
                    if not 2 * lo <= dt <= 2 * hi:
                        issue("arrival_outside_cone", p, k, [lo, hi, dt])
                    if p in outputs:
                        timeline[dt] += 1
            elif mode != "payload":
                issue("escaped_read_cone", p, k, [dt, level])
            raw.extend(codec.pack(net.now, index[p], level))
            if len(raw) >= 65536:
                record(raw)
                raw.clear()

    with wave._raw(path, replay) as record:
        net = ticks.Network(devices, monitor=Watch(), event_limit=10_000_000, trace_limit=2)
        result = net.run(drives, len(phases) * span)
        record(raw)
    while active < len(phases):
        finish(active)
        active += 1
    require(
        not result["pending"] and not result["warning_counts"], "pending or invalid physical run"
    )
    if expected is not None:
        for p, goal in expected.items():
            if actual[p] != goal:
                issue("total_" + roles[p], p, None, [goal, actual[p]])
    if physical is not None:
        openings = sum(s.mask.bit_count() * 8 for s in phases if s.rising)
        require(
            physical.opened == physical.closed == openings and not physical.active,
            "opening missing or lock still active",
        )
    else:
        openings = 0
    if mode == "staggered":
        require(
            first.lamps == phases[-1].lamps != phases[0].lamps
            and wanted_edges == 2
            and real_edges == 2
            and not issues,
            "missing physical skew counterexample",
        )
    return dict(
        format="minechip/async-address-wave-1",
        mode=mode,
        status="REJECT" if issues or mode == "staggered" else "SCREENED",
        java=False,
        scored=False,
        reverse=reverse,
        span_gt=span,
        phases=len(phases),
        duration_gt=span * len(phases),
        last_event_gt=now_high,
        windows=openings,
        boundary_words=[s.lamps for s in rows] if mode == "staggered" else None,
        boundary_addresses=[s.address for s in rows] if mode == "staggered" else None,
        expected_outlet_edges=wanted_edges,
        actual_outlet_edges=real_edges,
        extra_outlet_edges=real_edges - wanted_edges,
        distribution=dict(classes),
        devices_by_kind=dict(all_counts),
        arrival_gt=dict(sorted(timeline.items())),
        hazards=dict(anomalies),
        first=issues,
        truth_checked_sites=len(expected or {}),
        initial_words_sha256=io.sha(first.words),
        drives_sha256=io.sha(drives),
        physical_order_sha256=io.sha(order),
        observed_sha256=io.sha(list(states)),
        counts_sha256=io.sha(sorted(actual.items())),
        trace_sha256=digest(path),
    )
