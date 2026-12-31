"""Conservative event preflight. Predicted tick budgets never enter timing scores."""

from __future__ import annotations

from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import require
from .mem_extract import Extracted
from .mem_workload import GROUP, JOINT_GROUP


def devices(e):
    initial = e.levels("0" * len(e.inputs), "0" * len(e.outputs), (0,) * e.depth)
    result = {}
    for p, (op, deps, _, delay) in e.eq.items():
        kind = {"lever": "source", "constant": "source", "max": "wire", "lock": "repeater"}.get(
            op, op
        )
        split = op in ("compare", "subtract", "lock")
        result[p] = Device(
            kind, deps[:1] if split else deps, deps[1:] if split else (), max(delay, 1), initial[p]
        )
    return result


class Monitor:
    pulse_nodes = frozenset()

    def __init__(self, e, period, rows, group):
        self.period = period
        self.group = group
        self.last = [0] * len(rows)
        self.edges = [0] * len(rows)
        self.changes = [0] * len(rows)
        self.out = [0] * len(rows)
        self.rows = rows
        self.lamps = {p: i for i, p in enumerate(e.outputs)}
        self.held = [0] * len(e.outputs)
        self.q = {cell.junction: key for key, cell in e.cells.items()}
        self.storage = dict.fromkeys(self.q, 0)
        self.cursor = 0

    def finish(self, n):
        for i in range(self.cursor, n):
            f = self.rows[i]
            require("".join(map(str, self.held)) == f.held, f"wrong captured value after phase {i}")
            bad = [
                (p, r, j)
                for p, (r, j) in self.q.items()
                if self.storage[p] != (f.words[r] >> (4 * j) & 15)
            ]
            require(not bad, f"unstable words after phase {i}: {bad[:3]}")
        self.cursor = n

    def changed_at(self, network, point, value):
        n, delta = divmod(network.now - 1, self.period)
        self.finish(n)
        self.last[n] = max(self.last[n], delta)
        self.changes[n] += 1
        if point in self.q:
            self.storage[point] = value
        if point in self.lamps:
            i = self.lamps[point]
            bit = int(bool(value))
            require(
                n % self.group == self.group - 2
                and bit == int(self.rows[n].held[i])
                and self.held[i] != bit,
                f"glitch at {n} on lamp {i}",
            )
            self.held[i] = bit
            self.edges[n] += 1
            self.out[n] = max(self.out[n], delta - (0 if bit else 4))


def estimate(board, rows, *, warmup=0, sentinel=0, joint=False):
    group = JOINT_GROUP if joint else GROUP
    capture = group - 2
    start = warmup * group
    stop = len(rows) - sentinel * group
    require(0 <= start < stop <= len(rows) and len(rows) % group == 0, "bad preflight range")
    e = Extracted(board)
    period = 2 * e.delay + 144
    monitor = Monitor(e, period, rows, group)
    prev = "0" * len(e.inputs)
    drives = []
    for i, f in enumerate(rows):
        drives.extend(
            (1 + i * period, p, int(bit) * 15)
            for p, bit, old in zip(e.inputs, f.drive, prev, strict=True)
            if old != bit
        )
        prev = f.drive
    result = Network(devices(e), monitor=monitor, event_limit=10_000_000).run(
        drives, period * len(rows)
    )
    require(
        not result["pending"] and not result["warning_counts"] and max(monitor.last) + 14 < period,
        f"unsettled preflight {result['warning_counts']}",
    )
    monitor.finish(len(rows))
    active = [max(16, v + 14) + 1 for v in monitor.last]
    delays = [
        sum(active[i - capture : i]) + monitor.out[i] for i in range(start, stop) if monitor.out[i]
    ]
    cycles = (stop - start) // group
    active = active[start:stop]
    return dict(
        status="PASS",
        cycles=cycles,
        delay_rt=e.delay,
        capture_rt=e.capture_rt,
        max_from_setup_rt=max(delays) / 2,
        mean_ticks=sum(active) / cycles,
        mean_phase_ticks=[sum(active[i::group]) / cycles for i in range(group)],
        modeled_changes=sum(monitor.changes[start:stop]),
        extra_output_edges=0,
        events=sum(monitor.edges[start:stop]),
    )


def joint_clearance(board):
    """Bound data and control on the falling write edge with fixed addresses.

    Both permissions disappear monotonically at the shared mismatch OR. The
    last possible clock-only closure bounds the actual closure from above.
    A changed WE may inject an earlier data front through the DAC inlet, or
    through any preceding row on its sense line. Include *every* such path
    while cutting only the retained feedback edge. An unrelated word cannot
    write at this address. Require every CLK path into this cell's data to
    cross another row's unselected, stable storage before excluding it.
    """
    from .mem_extract import _phase_distance

    e = Extracted(board)
    require(e.reads == 2, "joint release requires the RF control")
    eq = {p: (op, e.deps[p], a, d) for p, (op, _, a, d) in e.eq.items()}
    lo, hi = _phase_distance(eq, e.order, e.clock)
    early, _ = _phase_distance(eq, e.order, e.we)
    records = []
    for (r, j), cell in sorted(e.cells.items()):
        data, gate = e.eq[cell.write][1]
        ret = e.eq[cell.feedback][1][1]
        require(
            gate in hi and ret in hi and data in early,
            "unanalyzed aperture or disconnected shared sense bus",
        )
        # Each path from CLK or WE to the decoded mismatch is unate.
        for source in (e.clock, e.we):
            for dest, positive in ((gate, False), (ret, True)):
                signs = set()
                todo = [(dest, 0)]
                seen = set()
                while todo:
                    p, neg = todo.pop()
                    if (p, neg) in seen:
                        continue
                    seen.add((p, neg))
                    if p == source:
                        signs.add(not neg)
                        continue
                    op, parents, _, _ = eq[p]
                    require(
                        op in ("torch", "max", "repeater", "lever"), "non-monotone release logic"
                    )
                    todo.extend(
                        (q, neg ^ int(op == "torch")) for q in parents if source in e.support[q]
                    )
                require(signs == {positive}, "non-unate or disconnected write permission")
        stable = {other.junction for (row, col), other in e.cells.items() if row != r and col == j}
        visited = set()
        todo = [data]
        while todo:
            p = todo.pop()
            if p in visited or p in stable:
                continue
            visited.add(p)
            require(p != e.clock, "clock bypasses word selection onto shared data")
            todo.extend(q for q in e.deps[p] if q in lo)
        front = early[data]
        gap = front - hi[gate]
        handoff = lo[gate] - hi[ret]
        require(gap > 0 and handoff > 0, f"unsafe joint release row {r} lane {j}")
        records.append(
            dict(
                row=r,
                lane=j,
                latest_clock_close=hi[gate],
                earliest_disturbance=front,
                setup_margin=gap,
                handoff_margin=handoff,
            )
        )
    return dict(
        status="PASS",
        contacts_sha256=e.digest,
        rows=records,
        min_data_margin_rt=min(x["setup_margin"] for x in records),
        min_feedback_margin_rt=min(x["handoff_margin"] for x in records),
    )
