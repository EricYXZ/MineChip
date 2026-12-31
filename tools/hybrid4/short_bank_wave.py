"""Replay the physical read-address cone before screening a staggered array.

Inputs are bounded, explicit state changes at actual slave electrodes. The
unmodified emitters, returns, muxes and observers remain inside the measured
circuit. A second quiescent evaluation checks every projected address. This
screen uses an archived trace or independent cut stimuli. It does not infer a
zero-glitch promise for the CPU or use this replay as a game measurement.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from graphlib import TopologicalSorter
from hashlib import sha256
import json
from pathlib import Path
from random import Random

from rededa.pnr import near_bank, near_bank_lvs
from rededa.pnr.sram import port
from rededa.verify import hybrid_timing, levels, lvs, preview, ticks

from . import short_bank, short_bank_proof, short_bank_study
from .bank_guard_study import _file, _json
from .short_bank_proof import check


def project(folder):
    """Slice the complete actual address cone of the largest physical 1R1W bank."""
    path = Path(folder)
    image, osc = (path / "layout.json").read_bytes(), (path / "osc.json").read_bytes()
    layout = json.loads(image)
    digest = sha256(image).hexdigest()
    del image
    e = lvs.Extractor(layout)
    del layout["blocks"]
    e.trace_devices()
    near_bank_lvs._cut(e)
    deps, cost, _, _ = hybrid_timing._contacts(e)
    windows, _, _, launch = hybrid_timing._capture(
        e, TopologicalSorter(deps).static_order(), deps, cost, reported=False
    )
    banks = [v for v in layout["near_banks"].values()
             if v.get("groups") == 1 and v.get("rows") and v["width"] >= 8]
    check(bool(banks), "no compatible standalone one-write bank")
    mp = max(banks, key=lambda b: len(b["rows"]) * b["width"])
    bits = max(mp["rows"]).bit_length()
    terminals = [tuple(mp["inputs"][port("raddr", i, bits)]) for i in range(bits)]
    check(all(len(e.driven[p]) == 1 for p in terminals), "nonunique address electrodes")
    pins = [e.driven[p][0] for p in terminals]
    states = {r["slave"]: n for n, r in e.reg.items() if "slave" in r}
    values = levels.settled(e, {}, layout.get("idle_state", {}))
    levels.passive_levels(e, values)
    original = preview.devices_for(e, values)
    visited, sources = {}, []

    def walk(q):
        if q in visited:
            return
        d = original[q]
        if q in states:
            r = e.reg[states[q]]
            first, last = windows[r["q"]]
            check(first == launch and last-first in (0, 4) and d.kind == "repeater"
                  and len(d.side) == 1, "missing physical slave or bounded release window")
            visited[q] = ticks.Device("source", initial=d.initial)
            sources.append((q, states[q], d.delay_rt, first-launch, last-launch))
            return
        check(not d.side and d.rear and d.kind in (
            "observer", "wall", "trapdoor", "torch", "repeater", "compare", "bulb"
        ), "address cone contains another physical input or uncut storage")
        visited[q] = d
        for item in d.rear:
            walk(item)

    for q in pins:
        walk(q)
    spec = json.loads(osc)
    names = [r["name"] for r in spec["registers"]]
    check(len(set(names)) == len(names) == len(e.reg) and set(names) == set(e.reg),
          "the archived oscillator register table differs from the die")
    ports = [names.index(name) for _, name, *_ in sources]
    return dict(
        format="minechip/address-projection-1", layout_sha256=digest,
        osc_sha256=sha256(osc).hexdigest(), groups=mp["groups"], width=mp["width"],
        rows=mp["rows"], launch_rt=launch, period_gt=spec["period_gt"], pins=pins,
        terminals=terminals, sources=sources, selected_indices=ports,
        devices=[[q, asdict(d)] for q, d in sorted(visited.items())],
        observations=["".join(row["q"][k] for k in ports) for row in spec["expected"]],
    )


def _restore(data):
    check(data["format"] == "minechip/address-projection-1", "unknown projection")
    devices = {}
    for q, row in data["devices"]:
        p = tuple(q)
        check(p not in devices, "overlapping projected electrodes")
        devices[p] = ticks.Device(
            **dict(row, rear=tuple(map(tuple, row["rear"])), side=tuple(map(tuple, row["side"])))
        )
    pins = tuple(map(tuple, data["pins"]))
    sources = tuple(tuple(q) for q, *_ in data["sources"])
    check(len(set(pins)) == len(pins) == max(data["rows"]).bit_length()
          and all(p in devices for p in pins), "aliased or missing read outputs")
    check(len(sources) == len(set(sources))
          and set(sources) == {q for q, d in devices.items() if d.kind == "source"},
          "duplicate or unbound physical source")
    return devices, pins, sources


def _steady(devices, order, pins, state):
    """Check endpoint parity without the event queue, including all observed returns."""
    values = state.copy()
    for q in order:
        d = devices[q]
        if d.kind == "source":
            continue
        if d.kind == "observer":
            # Its logical token is the parity of changes at the watched
            # electrode since the idle image. No arithmetic pulse durations
            # are assumed. Busy observers are separate simulator failures.
            pred, = d.rear
            values[q] = values[pred] ^ bool(devices[pred].initial)
        elif d.kind == "bulb":
            sensor, = d.rear
            check(devices[sensor].kind == "observer", "unexpected unclocked feedback")
            values[q] = bool(d.initial) ^ values[sensor]
        else:
            check(not d.side and d.kind in ("torch", "repeater", "compare", "wall", "trapdoor"),
                  "non-binary device in projected address")
            values[q] = any(values[p] for p in d.rear) ^ (d.kind == "torch")
    return sum(int(values[p]) << bit for bit, p in enumerate(pins))


def wave(data, states, *, release="first", reverse=False):
    """Replay one physical cut, preserving all intra-cycle address transitions."""
    check(release in ("first", "last") and bool(states), "unknown or missing launch pattern")
    devices, pins, sources = _restore(data)
    order = tuple(TopologicalSorter({q: d.rear for q, d in devices.items()}).static_order())
    index = {q: i for i, q in enumerate(pins)}
    current = {q: bool(devices[q].initial) for q in sources}
    phase = data["period_gt"]
    drives, frames = [], []
    initial = _steady(devices, order, pins, current)
    check(initial == sum(bool(devices[p].initial) << i for i, p in enumerate(pins)),
          "physical idle did not agree with the scalar cone")
    for ordinal, code in enumerate(states):
        check(len(code) == len(sources) and set(code) <= {"0", "1"}, "invalid state width")
        for i, (q, bit) in enumerate(zip(sources, code, strict=True)):
            level = int(bit)
            if level != current[q]:
                _, _, delay, early, late = data["sources"][i]
                offset = delay + (early if release == "first" else late)
                check(0 <= offset * 2 < phase, "source cut crosses the sample epoch")
                drives.append((ordinal * phase + 2 * offset, q, 15 * level))
                current[q] = level
        frames.append(dict(final=_steady(devices, order, pins, current), events=[]))

    class Observe:
        def changed_at(self, net, point, value):
            if point in index:
                slot, gt = divmod(net.now, phase)
                frames[slot]["events"].append((gt, index[point], value))

    if reverse:
        drives.reverse()
        devices = dict(reversed(tuple(devices.items())))
    meter = ticks.Network(devices, monitor=Observe(), trace_limit=2)
    result = meter.run(drives, len(states) * phase - 1)
    check(not result["pending"] and not result["warning_counts"],
          "busy or incomplete address projection: " + str(result["warning_counts"]))
    word, total = initial, 0
    extras = []
    for frame in frames:
        old = word
        for _, bit, value in frame["events"]:
            check(bool(word >> bit & 1) != bool(value), "counted a stationary address")
            word ^= 1 << bit
        check(word == frame["final"], "address waveform did not settle on the independent cut")
        total += len(frame["events"])
        extras.append(len(frame["events"]) - (word ^ old).bit_count())
    return dict(
        initial=initial, frames=frames, controls=len(sources), devices=len(devices),
        profile=release, reverse=reverse, modeled_gt=phase * len(states),
        controls_sha256=sha256(_json(states)).hexdigest(), transitions=total,
        extra=sum(extras), extra_frames=sum(count > 0 for count in extras),
        cone_changes=result["predicted_changes"], kinds=dict(Counter(d.kind for d in devices.values())),
    )


def compare(data, folder, *, count=64, seed=0x53424B, replay=False, shared=False,
            share_data=False):
    """Compare both masters on identical measured read events and write data."""
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    check(0 < count <= 256, "invalid independent sample count")
    rows, width = tuple(data["rows"]), data["width"]
    source = near_bank.make(rows, width, south_read=True)
    original = near_bank_lvs._probe(source)
    contract = short_bank_proof.boundary(source, original)
    candidate = short_bank.make(rows, width, shared=shared, share_data=share_data)
    trial = near_bank_lvs._probe(candidate)
    rng = Random(seed)
    scenarios = {
        "archived": data["observations"],
        "independent": ["".join(str(rng.getrandbits(1)) for _ in data["sources"])
                        for _ in range(count)],
    }
    summary = dict(
        format="minechip/physical-address-screen-1",
        scope="Two isolated memory masters driven by a frozen address cone and common synthetic writes",
        claim="No installed CPU or JVM result", projection_sha256=_file(
            folder / "projection.json", data, replay
        ), rows=rows, width=width, seed=seed, trials={},
    )
    settle = max(short_bank_proof.metrics(m, pair)["max_settle_gt"]
                 for m, pair in ((source, original), (candidate, trial)))
    if shared:
        summary["shared"] = True
    if share_data:
        summary["share_data"] = True
    for name, codes in scenarios.items():
        row = summary["trials"][name] = {}
        for release in ("first", "last"):
            points = wave(data, codes, release=release)
            other = wave(data, codes, release=release, reverse=True)
            check(all(a["final"] == b["final"] for a, b in zip(
                points["frames"], other["frames"], strict=True
            )), "reversed update order changed the address function")
            same = all(sorted(a["events"]) == sorted(b["events"]) for a, b in zip(
                points["frames"], other["frames"], strict=True
            ))
            tag = f"{name}-{release}"
            last = max((gt for f in points["frames"] for gt, _, _ in f["events"]), default=0)
            step = settle + last + 16
            tests = [(d, wa, fr["final"], enable)
                     for (d, wa, _, enable), fr in zip(short_bank_study._stimuli(contract, len(codes), seed), points["frames"], strict=True)]
            record = row[release] = dict(
                cycles=len(codes), transitions=points["transitions"], extra=points["extra"],
                affected_cycles=points["extra_frames"], cone_changes=points["cone_changes"],
                same_reversed_events=same, phase_gt=step, writes_sha256=sha256(_json(tests)).hexdigest(),
                wave_sha256=_file(folder / (tag + ".json"), [points, other], replay),
            )
            for family, pair in (("baseline", original), ("south", trial)):
                record[family] = short_bank_study.activity(
                    contract, pair, tests, step, read_wave=points,
                )
            left, right = record["baseline"], record["south"]
            check(left["final_memory_sha256"] == right["final_memory_sha256"]
                  and left["actual_openings"] == right["actual_openings"],
                  "memory transitions or physical writes differ")
            record["additional_edges"] = sum(right["extra_edges"].values())
            record["calls_delta_pct"] = (right["modeled_calls_per_edge"]
                                         / left["modeled_calls_per_edge"] - 1) * 100
    _file(folder / "summary.json", summary, replay)
    return summary


def main(argv=None):
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("project", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--count", type=int, default=64)
    p.add_argument("--replay", action="store_true")
    p.add_argument("--shared", action="store_true")
    p.add_argument("--share-data", action="store_true")
    args = p.parse_args(argv)
    data = project(args.project)
    summary = compare(data, args.folder, count=args.count, replay=args.replay, shared=args.shared,
                      share_data=args.share_data)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
