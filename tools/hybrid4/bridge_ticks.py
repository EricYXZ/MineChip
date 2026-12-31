"""Independent GT screen for both bridge apertures and the live strength channels."""

from __future__ import annotations

from collections import Counter
from hashlib import sha256

from rededa.verify.ticks import Device, Network
from rededa.pnr import signal_strength as ss
from tools.weave3_micro.meter import require
from .bridge_extract import Extracted
from . import bridge_workload as wl


def devices(e):
    f = wl.initial(e.width)
    initial = e.levels(f.drive, f.held, f.front)
    result = {}
    for p, (op, parents, _, delay) in e.eq.items():
        kind = {"lever": "source", "constant": "source", "max": "wire", "lock": "repeater"}.get(
            op, op
        )
        split = op in ("compare", "subtract", "lock")
        priority = False
        if op in ("compare", "subtract", "lock", "repeater"):
            _, rear, _ = ss._parse(e.blocks[p])
            q = ss._add(p, ss._neg(rear))
            raw = e.blocks.get(q, "air")
            if raw.partition("[")[0] in ("repeater", "comparator"):
                name, direction, _ = ss._parse(raw)
                priority = name in ss._DIODES and ss._add(q, ss._neg(direction)) != p
        result[p] = Device(
            kind,
            parents[:1] if split else parents,
            parents[1:] if split else (),
            max(1, delay),
            initial[p],
            prioritize=priority,
        )
    return result


def buses(e):
    return {
        kind + "_" + port: tuple(e.probes[kind, port, j] for j in range(e.lanes))
        for kind, names in (("packed", ("a", "i")), ("bus", ("x", "t")))
        for port in names
    }


def _expected(frame, e):
    raw = frame.drive
    width = e.width
    a, i = int(raw[:width][::-1], 2), int(raw[width : 2 * width][::-1], 2)
    t = i if raw[-3] == "1" else a
    return [15 * int(value) for value in frame.front + frame.held + frame.held] + [
        word >> shift & 15 for word in (a, i, a, t) for shift in range(0, width, 4)
    ]


def estimate(board, rows, *, warmup=wl.WARMUP, sentinel=1, reverse=False):
    """Check every physical register, lamp and four measured 4-bit interfaces."""
    e = Extracted(board)
    lo, hi = warmup * wl.GROUP, len(rows) - sentinel * wl.GROUP
    period = 2 * e.delay + 144
    require(0 <= lo < hi <= len(rows) and not len(rows) % wl.GROUP, "invalid command sweep")
    signals = buses(e)
    names = ["sample"] * len(e.front) + ["commit"] * len(e.back) + ["lamp"] * len(e.outputs)
    names.extend(k for k, v in signals.items() for _ in v)
    points = (*e.front, *e.back, *e.outputs, *(p for v in signals.values() for p in v))
    index = {p: i for i, p in enumerate(points)}
    require(len(points) == len(index) == len(names), "aliased measurement")
    before = wl.initial(e.width)
    want = _expected(before, e)
    pending = {}
    drives = []
    for n, row in enumerate(rows):
        after = _expected(row, e)
        for i, (x, y) in enumerate(zip(want, after, strict=True)):
            if x != y:
                pending[n, i] = y
        parts = [
            (1 + n * period, p, int(b) * 15)
            for p, a, b in zip(e.inputs, before.drive, row.drive, strict=True)
            if a != b
        ]
        drives.extend(reversed(parts) if reverse else parts)
        before = row
        want = after
    hash_value = sha256()
    last = [0] * len(rows)
    output = [0] * len(rows)
    delays = {k: set() for k in set(names)}
    count = Counter()
    activity = Counter()
    network = devices(e)
    initial = {p: d.initial for p, d in network.items()}

    class Monitor:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, value):
            n, t = divmod(net.now - 1, period)
            last[n] = max(last[n], t)
            old = initial[p]
            initial[p] = value
            op = e.eq[p][0]
            if lo <= n < hi and op != "max":
                label = (
                    ("level" if value and old else "powered")
                    if op in ("compare", "subtract")
                    else op
                )
                activity[label] += 1
            if p not in index:
                return
            i = index[p]
            kind = names[i]
            expected = pending.pop((n, i), None)
            if value != expected:
                raise ValueError(
                    f"extra or incorrect {kind} edge at {p}, phase {n}, GT {t}: "
                    f"{old} -> {value}, expected {expected}"
                )
            fixed = t - (4 if kind == "lamp" and not value else 0)
            if lo <= n < hi:
                delays[kind].add(fixed)
                count[kind] += 1
                if kind == "lamp":
                    output[n] = max(output[n], fixed)
            hash_value.update(f"{n},{i},{fixed},{value}\n".encode("ascii"))

    result = Network(network, monitor=Monitor(), event_limit=10_000_000).run(
        drives, len(rows) * period
    )
    require(
        not result["pending"] and not result["warning_counts"] and max(last) + 14 < period,
        "unsettled GT model",
    )
    require(not pending, f"missing {len(pending)} registered or strength transitions")
    ticks = [max(16, k + 14) + 1 for k in last]
    latencies = [sum(ticks[n - wl.CAPTURE : n]) + output[n] for n in range(lo, hi) if output[n]]
    measured = ticks[lo:hi]
    cycles = (hi - lo) // wl.GROUP
    weights = dict(lever=18, repeater=6, torch=42, powered=12, level=6, lock=6)
    return dict(
        status="PASS",
        cycles=cycles,
        blocks=len(board.blocks),
        contacts_sha256=e.digest,
        delay_rt=e.delay,
        sample_rt=e.sample_rt,
        capture_rt=e.capture_rt,
        max_from_setup_rt=max(latencies) / 2,
        mean_ticks=sum(measured) / cycles,
        mean_phase_ticks=[sum(measured[i :: wl.GROUP]) / cycles for i in range(wl.GROUP)],
        edge_counts=dict(count),
        transition_gt={k: sorted(v) for k, v in sorted(delays.items())},
        trace_sha256=hash_value.hexdigest(),
        extra_edges=0,
        missing_edges=0,
        device_activity={k: v / cycles for k, v in sorted(activity.items())},
        estimated_calls_without_walls_or_lock_changes=sum(
            n * weights.get(k, 0) for k, n in activity.items()
        )
        / cycles,
    )
