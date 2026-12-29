"""Extract independent stopped rings and certify restart/stop behaviour."""

from __future__ import annotations

from .. import lvs
from ..frontend.events import require


def _startup(e, root, run):
    """Sum actual delays between RUN and the shared root without following feedback."""
    stack, seen = [(root, 0)], set()
    while stack:
        point, delay = stack.pop()
        if point == run:
            return 2 * delay
        if point in seen or e.kind(point) == "lever":
            continue
        seen.add(point)
        stack.extend((src, delay + e.delay[point]) for src in e.pin(point))
    raise ValueError("events: disconnected RUN control")


def bind(net):
    from .events import _diodes, _one

    e = net.e
    e.idle_ring = {}
    if not net.layout.get("rings"):
        return {}
    require(set(net.layout["rings"]) == set(net.clocks), "ring/clock count mismatch")
    feeds, idle = {}, {}
    for name, cmp in net.clocks.items():
        e.oscillator = spec = net.layout["rings"][name]
        e.clock, e.ctl = name, tuple(spec["run"])
        require(e.inputs.pop(e.ctl, None) == "RUN." + name, f"{name}: wrong RUN lever")
        require(tuple(spec["clock"]) == net.inputs[name], f"{name}: wrong STEP lever")
        e.clock_source()
        require(idle.keys().isdisjoint(e.idle_ring), "shared oscillator devices")
        idle.update(e.idle_ring)
        root = tuple(spec["root"])
        manual, _ = _diodes(e, root, net.inputs[name])
        # Trace both arms back to their common feeder, including a
        # non-inverting two-torch lift from the independently cut root.
        fast = e.inputs_by_device[cmp][0]
        for _ in range(2):
            require(e.kind(fast) == "repeater" and e.delay[fast] == 1, "invalid detector path")
            fast = _one(e.inputs_by_device[fast], fast)
        p = fast
        for kind in ({"repeater"}, lvs.TORCH, lvs.TORCH):
            require(
                e.kind(p) in kind and p not in e.locks and e.delay[p] == 1,
                f"{name}: invalid oscillator lift",
            )
            p = _one(e.inputs_by_device[p], p)
        require(p == root, f"{name}: oscillator disconnected from detector")
        feeds[name] = dict(
            root=root,
            run=e.ctl,
            feed=fast,
            manual_rt=manual + 3,
            startup_gt=_startup(e, root, e.ctl),
            period_gt=e.osc_stats["period_gt"],
        )
    e.clock = e.oscillator = e.ctl = None
    e.idle_ring = idle
    return feeds


