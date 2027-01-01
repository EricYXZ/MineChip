"""Causal bounds for the unchanged single-edge storage interface.

The shortest active path is a lower bound only after proving the physical
cut: on a fixed read address every other read subtractor has an invariant
side level of fifteen. Stable sources cannot create an earlier transition.
A scheduled change already in flight would invalidate the reasoning. The
protocol therefore requires quiescence and no pending ticks before DRIVE.
"""

from __future__ import annotations

from collections import defaultdict
from heapq import heappop, heappush

from tools.weave3_micro.meter import require
from . import byte_lab_interfaces as interface, byte_rf_observe_stream as native, lab_io as io


def _graph(devices):
    fan = defaultdict(list)
    for p, d in devices.items():
        require(
            d.kind in {"source", "wire", "torch", "compare", "subtract", "repeater"}
            and (not d.side or d.kind in {"compare", "subtract"})
            and (d.kind != "source" or not (d.rear or d.side)),
            "unmodeled receiver in physical path bound",
        )
        dt = 0 if d.kind == "wire" else d.delay_rt
        require(
            type(dt) is int and (dt == 0 if d.kind == "wire" else 1 <= dt <= 4), "unmodeled delay"
        )
        for q in (*d.rear, *d.side):
            require(q in devices, "unbound timing predecessor")
            fan[q].append((p, dt))
    return fan


def _shortest(fan, start, exclude=frozenset()):
    require(start not in exclude, "source not available")
    queue = [(0, start)]
    distances, prior = {start: 0}, {}
    while queue:
        d, p = heappop(queue)
        if d != distances[p]:
            continue
        for q, step in fan.get(p, ()):
            if q not in exclude and (q not in distances or d + step < distances[q]):
                distances[q] = d + step
                prior[q] = p
                heappush(queue, (d + step, q))
    return distances, prior


def _path(prior, root, point):
    result = [point]
    while point != root:
        point = prior[point]
        result.append(point)
    return list(reversed(result))


def _terminals(devices, start):
    visited = set()
    stack = [start]
    leaves = set()
    while stack:
        p = stack.pop()
        if p in visited:
            continue
        visited.add(p)
        d = devices[p]
        if d.kind == "source":
            leaves.add(p)
        else:
            stack.extend((*d.rear, *d.side))
    return leaves


def binary(view, timing):
    stats = timing["candidate"]["limits"]
    require(
        not view.timing.skew
        and view.timing.critical == stats["address_read_rt"]
        and len(view.e.locks) == len(view.q)
        and view.master.write_width_rt == 4
        and all(view.e.delay[p] == 1 for p in view.q)
        and stats["write_rt"] == view.phy.stats["cts"]["insertion_rt"],
        "missing equal-address timing, lock aperture or physical Q",
    )
    return dict(
        setup_upper_rt=stats["address_read_rt"],
        opening_rt=stats["write_rt"],
        width_rt=view.master.write_width_rt,
        longest_q_to_output_rt=stats["read_rt"],
        rise_upper_rt=stats["write_rt"] + view.master.write_width_rt + stats["read_rt"],
        stable_q_bits=len(view.q),
        assumption="all data and address inputs settled before each rising edge",
    )


