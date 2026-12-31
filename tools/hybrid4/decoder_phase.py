"""Inspect switching at the real instruction-mask contacts under address skew.

This is an unscored GT model. It cannot substitute for a fresh Java trial.
All arrival times and threshold devices come from the signed placement.
"""

from __future__ import annotations

from collections import Counter
import csv
from pathlib import Path

from rededa.verify import lvs, levels, preview
from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import require
from . import lab_io as io


def screen(project, reads, *, align=False, reverse=False):
    layout = io.read(Path(project) / "layout.json")
    info = layout["program_rom"]
    e = lvs.Extractor(layout)
    e.extract()
    values = levels.settled(e, {}, layout.get("idle_state", {}))
    levels.passive_levels(e, values)
    live = preview.devices_for(e, values)
    source = tuple(map(tuple, info["address_probes"]))
    address = sum(int(live[p].initial > 0) << i for i, p in enumerate(source))
    dest = tuple(map(tuple, info["data_probes"]))
    cut, pending = {}, list(dest)
    while pending:
        p = pending.pop()
        if p in cut:
            continue
        d = live[p]
        if p in source:
            cut[p] = Device("source", initial=d.initial)
        else:
            require(d.kind in {"torch", "source", "repeater", "compare", "subtract"},
                    "unexpected state or external load in mask")
            cut[p] = d
            pending.extend((*d.rear, *d.side))
    require(set(source) <= cut.keys(), "missing actual address pin")
    words = [int(w, 16) for w in (Path(project) / "firmware/program.hex").read_text().splitlines()]
    rows = list(csv.DictReader(Path(reads).read_text(encoding="utf-8-sig").splitlines()))
    endpoint = {p: i for i, p in enumerate(dest)}
    groups = {p: "output" for p in dest}
    if e.hybrid_rom:
        for channel in e.hybrid_rom.channels:
            for cell in channel.rows:
                groups[cell.select] = "select"
                groups[cell.mask] = "mask"
            for p in e.hybrid_rom.adc_sites[channel.bus]:
                groups.setdefault(p, "adc")
    inputs = [e.arr[p] for p in source]
    diff = [(p[2] - source[0][2]) // 2 for p in source]
    horizon = max(a - b for a, b in zip(inputs, diff, strict=True))
    delayed = [horizon + delta if align else a for delta, a in zip(diff, inputs, strict=True)]
    span = max(delayed) - min(inputs)
    stride = 2 * (max(e.arr[p] for p in dest) + span + 4)
    events, expected, want = [], Counter(), {}
    for k, row in enumerate(rows):
        next_address = int(row["address"])
        require(int(row["word"], 16) == words[next_address] and int(row["edge"]) == k,
                "unbound read trace")
        ordered = [(1 + stride * k + 2 * (a - min(inputs)), p, 15 * (next_address >> i & 1))
                   for i, (p, a) in enumerate(zip(source, delayed, strict=True))
                   if (address ^ next_address) >> i & 1]
        events.extend(reversed(ordered) if reverse else ordered)
        for i, p in enumerate(dest):
            if (words[address] ^ words[next_address]) >> i & 1:
                expected["output"] += 1
                want[k, p] = 15 * (words[next_address] >> i & 1)
        if e.hybrid_rom and address != next_address:
            for c in e.hybrid_rom.channels:
                expected["select"] += 2
                expected["mask"] += sum(int((words[a] >> c.bits[0] & 15) != 0)
                                        for a in (address, next_address))
        address = next_address
    actual, observed, times = Counter(), {}, {}
    class Monitor:
        pulse_nodes = frozenset()
        def changed_at(self, net, p, value):
            if p in source:
                return
            k, t = divmod(net.now - 1, stride)
            actual[groups.get(p, "other")] += 1
            if p in endpoint:
                observed[k, p] = value
                times[k] = max(t, times.get(k, 0))
    net = Network(cut, trace_limit=2048, monitor=Monitor(), event_limit=10_000_000)
    net.run(events, len(rows) * stride)
    for key in set(observed) | set(want):
        k, p = key
        require(key in observed and observed[key] == 15 * (words[int(rows[k]["address"])] >> endpoint[p] & 1),
                "output did not reach the required value")
    return dict(arrival=inputs, selected=delayed, edges=len(rows), expected=dict(expected),
                actual=dict(actual), excess={key: actual[key] - v for key, v in expected.items()},
                max_gt=max(times.values(), default=0), changes=sum(actual.values()))
