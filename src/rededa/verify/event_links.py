"""Verify both ends of every launch and its complete pulse train."""

from __future__ import annotations

from .. import lvs
from ..frontend.events import require
from . import fastline


def source(net, p):
    from .events import _one

    return _one(net.deps[p], p)


def match(net, field, p):
    found = [link for link in net.e.rail_links.values() if link[field] == p]
    require(len(found) == 1, f"missing or shared rail {field} at {p}")
    return found[0]


def reset(net, name, front):
    if not net.layout.get("event_links", {}).get("reset_span"):
        return net.inputs[name], 0
    e = net.e
    p = front
    visited = set()
    while e.kind(p) == "repeater" and p not in visited:
        visited.add(p)
        p = source(net, p)
    link = match(net, "reader", p)
    q = link["source"]
    delay = link["delay_rt"]
    for kinds, d in (
        ({"repeater"}, 1),
        (lvs.TORCH, 1),
        ({"repeater"}, 4),
        (lvs.TORCH, 1),
        ({"repeater"}, 2),
    ):
        require(
            e.kind(q) in kinds and q not in e.locks and e.delay[q] == d,
            f"{name}: broken reset glitch filter at {q}",
        )
        delay += d
        q = source(net, q)
    require(q == net.inputs[name], f"{name}: reset filter driven by another pin")
    net.links["reset." + name] = link
    return p, delay


def isolation(net, name, iso):
    if iso not in net.e.rec:
        return iso, 0
    link = match(net, "reader", iso)
    net.links["launch." + name] = link
    return source(net, link["source"]), link["delay_rt"] + 1


def bind(net):
    e = net.e
    spec = net.layout.get("event_links", {})
    if not spec:
        require(not e.rail_links, "unplanned feedback links")
        return
    spans = {}
    for name, r in net.returns.items():
        if not net.routes[name]["clock"] or not spec["internal_span"]:
            require("launch." + name not in net.links, "unregistered logic cannot launch a rail")
            continue
        require(not net.idle[name], "registered rails require a clear launch level at power-on")
        require("launch." + name in net.links, f"{name}: missing launch link")
        reads = [k for k, v in e.bulb_reads.items() if v == r["q"]]
        require(len(reads) == 1, f"{name}: ambiguous registered return")
        candidates = [v for v in e.rail_links.values() if net.deps[v["source"]] == (reads[0],)]
        require(len(candidates) == 1, f"{name}: launch does not follow registered feedback")
        net.links["feedback." + name] = candidates[0]
    for name in net.links:
        spans[name] = spec["reset_span" if name.startswith("reset.") else "internal_span"]
    require(
        len(e.rail_links) == len(net.links)
        and {v["source"] for v in net.links.values()}
        == {v["source"] for v in e.rail_links.values()},
        "orphan, shared or unregistered rail launch",
    )
    e.rail_links = net.links
    net.rail_check = fastline.guard(e, net.period, spans)


def watches(net):
    result = {}
    for name, r in net.links.items():
        result["tx." + name] = r["source"]
        for i, segment in enumerate(r["segments"]):
            result[f"sensor.{name}.{i}"] = segment["observer"]
        result["rx." + name] = r["reader"]
    return result


def glitches(net, cases, forecast):
    """Inject both polarities at the actual lever, including real lab pulse rows."""
    from collections import Counter
    from .preview import devices_for
    from .ticks import Network

    if not net.layout.get("event_links", {}).get("reset_span"):
        return
    inserted = []
    for name in net.resets:
        pin = list(net.inputs).index(name)
        for value in (0, 1):
            index = next(i for i, row in enumerate(cases) if int(row["drive"][pin]) == value)
            row = cases[index]
            levels = dict(zip(net.inputs, map(int, row["drive"]), strict=True))
            state = dict(zip(net.states, map(int, row["state"]), strict=True))
            circuit = devices_for(net.e, net.steady(levels, state))
            watched = {**net.rail_watches, **net.outputs}
            watched.update({"q." + k: p for k, p in net.states.items()})
            watched.update({"lock." + k: r["lock"] for k, r in net.returns.items()})
            pulses = [[pin, 6 + 32 * i, 7 + 33 * i] for i in range(3)]
            changes = [
                (t, net.inputs[name], 15 * bit)
                for _, start, stop in pulses
                for t, bit in ((start, 1 - value), (stop, value))
            ]
            result = Network(circuit, probes=watched).run(changes, net.period)
            require(
                not result["warning_counts"]
                and not result["pending"]
                and result["samples"][0]["signals"] == result["samples"][-1]["signals"]
                and len(result["samples"]) <= 2,
                f"{name}: short glitch escaped reset guard",
            )
            forecast["predicted_changes"] += result["predicted_changes"]
            forecast["peak_changes_per_gt"] = max(
                forecast["peak_changes_per_gt"], result["peak_changes_per_gt"]
            )
            forecast["changes_by_kind"] = dict(
                Counter(forecast["changes_by_kind"]) + Counter(result["changes_by_kind"])
            )
            inserted.append(
                (
                    index + 1,
                    dict(
                        row,
                        pulses=pulses,
                        watches=[[] for _ in row["watches"]],
                        changes=[[] for _ in row["changes"]],
                    ),
                )
            )
    for index, row in sorted(inserted, key=lambda x: -x[0]):
        cases.insert(index, row)
    forecast["reset_glitches"] = dict(
        polarities=[0, 1], widths_gt=[1, 2, 3], injected=3 * len(inserted), escaped=0
    )


def check(net, changes):
    for name, r in net.links.items():
        tx = changes["tx." + name]
        require(
            all(b[0] - a[0] >= 6 for a, b in zip(tx, tx[1:])), f"{name}: overlapping launch edges"
        )
        for i, _ in enumerate(r["segments"]):
            expected = [
                [t + 2 * (i + 1) + offset, v] for t, _ in tx for offset, v in ((0, 1), (2, 0))
            ]
            require(
                changes[f"sensor.{name}.{i}"] == expected, f"{name}: lost, short or repeated pulse"
            )
        expected = [[t + 2 * r["delay_rt"], v] for t, v in tx]
        require(changes["rx." + name] == expected, f"{name}: receiver not restored")