def choose(design, process, periods):
    """Size the physical oscillators against the extracted, routed register fabric."""
    from ..pnr.events import build
    from .events import Extracted

    require(design.clocks and set(periods) <= set(design.clocks), "expected physical clock ports")
    require(
        all(type(t) is int and 96 <= t <= 65536 and t % 4 == 0 for t in periods.values()),
        "clock periods must be multiples of 4 GT in 96..65536",
    )
    # The placement of the extra clock rows changes the longest return.
    # Size once from a stopped prototype rather than extrapolating wire lengths.
    design.rings = dict.fromkeys(design.clocks, 128)
    minimum = Extracted(build(design, process), sizing=True).period
    design.rings = {
        name: periods.get(name, 4 * ((minimum + 35) // 4) + 12 * i)
        for i, name in enumerate(design.clocks)
    }
    require(max(design.rings.values()) <= 65536, "clock period exceeds generator reach")
    for name, period in design.rings.items():
        require(period >= minimum, f"{name}: oscillator period below settling budget {minimum} GT")
    return design.rings


def _held(net, pin, level, cell):
    """Prove a lock stays high in the presence of arbitrary edge/path skew.

    Only a settled external interlock is fixed. Every other pin, state bit and
    edge detector can independently take either value on each fanout branch.
    A singleton result therefore survives glitches in the unknown cones.
    """
    e = net.e
    known = {net.inputs[pin]: level}
    target = net.returns[cell]["lock"]
    for node in net.order:
        if node in known:
            continue
        if e.kind(node) == lvs.TIE:
            known[node] = 0
        elif node in e.inputs or node in e.qpins or node in net.clocks.values():
            continue
        elif node in e.subtract:
            a, b = net.deps[node]
            if known.get(a) == 0 or known.get(b) == 1:
                known[node] = 0
            elif known.get(a) == 1 and known.get(b) == 0:
                known[node] = 1
        else:
            bits = [known.get(p) for p in net.deps[node]]
            if 1 in bits or (bits and None not in bits):
                known[node] = int(1 in bits) ^ int(e.kind(node) in lvs.TORCH)
        if node == target:
            break
    return known.get(target) == 1


def _interlock(net, source, destination):
    """Opposite grants isolate the whole source bank during a destination write."""
    a, b = (net.paths[net.returns[name]["lock"]] for name in (source, destination))
    for name, p in net.inputs.items():
        if p not in a or p not in b or name in net.clocks or name in net.resets:
            continue
        for active in (0, 1):
            if _held(net, name, 1 - active, source) and _held(net, name, active, destination):
                return dict(
                    grant=name,
                    source_level=active,
                    destination_level=1 - active,
                    protocol="switch-only-while-stopped",
                )
    raise ValueError(f"events: unprotected asynchronous CDC from {source} to {destination}")


def qualify(net):
    if not net.feeds:
        return
    for name, feed in net.feeds.items():
        require(
            feed["period_gt"] >= net.period,
            f"{name}: oscillator period below settling budget {net.period} GT",
        )
    for path in net.crossings:
        if path["cross_domain"]:
            path["interlock"] = _interlock(net, path["source"], path["destination"])


def prepare(design, net, plan):
    """Settle all data and enables while every oscillator is fully stopped."""
    controls = {
        bank["enable"][0]: bank["enable"][1] for bank in design.banks.values() if bank["enable"]
    }
    for path in net.crossings:
        if guard := path.get("interlock"):
            controls[guard["grant"]] = guard["source_level"]
    reset = {k: 1 - v for k, v in design.resets.items()}
    plan.extend({k: v} for k, v in reset.items())
    plan.append({k: 1 for k in design.graph.inputs if k not in {*controls, *reset, *design.clocks}})
    plan.extend({k: v} for k, v in controls.items())


def _merge_activity(forecast, evidence):
    from collections import Counter

    forecast["predicted_changes"] += evidence["predicted_changes"]
    forecast["peak_changes_per_gt"] = max(
        forecast["peak_changes_per_gt"], evidence["peak_changes_per_gt"]
    )
    forecast["changes_by_kind"] = dict(
        Counter(forecast["changes_by_kind"]) + Counter(evidence["changes_by_kind"])
    )


def _handover(design, net, pins, state, points, watches, cases, forecast, probes):
    from .event_program import _eval, _packed
    from .preview import devices_for
    from .ticks import Network

    grants = {path["interlock"]["grant"] for path in net.crossings if "interlock" in path}
    if not grants:
        return
    circuit = devices_for(net.e, net.steady(pins, state))
    for pin in grants:
        pins[pin] ^= 1
    changes = [(1, net.inputs[k], 15 * pins[k]) for k in sorted(grants)]
    result = Network(circuit, probes=points).run(changes, net.period)
    require(
        not (result["warning_counts"].keys() - {"GLITCH"}) and not result["pending"],
        "unsettled CDC handover",
    )
    expected, outputs = _eval(design.graph, pins, state)
    require(expected == state, "grant change writes state without an edge")
    values = net.steady(pins, state)
    for key, p in points.items():
        require(
            result["samples"][-1]["signals"][key] == 15 * values.get(p, 0),
            f"{key}: unstable grant handover",
        )
        if key not in net.outputs:
            require(
                all(row["signals"][key] == 15 * values.get(p, 0) for row in result["samples"]),
                f"{key}: spurious CDC write",
            )
        else:
            require(values[p] == outputs[key], f"{key}: wrong CDC handover value")
    cases.append(
        dict(
            drive=_packed(pins) + "0" * len(net.feeds),
            observed=_packed(outputs),
            state=_packed(state),
            probes="".join("f" if values[p] else "0" for p in probes),
            watches=[[] for _ in watches],
            changes=[[] for _ in net.states],
        )
    )
    _merge_activity(forecast, result)


def exercise(design, net, cases, forecast, probes):
    """Predict two real overlapping RUN bursts. Re-evaluate RTL on every rising root."""
    from collections import defaultdict
    from .event_program import _eval, _packed
    from .preview import devices_for
    from .ticks import Network

    controls = {"RUN." + k: r["run"] for k, r in net.feeds.items()}
    pins = dict(zip(net.inputs, map(int, cases[-1]["drive"]), strict=True))
    state = dict(zip(net.states, map(int, cases[-1]["state"]), strict=True))
    for row in cases:
        row["drive"] += "0" * len(controls)
    watches = {"edge." + k: p for k, p in net.clocks.items()}
    watches.update({"lock." + k: r["lock"] for k, r in net.returns.items()})
    watches.update({"toggle." + k: net.returns[k]["gate"] for k in net.bulbs})
    watches.update({"root." + k: r["root"] for k, r in net.feeds.items()})
    from . import event_links

    watches.update(net.rail_watches)
    points = {**watches, **net.outputs}
    points.update({"bulb." + k: p for k, p in net.bulbs.items()})
    points.update({"q." + k: p for k, p in net.states.items()})
    horizon = (
        3 * max(v["period_gt"] for v in net.feeds.values()) + net.period + 64 + 3 * len(controls)
    )
    bursts = []
    for run, count in enumerate((3, 2)):
        if run:
            _handover(design, net, pins, state, points, watches, cases, forecast, probes)
        pulses, changes, schedule = [], [], defaultdict(set)
        expected = defaultdict(list)
        for i, (name, r) in enumerate(net.feeds.items()):
            t = r["period_gt"]
            start = 4 + 3 * (i if not run else len(controls) - 1 - i)
            stop = start + count * t - t // 4
            pulses.append([len(net.inputs) + i, start, stop])
            changes.extend([(start, r["run"], 15), (stop, r["run"], 0)])
            for j in range(count):
                rise = start + r["startup_gt"] + j * t
                schedule[rise].add(name)
                expected["root." + name].extend([[rise, 1], [rise + t // 2, 0]])
                detector = rise + 2 * (net.pulses[name]["fast_rt"] + 1 - (r["manual_rt"] - 3))
                expected["edge." + name].extend([[detector, 1], [detector + 8, 0]])
        circuit = devices_for(net.e, net.steady(pins, state))
        evidence = Network(circuit, probes=points, trace_limit=100000, event_limit=10000000).run(
            sorted(changes), horizon
        )
        require(
            not (evidence["warning_counts"].keys() - {"GLITCH"}) and not evidence["pending"],
            "oscillator startup, power-off or recovery failed",
        )
        actual = defaultdict(list)
        for a, b in zip(evidence["samples"], evidence["samples"][1:]):
            for name, v in b["signals"].items():
                if v != a["signals"][name]:
                    actual[name].append([b["gt"], int(bool(v))])
        event_links.check(net, actual)
        for rise, edges in sorted(schedule.items()):
            inputs = {**pins, **dict.fromkeys(edges, 1)}
            next_q, _ = _eval(design.graph, inputs, state)
            opened = net.steady(inputs, state, edge=True)
            for name, r in net.returns.items():
                clock = net.routes[name]["clock"]
                if clock not in edges:
                    require(next_q[name] == state[name], f"unrelated domain changed at {name}")
                    continue
                start = rise + 2 * (
                    net.routes[name]["open_rt"] - (net.feeds[clock]["manual_rt"] - 3)
                )
                active = not opened[r["lock"]]
                if active:
                    expected["lock." + name].extend([[start, 0], [start + 8, 1]])
                forecast["open_windows" if active else "inhibited_windows"] += 1
                if next_q[name] != state[name]:
                    require(active, f"{name}: data changed under inhibit")
                    forecast["state_transitions"] += 1
                    if name in net.bulbs:
                        expected["toggle." + name].extend([[start + 2, 1], [start + 10, 0]])
                        expected["bulb." + name].append([start + 2, next_q[name]])
                    expected["q." + name].append([start + 2 * (r["return_rt"] + 1), next_q[name]])
            forecast["edge_pulses"] += len(edges)
            state = next_q
        values = net.steady(pins, state)
        _, outputs = _eval(design.graph, pins, state)
        for key, p in points.items():
            require(
                evidence["samples"][-1]["signals"][key] == 15 * values.get(p, 0),
                f"{key}: failed to settle after RUN",
            )
            if key in net.outputs:
                require(outputs[key] == values[p], f"{key}: wrong result after RUN")
            elif key not in net.rail_watches:
                require(
                    actual[key] == expected[key],
                    f"{key}: unsafe RUN waveform {actual[key]}, expected {expected[key]}",
                )
        cases.append(
            dict(
                drive=cases[-1]["drive"],
                observed=_packed(outputs),
                state=_packed(state),
                pulses=pulses,
                probes="".join("f" if values[p] else "0" for p in probes),
                watches=[actual[k] for k in watches],
                changes=[actual["q." + k] for k in net.states],
            )
        )
        _merge_activity(forecast, evidence)
        bursts.append(
            dict(
                vector=len(cases) - 1,
                cycles=count,
                roots={name: actual["root." + name] for name in net.feeds},
            )
        )
    forecast["oscillator"] = dict(bursts=bursts, manual_wait_gt=net.period, recovery="PASS")
    return {**net.inputs, **controls}, horizon
