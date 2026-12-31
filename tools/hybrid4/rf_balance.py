"""Level the physical address literals before each RF sense selection.

This pass changes existing repeater delays only. The control graph comes from
electrical extraction and can be translated, mirrored or transposed. Its
integer audit is a separate check of every allowed address transition. Gate
levels in that audit are the real full-strength inhibitions at sense inputs.
"""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256

from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import require

from .mem_extract import Extracted


def _extract(board):
    if any(raw.partition("[")[0] == "barrel" for raw in board.blocks.values()):
        from .rom_extract import Extracted as Socket

        e = Socket(board)
        e.read_inhibited = frozenset()
        return e
    return Extracted(board)


def _addresses(e, port):
    if hasattr(e, "barrels"):
        return e.inputs[: e.aw]
    offset = e.width + (port + 1) * e.aw
    return e.inputs[offset : offset + e.aw]


def _mask(e, port, row, lane):
    return (
        e.probes["read", row, lane] if hasattr(e, "barrels") else e.probes["read", port, row, lane]
    )


def _taps(e, port):
    return {
        (r, j): e.eq[_mask(e, port, r, j)][1][1] for r in range(e.depth) for j in range(e.lanes)
    }


def _path(e, source, dest):
    """Find the unique causal path of a literal into this row's select line."""
    q = dest
    result = []
    while q != source:
        require(e.eq[q][0] in {"torch", "max", "repeater"}, "illegal sense decoder primitive")
        result.append(q)
        parents = [p for p in e.deps[q] if source in e.support[p]]
        require(len(parents) == 1, "missing or reconvergent sense literal")
        (q,) = parents
    return result


def _delays(e, path):
    return sum(e.eq[p][3] for p in path)


def _identity(e, starts, transposed):
    if starts is None:
        return
    require(len(starts) == e.reads, "wrong number of address origins")
    for port, z in enumerate(starts):
        pins = _addresses(e, port)[:-1]
        axes = [i for i in (0, 2) if len({p[i] for p in pins}) == 1]
        require(
            len(axes) == 1
            and pins[0][axes[0]] == z
            and (transposed is None or (axes[0] == 0) == transposed),
            "read address origin disagrees with physical levers",
        )


def _plan(e):
    """Use shared rail segments before spending delay on individual branches."""
    changes = {}
    for port in range(e.reads):
        pins = _addresses(e, port)
        taps = _taps(e, port)
        routes = {
            (key, bit): _path(e, p, g) for key, g in taps.items() for bit, p in enumerate(pins)
        }
        lengths = {k: _delays(e, path) for k, path in routes.items()}
        targets = {k: max(lengths[k, b] for b in range(e.aw)) for k in taps}
        for bit, pin in enumerate(pins):
            need = {k: targets[k] - lengths[k, bit] for k in taps}
            consumers = defaultdict(set)
            for k in taps:
                for q in routes[k, bit]:
                    if e.eq[q][0] == "repeater" and e.support[q] == {pin}:
                        consumers[q].add(k)
            for q, sinks in sorted(
                consumers.items(), key=lambda s: (-len(s[1]), e.arr[s[0]], s[0])
            ):
                delay = e.eq[q][3]
                increment = min(4 - delay, min(need[k] for k in sinks))
                if increment:
                    require(q not in changes, "overlapping read-control assignments")
                    changes[q] = delay + increment
                    for k in sinks:
                        need[k] -= increment
            require(
                not any(need.values()),
                f"insufficient read-rail delay on port {port}, literal {bit}",
            )
    return changes


def balance(board, starts=None, *, transposed=None):
    """Adjust a newly built array in place. A caller can also use the return value."""
    e = _extract(board)
    _identity(e, starts, transposed)
    edits = {}
    for p, delay in _plan(e).items():
        raw = board.blocks[p]
        original = f"delay={e.eq[p][3]}"
        require(
            raw.startswith("repeater[") and raw.count(original) == 1, "expected explicit repeater"
        )
        edits[p] = raw.replace(original, f"delay={delay}")
    board.blocks.update(edits)
    return board


