"""Reconstruct setup, external readout and clock-tree limits from routed voxels.

The sorted longest paths describe the extracted circuit. Component-delay
caps below are independent optimistic sensitivity bounds. They do not add
routing, resolve collisions, certify a redesign, or predict Java throughput.
Tags only label the report and the explicitly marked category experiments.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from fractions import Fraction
from math import ceil
from pathlib import Path

from rededa.pnr import near_bank_lvs as near
from rededa.verify import lvs
from tools.weave3_micro.meter import digest, require

from . import lab_io as io


def limits(period_gt, guard):
    """Largest integer budgets allowed by a half-cycle ring and the real guard."""
    require(
        type(period_gt) is int
        and period_gt >= 72
        and not period_gt % 4
        and type(guard) is int
        and guard >= 0,
        "invalid capture period or guard",
    )
    return dict(
        period_gt=period_gt,
        feedback_rt=period_gt // 2 - guard,
        readout_rt=period_gt // 2 - guard,
        insertion_rt=period_gt // 4 - 6,
    )


def period(feedback, read_after_launch, insertion, guard):
    minimum = max(36, feedback + guard, read_after_launch + insertion + guard, 2 * (insertion + 6))
    return 4 * ceil(minimum / 2)


def _context(layout):
    e = lvs.Extractor(layout)
    e.trace_devices()
    near._cut(e)
    wave = near._Clock(e)
    require(len(set(wave.edges)) == 1 and e.oscillator, "expected one zero-skew physical ring")
    launch = wave.edges[0]
    states = {r["q"]: (name, r) for name, r in e.reg.items()}
    labels = {tuple(row[:3]): tuple(row[4:6]) for row in layout["blocks"]}
    require(len(labels) == len(layout["blocks"]), "overlapping device locations")
    order = tuple(p for p in e.order if p not in wave.raw and p not in wave.pulses)
    ends = []
    for name, r in e.reg.items():
        if "master" in r:
            ends.append((name, "master", r["d"], 2))
        elif "gate" in r:
            ends.append((name, "gate", r["gate"], 0))
        else:
            ends.extend([(name, "D", r["d"], 1), (name, "lock", r["lock"], 0)])
    reads = [(n, "out", p, 0) for n, p in e.outputs.items()]
    reads.extend((n, "state", r["q"], 0) for n, r in e.reg.items())
    reads.extend((n, "copy", r["relay"], 0) for n, r in e.toggle_copies.items())
    constants = {
        p for p in order if p in e.inputs or e.kind(p) in (lvs.TIE, "composter", "redstone_block")
    }
    starts = {p: r.get("close_rt", launch) - launch for p, (_, r) in states.items()}
    starts.update(dict.fromkeys(constants, -launch))
    return dict(
        e=e,
        w=wave,
        states=states,
        labels=labels,
        order=order,
        ends=ends,
        reads=reads,
        launch=launch,
        insertion=launch - wave.origin,
        rows=e.inputs_by_device,
        cost={p: e.delay.get(p, 0) for p in order},
        start=starts,
        role={p: labels[p][1] for p in order},
        kind={p: e.kind(p) for p in order},
    )


def _sta(ctx, cost, unit=1):
    """Propagate max and min arrivals at all data or gated-control endpoints."""
    late, early, prev = {}, {}, {}
    starts, fan = ctx["start"], ctx["rows"]
    for p in ctx["order"]:
        dt = cost[p]
        if p in starts:
            late[p] = starts[p]
            if p in ctx["states"]:
                early[p] = dt
                late[p] += dt
            continue
        parent = None
        best = first = None
        for q in fan[p]:
            if q in late and (best is None or late[q] > best or (late[q] == best and q < parent)):
                best, parent = late[q], q
            if q in early and (first is None or early[q] < first):
                first = early[q]
        if parent is not None:
            late[p] = best + dt
            prev[p] = parent
        if first is not None:
            early[p] = first + dt

    def endpoints(records):
        return sorted(
            (
                (late[p] + extra, name, purpose, p, extra)
                for name, purpose, p, extra in records
                if p in late
            ),
            key=lambda row: (row[0], row[3], row[2]),
            reverse=True,
        )

    holds = []
    ff_holds = []
    for name, kind, p, _ in ctx["ends"]:
        if p not in early:
            continue
        if kind == "master":
            ff_holds.append(early[p])
        else:
            close = ctx["e"].reg[name]["close_rt"] - ctx["launch"]
            holds.append(early[p] - close * unit)
    return dict(
        feedback=endpoints(ctx["ends"]),
        read=endpoints(ctx["reads"]),
        prev=prev,
        late=late,
        hold_rt=min(holds, default=None),
        hold_violations=sum(v < near._HOLD * unit for v in holds),
        master_violations=sum(v <= 0 for v in ff_holds),
    )


def _path(sta, row):
    p = row[3]
    path = []
    while p is not None:
        path.append(p)
        p = sta["prev"].get(p)
    return path[::-1]


def _legs(points, labels, cost):
    """Coalesce adjacent sites under one route annotation, retaining true coordinates."""
    parts = []
    for p in points:
        label, role = labels[p]
        if not parts or parts[-1]["tag"] != label or parts[-1]["role"] != role:
            parts.append(dict(tag=label, role=role, first=p, last=p, sites=0, rt=0))
        parts[-1]["last"] = p
        parts[-1]["sites"] += 1
        parts[-1]["rt"] += cost[p]
    return parts


def _geometry(points):
    moves = list(zip(points, points[1:]))
    distances = [sum(abs(a[d] - b[d]) for a, b in moves) for d in range(3)]
    direct = [abs(points[-1][d] - points[0][d]) for d in range(3)]
    return dict(
        travel_xyz=distances,
        net_xyz=direct,
        horizontal_turnback_blocks=distances[0] + distances[2] - direct[0] - direct[2],
        vertical_turnback_blocks=distances[1] - direct[1],
    )


def _describe(ctx, sta, row, cost):
    points = _path(sta, row)
    roles = Counter()
    for p in points:
        roles[ctx["role"][p]] += cost[p]
    source = ctx["states"].get(points[0], (None,))[0]
    return dict(
        source=source,
        sink=row[1],
        endpoint=row[2],
        contact=row[3],
        rt=row[0],
        initial_offset=ctx["start"][points[0]],
        capture_rt=row[4],
        devices=len(points),
        role_rt=dict(roles),
        geometry=_geometry(points),
        slow_links=[
            dict(at=p, rt=cost[p], kind=ctx["kind"][p], role=ctx["role"][p])
            for p in points
            if cost[p] > 4
        ],
        groups=_legs(points, ctx["labels"], cost),
        path_sha256=hashlib.sha256(json.dumps(points, separators=(",", ":")).encode()).hexdigest(),
    )


def _cone(ctx, sta, kind, limit):
    """Count per-endpoint witnesses, and expose shared physical segments."""
    endpoints = sta[kind]
    origins = Counter()
    shared = Counter()
    distinct = {}
    for row in endpoints:
        if row[0] <= limit:
            continue
        points = _path(sta, row)
        source = ctx["states"].get(points[0], (None,))[0]
        origins[source] += 1
        shared.update(points)
        if source not in distinct and len(distinct) < 10:
            distinct[source] = _describe(ctx, sta, row, ctx["cost"])
    return dict(
        endpoints=len(endpoints),
        latest_rt=endpoints[0][0],
        target_rt=limit,
        late=sum(origins.values()),
        tied_maxima=sum(r[0] == endpoints[0][0] for r in endpoints),
        origins=[dict(name=k, paths=n) for k, n in origins.most_common(24)],
        dominating_devices=[
            dict(
                point=p,
                paths=n,
                kind=ctx["kind"][p],
                tag=ctx["labels"][p][0],
                delay_rt=ctx["cost"][p],
            )
            for p, n in shared.most_common(24)
        ],
        critical=_describe(ctx, sta, endpoints[0], ctx["cost"]),
        independent_examples=list(distinct.values()),
    )


def _corridors(ctx, sta, budgets):
    """Back-propagate the worst excess for *all* paths through each site.

    Unlike a single predecessor witness this also covers tied branches.
    Compression estimates for overlapping paths must not be added together.
    """
    downstream = {}
    for kind, limit in budgets.items():
        for _, _, _, p, extra in sta[kind]:
            downstream[p] = max(downstream.get(p, float("-inf")), extra - limit)
    for p in reversed(ctx["order"]):
        if p in ctx["start"] or p not in downstream:
            continue
        suffix = downstream[p] + ctx["cost"][p]
        for q in ctx["rows"][p]:
            if q in sta["late"] and suffix > downstream.get(q, float("-inf")):
                downstream[q] = suffix
    groups = defaultdict(Counter)
    for p, tail in downstream.items():
        excess = sta["late"][p] + tail
        group = groups[ctx["role"][p]]
        group["sites"] += 1
        if excess > 0:
            group["over_budget_sites"] += 1
            group["worst_excess_rt"] = max(group["worst_excess_rt"], excess)
            if ctx["cost"][p] > 4:
                group["over_budget_long_links"] += 1
                if excess <= ctx["cost"][p] - 4:
                    group["individually_recoverable_long_links"] += 1
    return {k: dict(v) for k, v in sorted(groups.items())}


def _clock_chain(ctx, sink):
    e, w = ctx["e"], ctx["w"]
    root = tuple(e.oscillator["root"])
    p = sink
    chain = []
    seen = set()
    while p != root:
        require(p not in seen, "cycle in selected clock spine")
        seen.add(p)
        chain.append(p)
        choices = [
            q
            for q in e.inputs_by_device[p]
            if q in w.time and w.time[q] + e.delay.get(p, 0) == w.time[p]
        ]
        require(choices, "clock arm does not lead to timed root")
        p = min(choices)
    chain.reverse()
    require(
        sum(e.delay.get(p, 0) for p in chain) == ctx["insertion"],
        "clock spine does not reconstruct the insertion",
    )
    return chain


def _clock(ctx, limit):
    """Trace each timed arm and remove just programmable repeater slack."""
    e = ctx["e"]
    root = tuple(e.oscillator["root"])
    targets = []
    for name, r in e.reg.items():
        if "master" in r:
            targets.extend((name, h, e.locks[r[h]]) for h in ("master", "slave"))
        else:
            targets.append((name, "capture", r["gate"] if "gate" in r else r["lock"]))
    histogram = Counter()
    shared = Counter()
    worst = None
    for name, kind, d in targets:
        chain = _clock_chain(ctx, d)
        native = sum(
            min(1, e.delay.get(p, 0)) if e.kind(p) == "repeater" else e.delay.get(p, 0)
            for p in chain
        )
        histogram[native] += 1
        if native > limit:
            shared.update(chain)
        if not worst or (native, d) > (worst[0], worst[1]):
            worst = native, d, name, kind, chain
    native, d, name, kind, chain = worst
    return dict(
        root=root,
        insertion_rt=ctx["insertion"],
        target_rt=limit,
        arms=len(targets),
        shortest_after_retune_rt=min(histogram),
        longest_after_retune_rt=max(histogram),
        stems_over_target=sum(n for v, n in histogram.items() if v > limit),
        distribution=[[k, v] for k, v in sorted(histogram.items())],
        shared_over_target=[
            dict(point=p, arms=n, kind=e.kind(p)) for p, n in shared.most_common(16)
        ],
        limiting_arm=dict(
            sink=name,
            mode=kind,
            point=d,
            geometry=_geometry([root] + chain),
            elements=dict(Counter(e.kind(p) for p in chain)),
            steps=[[p, e.kind(p), e.delay.get(p, 0)] for p in chain],
        ),
    )


def _scenario(ctx, scenario, budget, guard):
    """Optimistic sensitivity for the existing netlist, rerouting still required."""

    def delay(p, v):
        role = ctx["role"][p]
        if scenario == "original":
            return v
        if scenario == "register_cap":
            return min(v, 4) if role == "register" else v
        if scenario == "return_cap":
            return min(v, 2) if role == "return" else v
        if scenario == "free_joins":
            return 0 if role == "join" else v
        if scenario == "long_cap":
            return min(v, 4)
        if scenario == "long_cap_free_joins":
            return 0 if role == "join" else min(v, 4)
        if scenario == "long_cap_half_joins":
            return min(v, 4) * (0.5 if role == "join" else 1)
        if scenario == "long_cap_half_routes":
            return min(v, 4) * (0.5 if role in ("x", "z", "join") else 1)
        raise ValueError(f"unknown delay scenario {scenario!r}")

    cost = {p: delay(p, v) for p, v in ctx["cost"].items()}
    ins = min(ctx["insertion"], budget["insertion_rt"])
    start = {
        p: t if p in ctx["states"] else t + ctx["insertion"] - ins for p, t in ctx["start"].items()
    }
    shifted = dict(ctx, start=start)
    sta = _sta(shifted, cost)
    feedback = sta["feedback"][0]
    read = sta["read"][0]
    result = dict(
        scenario=scenario,
        assumed_insertion_rt=ins,
        feedback_rt=feedback[0],
        readout_rt=read[0] + ins,
        period_gt=period(feedback[0], read[0], ins, guard),
        over_feedback=sum(r[0] > budget["feedback_rt"] for r in sta["feedback"]),
        over_readout=sum(r[0] + ins > budget["readout_rt"] for r in sta["read"]),
        hold_rt=sta["hold_rt"],
        hold_violations=sta["hold_violations"],
        master_violations=sta["master_violations"],
    )
    if scenario in ("long_cap", "long_cap_half_routes"):
        result["residual_feedback"] = _describe(shifted, sta, feedback, cost)
    return result


def _route_budget(ctx, budget):
    """Exact common slowdown factor left for the x, z and vertical joins.

    Each path is affine in the remaining fraction of route delay. Start at
    full delay, impose the active path's exact bound, and rerun the DAG.
    The bound strictly decreases at each step. An unadjustable path may
    rule out the target even with all of these wires made instantaneous.
    """
    movable = {"x", "z", "join"}
    ins = min(ctx["insertion"], budget["insertion_rt"])
    limits_by_kind = {"feedback": budget["feedback_rt"], "read": budget["readout_rt"] - ins}
    start = {
        p: t if p in ctx["states"] else t + ctx["insertion"] - ins for p, t in ctx["start"].items()
    }
    base = {p: min(dt, 4) for p, dt in ctx["cost"].items()}
    ratio = Fraction(1)
    constraints = []
    while True:
        num, den = ratio.numerator, ratio.denominator
        costs = {p: v * (num if ctx["role"][p] in movable else den) for p, v in base.items()}
        scaled = dict(ctx, start={p: t * den for p, t in start.items()})
        for group in ("ends", "reads"):
            scaled[group] = [(n, k, p, t * den) for n, k, p, t in ctx[group]]
        sta = _sta(scaled, costs, unit=den)
        excess, kind = max((sta[k][0][0] - v * den, k) for k, v in limits_by_kind.items())
        if excess <= 0:
            return dict(
                feasible=True,
                maximum_fraction=[num, den],
                minimum_reduction_percent=100 * float(1 - ratio),
                constraints=constraints,
            )
        row = sta[kind][0]
        points = _path(sta, row)
        variable = sum(base[p] for p in points if ctx["role"][p] in movable)
        fixed = start[points[0]] + row[-1] // den + sum(base[p] for p in points) - variable
        if points[0] not in ctx["states"]:
            fixed -= base[points[0]]
            if ctx["role"][points[0]] in movable:
                variable -= base[points[0]]
                fixed += base[points[0]]
        limit = limits_by_kind[kind]
        constraints.append(
            dict(
                source=ctx["states"].get(points[0], (None,))[0],
                sink=row[1],
                endpoint=row[2],
                limit_rt=limit,
                fixed_rt=fixed,
                rescalable_rt=variable,
            )
        )
        require(fixed * den + variable * num == row[0], "unaccounted term in path bound")
        if not variable or fixed > limit:
            return dict(
                feasible=False,
                maximum_fraction=None,
                minimum_reduction_percent=None,
                constraints=constraints,
            )
        reduced = Fraction(limit - fixed, variable)
        require(reduced < ratio, "nondecreasing geometric bound")
        ratio = reduced


def inspect(project, target_gt=700):
    """Read a near-bank ring project, including exploratory unsignable routes."""
    project = Path(project)
    layout = io.read(project / "layout.json")
    report = io.read(project / "report.json")
    ctx = _context(layout)
    guard = near._GUARD
    budget = limits(target_gt, guard)
    sta = _sta(ctx, ctx["cost"])
    ins = ctx["insertion"]
    feedback = sta["feedback"][0][0]
    read = sta["read"][0][0]
    computed = period(feedback, read, ins, guard)
    observed = dict(
        feedback_rt=feedback,
        readout_rt=read + ins,
        insertion_rt=ins,
        guard_rt=guard,
        min_half_rt=computed // 4,
        min_bank_hold_rt=sta["hold_rt"],
    )
    require(
        all(report["cts"].get(k) == v for k, v in observed.items()),
        "report timing differs from physical paths",
    )
    require(
        not sta["hold_violations"] and not sta["master_violations"],
        "routed data fails hold before hypothetical optimization",
    )
    sources = {
        name: digest(project / name)
        for name in ("layout.json", "report.json", "signoff.json")
        if (project / name).is_file()
    }
    link_counts = Counter((ctx["role"][p], ctx["kind"][p]) for p, c in ctx["cost"].items() if c > 4)
    targets = {
        "feedback": budget["feedback_rt"],
        "read": budget["readout_rt"] - min(ins, budget["insertion_rt"]),
    }
    return dict(
        format="minechip/clock-path-study-1",
        mode="diagnostic-only",
        sha256=sources,
        blocks=len(layout["blocks"]),
        devices=len(ctx["e"].order),
        budget=budget,
        guard_rt=guard,
        actual=dict(
            feedback_rt=feedback,
            readout_rt=read + ins,
            read_after_launch_rt=read,
            insertion_rt=ins,
            fitted_period_gt=4 * ctx["e"].osc_stats["half_rt"],
            minimum_period_gt=computed,
            hold_rt=sta["hold_rt"],
            hold_violations=sta["hold_violations"],
            master_violations=sta["master_violations"],
        ),
        routed_cts=report["cts"],
        clock=_clock(ctx, budget["insertion_rt"]),
        long_links=[dict(role=r, kind=k, count=n) for (r, k), n in sorted(link_counts.items())],
        feedback=_cone(ctx, sta, "feedback", targets["feedback"]),
        read_after_launch=_cone(ctx, sta, "read", targets["read"]),
        corridors=_corridors(ctx, sta, targets),
        route_budget_after_long_cap=_route_budget(ctx, budget),
        sensitivities=[
            _scenario(ctx, s, budget, guard)
            for s in (
                "original",
                "register_cap",
                "return_cap",
                "free_joins",
                "long_cap",
                "long_cap_free_joins",
                "long_cap_half_joins",
                "long_cap_half_routes",
            )
        ],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("record", type=Path)
    parser.add_argument("--target-gt", type=int, default=700)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    report = inspect(args.project, args.target_gt)
    io.freeze(args.record, report, args.replay)
    print(report["actual"])


if __name__ == "__main__":
    main()
