"""Trial-place event banks and measure each independent time base in isolation."""

from __future__ import annotations

from dataclasses import replace
from math import prod
from types import SimpleNamespace

from ..frontend.events import require
from ..synth import constraints, wallclock
from . import cycle_activity, event_clock
from .preview import devices_for
from .ticks import Network


def _profile(design, net, clock, calibration):
    # Hold unsupported asynchronous inputs stable throughout the measurement.
    # Opposite mailbox grants activate the selected bank with all other
    # oscillators stopped, so there is no synthetic aggregate clock period.
    enables = {b["enable"][0]: 1 - b["enable"][1] for b in design.banks.values() if b["enable"]}
    for bank in design.banks.values():
        if bank["clock"] == clock and bank["enable"]:
            name, high = bank["enable"]
            enables[name] = high
    data = [k for k in net.inputs if k not in {*net.clocks, *net.resets, *enables}]
    pins = {
        **dict.fromkeys(net.inputs, 0),
        **enables,
        **dict.fromkeys(data, 1),
        **{k: 1 - high for k, high in design.resets.items()},
    }
    devices = devices_for(net.e, net.steady(pins, net.idle))
    n = 8
    drives = []
    if net.feeds:
        feed = net.feeds[clock]
        step = feed["period_gt"]
        drives.append((0, feed["run"], 15))
        root = feed["root"]
        start = 2 * step
    else:
        root = net.inputs[clock]
        start = 0
        step = 3 * net.period
        for i in range(n):
            for k, value in cycle_activity._stimulus(data, i):
                drives.append((i * step, net.inputs[k], 15 * value))
            drives.extend([(i * step + net.period, root, 15), (i * step + 2 * net.period, root, 0)])
    stop = start + n * step
    meter = cycle_activity._Meter(net.e, devices, start, stop)
    meter.clock = root
    trace = Network(devices, monitor=meter, trace_limit=2, event_limit=10_000_000).run(
        drives, stop - 1
    )
    require(
        meter.edges == n and not (trace["warning_counts"].keys() - {"GLITCH", "PENDING"}),
        f"{clock}: incomplete domain activity",
    )
    require(net.feeds or not trace["pending"], f"{clock}: pending manual writes")
    counts = meter.report(n)
    counts.update(
        chunks=len({(x // 16, z // 16) for x, _, z in net.e.b}),
        block_entities=sum(v == "comparator" for v in net.e.kinds.values()),
    )
    row = wallclock.forecast(counts, net.period, calibration)
    row.update(
        domain=clock, scope="other clocks stopped", clock_source="ring" if net.feeds else "external"
    )
    return row


def select(design, process, spec, assemble):
    request = spec["optimization"]
    peak = request["max_peak_per_gt"]
    require(design.clocks, "wall clock needs at least one edge-triggered domain")
    require(peak is None or type(peak) is int and peak >= 0, "invalid maximum GT peak")
    require(
        request["mapper"] in ("auto", "factor", "bulb")
        and request["clock_source"] in ("external", "ring", "auto")
        and request["objective"] in ("balanced", "wallclock"),
        "invalid event search options",
    )
    auto = (
        request["mapper"] == "auto"
        and request["objective"] == "wallclock"
        and len(design.clocks) == 1
    )
    trials = [False, True] if auto else [request["mapper"] == "bulb"]
    candidates = []
    eligible = []
    for copper in trials:
        row = dict(storage="bulb" if copper else "side_lock")
        candidates.append(row)
        trial = replace(design, copper=copper, rings=None, initial=dict(design.initial))
        try:
            require(not copper or any(map(trial.bulb, trial.banks)), "no eligible copper bank")
            if request["clock_source"] == "ring":
                event_clock.choose(trial, process, request["periods"])
            components = assemble(trial, process)
            layout, net, board, _, forecast = components
            size = layout["size"]
            row.update(
                blocks=len(board.blocks),
                volume=prod(size),
                area=size[0] * size[2],
                delay_rt=net.delay,
                period_gt=max(trial.rings.values()) if trial.rings else None,
            )
            constraints.check_candidate(row, SimpleNamespace(**spec.get("limits", {})))
            domains = {
                name: _profile(trial, net, name, request["calibration"]) for name in trial.clocks
            }
            high = max(
                forecast["peak_changes_per_gt"], sum(d["peak_per_gt"] for d in domains.values())
            )
            row.update(domains=domains, peak_per_gt=high)
            require(peak is None or high <= peak, f"peak_per_gt budget exceeded: {high} > {peak}")
            if len(domains) == 1:
                row["cycle_ms"] = next(iter(domains.values()))["cycle_ms"]
            row["status"] = "PASS"
            eligible.append((row, trial, components))
        except ValueError as exc:
            row.update(status="REJECTED", reason=str(exc))
    require(
        eligible,
        "no legal wall-clock candidate: " + " | ".join(v.get("reason", "") for v in candidates),
    )
    chosen, trial, components = min(
        eligible, key=lambda p: (p[0].get("cycle_ms", 0), p[0]["blocks"])
    )
    details = dict(
        policy="minimum_cycle_ms" if auto else "fixed_report",
        winner=chosen["storage"],
        candidates=candidates,
    )
    result = dict(
        wallclock_domains=chosen["domains"],
        peak_per_gt=chosen["peak_per_gt"],
        wallclock_search=details,
    )
    if len(trial.clocks) == 1:
        result["wallclock"] = next(iter(chosen["domains"].values()))
    return trial, components, result