def voltage(board, kind, phases):
    """Obtain a lower bound for each REQUIRED positive-edge output on the real workload."""
    require(board.side == "B", "wrong technology for retained-cell bound")
    devices = interface._source(board) if kind == "byte" else native._devices(board)
    clock = board.inputs[-1]
    fan = _graph(devices)
    require(devices[clock].kind == "source", "missing physical clock source")
    from_clock, prefix = _shortest(fan, clock)
    require(not any(p in from_clock for p in board.inputs[:-1]), "hidden clocked control")
    address_bits = (board.depth - 1).bit_length()
    address = set(board.inputs[board.width + address_bits : board.width + 2 * address_bits])
    needed = {}
    for i, phase in enumerate(phases):
        if not phase.rising:
            continue
        require(
            i > 0 and not phases[i - 1].rising and phase.drive[:-1] == phases[i - 1].drive[:-1],
            "rising edge changed an unregistered input",
        )
        low = phases[i - 1]
        for bit, (a, b) in enumerate(zip(low.lamps, phase.lamps, strict=True)):
            if a == b:
                continue
            row = phase.wa
            require(
                phase.enabled(row, bit // 4)
                and (phase.ra if kind == "byte" else phase.read_slot) == row,
                "an unselected read bit moved at a write aperture",
            )
            needed.setdefault((row, bit), i)
    require(needed, "no sensitized write-to-read path")
    bound = []
    by_row = {}
    isolated = {}
    cuts = {}
    suffix = {}
    for (r, bit), i in sorted(needed.items()):
        j = bit // 4
        gates = tuple(board.electrodes[j, "read", k] for k in range(board.depth))
        if j not in cuts:
            require(
                len(set(gates)) == board.depth
                and all(
                    devices[p].kind == "subtract"
                    and len(devices[p].side) == 1
                    and devices[p].side[0] not in from_clock
                    and _terminals(devices, devices[p].side[0]) == address
                    for p in gates
                ),
                "read isolation depends on the storage pulse or lacks a physical mask",
            )
            reach, _ = _shortest(fan, clock, frozenset(gates))
            require(
                not set(board.drivers[4 * j : 4 * j + 4]) & reach.keys(),
                "parallel clock path bypasses the isolated read plane",
            )
            cuts[j] = gates
        if r not in by_row:
            phase = phases[i - 1]
            stable = board.values(phase)
            by_row[r] = {
                lane: tuple(
                    stable[devices[board.electrodes[lane, "read", k]].side[0]]
                    for k in range(board.depth)
                )
                for lane in range(board.width // 4)
            }
        held = by_row[r][j]
        require(
            held == tuple(0 if k == r else 15 for k in range(board.depth)),
            "another physical word can drive the data bus",
        )
        selected = gates[r]
        isolated[r, j] = (selected, held)
        if selected not in suffix:
            suffix[selected] = _shortest(fan, selected)
        post, trail = suffix[selected]
        end = board.drivers[bit]
        require(selected in from_clock and end in post, "no propagation to the required bit")
        bound.append(
            dict(
                row=r,
                bit=bit,
                phase=i,
                read_gate=selected,
                driver=end,
                before=phases[i - 1].lamps[bit],
                after=phases[i].lamps[bit],
                clock_to_read_rt=from_clock[selected],
                read_to_outlet_rt=post[end],
                lower_rt=from_clock[selected] + post[end],
            )
        )
    worst = max(bound, key=lambda k: k["lower_rt"])
    first, last = worst["read_gate"], worst["driver"]
    way = _path(prefix, clock, first) + _path(suffix[first][1], first, last)[1:]
    details = [
        (p, devices[p].kind, 0 if devices[p].kind == "wire" else devices[p].delay_rt)
        for p in way[1:]
    ]
    require(sum(d for _, _, d in details) == worst["lower_rt"], "lost physical path delay")
    return dict(
        rise_lower_rt=worst["lower_rt"],
        witness=worst,
        source=clock,
        path=details,
        required_row_bits=len(needed),
        isolated_words=len(isolated),
        activation_sha256=io.sha(bound),
        stable_masks_sha256=io.sha(sorted(isolated.items())),
        condition="only clock changes, parked read masks and no pending ticks",
    )


def ruling(upper, lower, a, b, operations):
    """Only irreconcilable physical limits or identical shared observations can veto."""
    require(
        a["inputs_sha256"] == b["inputs_sha256"]
        and a["operations"] == b["operations"] <= operations,
        "incomparable observed operations",
    )
    reasons = []
    for field in ("setup", "rise"):
        if field in a["worst"]:
            require(
                a["worst"][field]["rt"] <= upper[field + "_upper_rt"],
                "observed binary delay contradicts the proposed bound",
            )
    if lower["rise_lower_rt"] > upper["rise_upper_rt"]:
        reasons.append("physical clock-to-read lower bound exceeds the binary aperture bound")
    for field in ("setup", "rise"):
        if field not in b["worst"]:
            continue
        limit = upper[field + "_upper_rt"]
        if b["worst"][field]["rt"] > limit:
            reasons.append(f"measured common {field} witness exceeds the binary upper bound")
        if a["operations"] == operations and field in a["worst"]:
            if b["worst"][field]["rt"] > a["worst"][field]["rt"]:
                reasons.append(f"identical Java payload has a slower {field} aperture")
    return dict(
        status="REDESIGN" if reasons else "DEFER",
        electrical_veto=bool(reasons),
        reasons=reasons,
        allow_later_qualification=not reasons,
        not_scored=True,
        common_operations=a["operations"],
        full_operations=operations,
    )
