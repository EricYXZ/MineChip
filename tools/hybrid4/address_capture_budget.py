"""Measure the cost downstream of every physical read socket on a frozen die.

Only the flat electrical suffix comes from that die. A different memory
body still needs complete placement, route, LVS and end-to-end signoff.
This transfer check cannot turn a local timing result into admission.
"""

from __future__ import annotations

from graphlib import TopologicalSorter
from hashlib import sha256
import json
from pathlib import Path

from rededa.pnr import near_bank_lvs
from rededa.pnr.sram import port
from rededa.verify import hybrid_timing, lvs

from .bank_guard_study import _file
from .short_bank_proof import check


def _suffix(e, order, deps, delay, feedback, external, pins):
    """Trace every register input and readout deadline to the true old outlet."""
    table = {}
    for tag, points in (("feedback", feedback), ("readout", external)):
        dist = {}
        next_node = {}
        for contact, tail in points:
            dist[contact] = max(dist.get(contact, -1), tail)
        for q in reversed(order):
            if q not in dist:
                continue
            for parent in deps[q]:
                new = dist[q] + delay[q]
                if new > dist.get(parent, -1):
                    dist[parent] = new
                    next_node[parent] = q
        latencies = [dist.get(q) for q in pins]
        traces = []
        for start in pins:
            path = []
            q = start
            while q in next_node:
                q = next_node[q]
                path.append([*q, e.kind(q), delay[q]])
            if start in dist:
                check(sum(s[-1] for s in path) + dist[q] == dist[start],
                      "the measured suffix does not match its physical trace")
            traces.append(path)
        table[tag] = dict(delay_rt=latencies, paths=traces)
    return table


def transfers(layout_file, folder, *, out=None, replay=False):
    """Charge the measured per-bit suffix against each proposed terminal time."""
    folder = Path(folder)
    raw = Path(layout_file).read_bytes()
    data = json.loads((folder / "projection.json").read_bytes())
    run = json.loads((folder / "summary.json").read_bytes())
    digest = sha256(raw).hexdigest()
    check(digest == data["layout_sha256"] and run["projection_sha256"]
          == sha256((folder / "projection.json").read_bytes()).hexdigest(),
          "the projection is not anchored to this die")
    layout = json.loads(raw)
    del raw
    e = lvs.Extractor(layout)
    del layout["blocks"]
    e.trace_devices()
    near_bank_lvs._cut(e)
    deps, costs, _, actual_half = hybrid_timing._contacts(e)
    order = tuple(TopologicalSorter(deps).static_order())
    _, _, start, launch = hybrid_timing._capture(e, order, deps, costs, reported=False)
    check(launch == data["launch_rt"] and actual_half * 4 == data["period_gt"],
          "the common clock epoch no longer agrees")
    sources = []
    for item in layout["near_banks"].values():
        if (item.get("rows") != data["rows"] or item.get("width") != data["width"]
                or item.get("groups") != data["groups"]):
            continue
        wires = [item["inputs"][port("raddr", i, len(data["pins"]))]
                 for i in range(len(data["pins"]))]
        if wires == data["terminals"]:
            sources.append(item)
    check(len(sources) == 1, "unbound or ambiguous projected memory")
    source, = sources
    width = source["width"]
    sockets = [tuple(source["outputs"][port("dout", i, width)]) for i in range(width)]
    check(all(len(e.driven[q]) == 1 for q in sockets), "a read electrode has multiple drivers")
    pins = [e.driven[q][0] for q in sockets]
    check(len(set(pins)) == width, "aliased physical read outputs")
    targets = []
    for record in e.reg.values():
        if "master" in record:
            targets.append((record["d"], 2))
        elif "gate" in record:
            targets.append((record["gate"], 0))
        else:
            targets.extend(((record["d"], 1), (record["lock"], 0)))
    public = list(e.outputs.values()) + [x["relay"] for x in e.toggle_copies.values()]
    suffix = _suffix(e, order, deps, costs, targets, [(q, launch - start) for q in public], pins)
    cases = {}
    for name in ("timing", "shorter_timing"):
        if name not in run:
            continue
        timing = run[name]
        delay = timing["output_rt"]
        check(len(delay) == width, "missing or excess proposed read terminal")
        half = timing["half_rt"]
        peaks = {}
        for mode, record in suffix.items():
            pairs = [(d + t, i) for i, (d, t) in enumerate(zip(
                delay, record["delay_rt"], strict=True
            )) if t is not None]
            if pairs:
                latest, bit = max(pairs)
                peaks[mode] = dict(bit=bit, total_rt=latest, available_rt=2*half - 12 - latest,
                                   source_rt=delay[bit], physical_suffix_rt=record["delay_rt"][bit])
        cases[name] = peaks
    result = dict(
        format="minechip/address-hold-suffix-1", status="MEASURED", verdict="DEFER",
        scope="Original downstream routes only. A changed landing and rerouting remain unproved.",
        layout_sha256=digest, local_sha256=sha256((folder / "summary.json").read_bytes()).hexdigest(),
        half_rt=actual_half, insertion_rt=launch-start, sockets=sockets, drivers=pins, suffix=suffix,
        tested=cases,
    )
    if out is not None:
        _file(Path(out), result, replay)
    return result