def _trunk(e, port, lane):
    """Measure from each isolated branch to the common ADC input downstream."""
    gates = {_mask(e, port, r, lane): r for r in range(e.depth)}
    inlet = e.probes.get(("inlet", lane)) if not port else None
    pending = [(e._bus(port, lane), 0)]
    distance = {}
    while pending:
        p, down = pending.pop()
        if p == inlet:
            continue
        kind, parents, _, delay = e.eq[p]
        if p in gates:
            require(gates[p] not in distance, "reconvergent read terminal")
            distance[gates[p]] = down + delay
            continue
        require(
            kind == "max" or (kind == "compare" and len(parents) == 1),
            "unexpected logic between sense mask and receiver",
        )
        pending.extend((q, down + delay) for q in parents)
    require(set(distance) == set(range(e.depth)), "unobserved sense branch")
    return distance


def _timing(e):
    ports = []
    for port in range(e.reads):
        pins = _addresses(e, port)
        dest = _taps(e, port)
        tracks = [_trunk(e, port, j) for j in range(e.lanes)]
        row_times = []
        for (row, lane), q in sorted(dest.items()):
            times = [_delays(e, _path(e, p, q)) for p in pins]
            require(len(set(times)) == 1, f"skewed read address at {port}, row {row}, lane {lane}")
            inhibit = _delays(e, _path(e, e.we, q)) if port in e.read_inhibited else None
            require(
                inhibit is None or inhibit <= times[0],
                f"WE reaches port {port}, row {row}, lane {lane} after address",
            )
            row_times.append(
                dict(
                    row=row,
                    lane=lane,
                    address_rt=times[0],
                    we_rt=inhibit,
                    to_adc_rt=tracks[lane][row],
                    adc_arrival_rt=times[0] + tracks[lane][row],
                )
            )
        spreads = []
        for j in range(e.lanes):
            arrivals = {v["adc_arrival_rt"] for v in row_times if v["lane"] == j}
            spreads.append(max(arrivals) - min(arrivals))
        ports.append(dict(port=port, rows=row_times, max_adc_skew_rt=max(spreads)))
    return ports


def _commands(depth, with_we):
    # Read addresses may change when a new transaction starts. During the
    # closing edge WE may fall, but the addresses must remain stable.
    for old in range(depth):
        for new in range(depth):
            yield old, False
            yield new, False
            if with_we:
                yield old, False
                yield new, True
                yield new, False


class _Monitor:
    pulse_nodes = frozenset()

    def __init__(self, e, commands, taps, period):
        self.e, self.commands, self.taps, self.period = e, commands, taps, period
        self.seen = set()
        self.digest = sha256()

    def changed_at(self, network, point, value):
        if point not in self.taps:
            return
        i, gt = divmod(network.now - 1, self.period)
        require(0 <= i < len(self.commands), "decoder did not settle in its phase")
        port, row, lane = self.taps[point]

        def inhibited(cmd):
            address, we = cmd
            return int(address != row or (we and port in self.e.read_inhibited)) * 15

        old = inhibited(self.commands[i - 1] if i else (0, False))
        new = inhibited(self.commands[i])
        require(
            value == new and new != old and (i, point) not in self.seen,
            f"spurious read gate edge at {point}, phase {i}, offset {gt}",
        )
        self.seen.add((i, point))
        self.digest.update(f"{i},{gt},{port},{row},{lane},{value}\n".encode("ascii"))


def _verify_edges(e):
    taps = {q: (port, r, j) for port in range(e.reads) for (r, j), q in _taps(e, port).items()}
    require(len(taps) == e.depth * e.lanes * e.reads, "missing or aliased sense controls")
    closure = set()
    pending = list(taps)
    while pending:
        p = pending.pop()
        if p not in closure:
            closure.add(p)
            pending.extend(e.deps[p])
    expected = {e.we} if e.read_inhibited else set()
    for port in range(e.reads):
        expected.update(_addresses(e, port))
    require(closure.intersection(e.inputs) == expected, "unbound decoder terminals")
    # Each port is independent of every other address under the LVS support
    # check. A simultaneous exhaustive walk therefore covers every local input.
    commands = list(_commands(e.depth, bool(e.read_inhibited)))
    period = 2 * max(e.arr[q] for q in taps) + 12
    drives = []
    edges = 0
    before = (0, False)
    for i, (addr, we) in enumerate(commands):
        at = 1 + i * period
        if e.read_inhibited and before[1] != we:
            drives.append((at, e.we, int(we) * 15))
        for port in range(e.reads):
            if before[0] != addr:
                drives.extend(
                    (at, p, (addr >> bit & 1) * 15)
                    for bit, p in enumerate(_addresses(e, port))
                    if (before[0] ^ addr) >> bit & 1
                )
            previous = None if before[1] and port in e.read_inhibited else before[0]
            after = None if we and port in e.read_inhibited else addr
            if previous != after:
                edges += e.lanes * ((previous is not None) + (after is not None))
        before = addr, we
    monitor = _Monitor(e, commands, taps, period)
    # Keep the physical insertion order, including fanout, for coincident GTs.
    start = {}
    for q in e.order:
        if q not in closure:
            continue
        kind, parents, _, _ = e.eq[q]
        require(
            kind in {"max", "torch", "repeater", "lever"} and not e.upstream[q],
            "read select is driven by storage or ROM contents",
        )
        high = any(start[p] for p in parents)
        start[q] = 15 * int((not high) if kind == "torch" else high)
    dev = {
        q: Device(
            {"lever": "source", "max": "wire"}.get(kind, kind), parents, (), max(1, delay), start[q]
        )
        for q, (kind, parents, _, delay) in e.eq.items()
        if q in closure
    }
    priority = {pin: i for i, pin in enumerate(e.inputs)}
    drives.sort(key=lambda event: (event[0], priority[event[1]]))
    result = Network(dev, monitor=monitor, event_limit=10_000_000).run(
        drives, period * len(commands)
    )
    require(
        not result["pending"] and not result["warning_counts"] and len(monitor.seen) == edges,
        "unsettled, missing or extra read gate transition",
    )
    return dict(
        transitions_per_port=(2 if e.read_inhibited else 1) * e.depth**2,
        release_addresses=e.depth if e.read_inhibited else 0,
        measured_phases=len(commands),
        terminal_count=len(taps),
        edges=edges,
        spurious_edges=0,
        missing_edges=0,
        trace_sha256=monitor.digest.hexdigest(),
    )


def audit(board):
    """Exhaust the stable-address release contract on the extracted integer GT model."""
    e = _extract(board)
    timing = _timing(e)
    return dict(
        format="minechip/hybrid4-read-balance-1",
        status="PASS",
        contacts_sha256=e.digest,
        assumptions=["simultaneous address command"]
        + (["fixed address on WE release"] if e.read_inhibited else []),
        ports=timing,
        integer=_verify_edges(e),
    )


def equalize_banks(board):
    """Compensate an off-centre merge at the input of each physical ADC.

    Prefer the last common repeater before the vertical fanout. Where a long
    offset exceeds its spare delay, add the same residual delay to both input
    branches of the bank selector. Never touch a write rail or a mask diode.
    """
    e = _extract(board)
    plan = {}
    for timing in _timing(e):
        port = timing["port"]
        pins = _addresses(e, port)
        sources = [*pins, *([e.we] if port in e.read_inhibited else [])]
        taps = _taps(e, port)
        fixed = set(taps.values())
        arrivals = {(x["row"], x["lane"]): x["adc_arrival_rt"] for x in timing["rows"]}
        target = {j: max(arrivals[r, j] for r in range(e.depth)) for j in range(e.lanes)}
        need = {(k, p): target[k[1]] - v for k, v in arrivals.items() for p in sources}
        consumers = defaultdict(set)
        for key, gate in taps.items():
            for pin in sources:
                for q in _path(e, pin, gate):
                    if (
                        q not in fixed
                        and e.eq[q][0] == "repeater"
                        and e.support[q].intersection(pins)
                    ):
                        consumers[q].add((key, pin))
        ordered = sorted(
            consumers, key=lambda q: (-len(e.support[q]), -len(consumers[q]), -e.arr[q], q)
        )
        for q in ordered:
            delay = e.eq[q][3]
            inc = min(4 - delay, min(need[k] for k in consumers[q]))
            if inc:
                require(q not in plan, "overlapping bank paths")
                plan[q] = delay + inc
                for k in consumers[q]:
                    need[k] -= inc
        require(not any(need.values()), "insufficient delay capacity on sense return")
    edits = {}
    for p, delay in plan.items():
        original = f"delay={e.eq[p][3]}"
        raw = board.blocks[p]
        require(raw.startswith("repeater[") and raw.count(original) == 1, "unknown bank repeater")
        edits[p] = raw.replace(original, f"delay={delay}")
    board.blocks.update(edits)
    return board
