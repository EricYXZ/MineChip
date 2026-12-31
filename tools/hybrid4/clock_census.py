"""Cost the real W3 control cone from every recorded Java write aperture.

Clock edges are counted from physical topology, origin and polarity. For
masked internal branches the measured openings of all downstream locks
supply a lower bound. A branch is exact only if a downstream lock sees it
without another mask, or if a clock-only path proves it unsuppressed.
Unknown branches keep an all-open upper bound. Timing formulae are cost
projections only. The observed wallclock and aggregate counters are never
replaced by projections.
"""

from __future__ import annotations

from collections import Counter
import csv
from hashlib import sha256
from pathlib import Path
from statistics import median

from rededa.verify import lvs
from rededa.verify.cycle_activity import _CALLS
from .clock_leaf import require


def digest(path):
    h = sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _rows(path):
    with path.open(newline="", encoding="utf-8-sig") as stream:
        yield from csv.DictReader(stream, strict=True)


def measured(folder, period_gt):
    """Reconcile every tick and segment with Java's unmodified meter."""
    files = {}
    for key in ("activity", "wallclock", "gated-windows", "run-trace"):
        p = folder / f"{key}.csv"
        if not p.exists():
            p = folder / f"osc-{key}.csv"
        files[key] = p
    activity = list(_rows(files["activity"]))
    segments = {}
    idle = []
    for row in _rows(files["wallclock"]):
        gt, part = int(row["gt"]), int(row["segment"])
        start = int(row["start_ns"])
        if part not in segments:
            segments[part] = dict(first=start, last=start, ticks=-1, gt=gt-1,
                                  changes=0, calls=0, peak=0)
        seg = segments[part]
        require(gt == seg["gt"] + 1 and start >= seg["last"], gt, "missing or inverted game tick")
        seg.update(gt=gt, last=start, ticks=seg["ticks"]+1)
        updates = int(row["changes"])
        seg["changes"] += updates
        seg["calls"] += int(row["neighbor_calls"])
        seg["peak"] = max(seg["peak"], updates)
        if not updates:
            idle.append(int(row["tick_ns"]))
    require(len(activity) == len(segments) and activity, None, "clock segment count differs")
    fields = Counter()
    for row, seg in zip(activity, segments.values(), strict=True):
        require(
            int(row["changes"]) == seg["changes"]
            and int(row["neighbor_calls"]) == seg["calls"]
            and int(row["max_changes_per_gt"]) == seg["peak"],
            None, "per-tick and segment counters differ",
        )
        fields.update({k: int(v) for k, v in row.items() if k.endswith("_changes")})
    samples = list(_rows(files["run-trace"]))
    edges = len(samples)
    for row in samples:
        require(
            row["status"] == "PASS" and row["observed_q"] == row["expected_q"]
            and row["observed"] == row["expected"],
            None, "failed measured edge",
        )
    elapsed = sum(s["last"] - s["first"] for s in segments.values())
    ticks = sum(s["ticks"] for s in segments.values())
    require(
        edges > len(segments) and ticks >= (edges - len(segments)) * period_gt
        and elapsed > 0, None, "truncated clock run",
    )
    values = dict(
        edges=edges, period_gt=period_gt, ticks=ticks, segments=len(segments),
        elapsed_ns=elapsed, gt_per_s=1e9*ticks/elapsed,
        hz=1e9*ticks/elapsed/period_gt,
        idle_median_ns=median(idle) if idle else None,
        calls=sum(s["calls"] for s in segments.values())/edges,
        changes=sum(s["changes"] for s in segments.values())/edges,
        device_changes={k: v/edges for k, v in sorted(fields.items())},
        files={p.name: digest(p) for p in files.values()},
    )
    return values, samples, files["gated-windows"]


def _windows(e, wave, samples, gate_path):
    """Match each observed edge to its real lock and expected launch time."""
    gates = {n: r for n, r in e.reg.items() if "master" not in r}
    observed = Counter()
    opened = Counter()
    changed = Counter()
    edges = len(samples)
    for row in _rows(gate_path):
        name, edge = row["name"], int(row["edge"])
        require(
            name in gates and row["status"] == "PASS" and 0 <= edge < edges
            and int(row["root_gt"]) == int(samples[edge]["rise_gt"]),
            None, "unbound or failed read/write aperture",
        )
        mask = 1 << edge
        reg = gates[name]
        key = reg.get("lock", reg.get("gate"))
        require(not observed[key] & mask, key, "duplicate measured opening")
        observed[key] |= mask
        if row["open_gt"]:
            require(
                int(row["open_gt"]) - int(row["root_gt"]) == 2 * (wave.time[key] - wave.origin)
                and int(row["close_gt"]) - int(row["open_gt"]) == 8,
                key, "actual write aperture is misaligned",
            )
            opened[key] |= mask
        if row["before"] != row["after"]:
            require(opened[key] & mask, key, "observed write through a locked register")
            changed[key] |= mask
    require(len(gates) == len(observed)
            and all(m == (1 << edges) - 1 for m in observed.values()),
            None, "incomplete physical aperture table")
    return {p: opened[p] for p in observed}, changed


def _raw_tree(e, wave):
    """Mark autonomous control phases by actual consumers after the ring cut."""
    root = tuple(e.oscillator["root"])
    labels = Counter()
    live = {root}
    for q in e.order:
        parents = e.inputs_by_device[q]
        if q in wave.raw and any(p in live for p in parents):
            live.add(q)
        if q in wave.pulses:
            for p in parents:
                labels[p] |= 2
    for r in e.reg.values():
        if "master" in r:
            for part in ("master", "slave"):
                labels[e.locks[r[part]]] |= 1
    for q in reversed(e.order):
        if q not in live:
            continue
        for p in e.inputs_by_device[q]:
            if p in live:
                labels[p] |= labels[q]
    require(all(labels[p] for p in live), root, "orphan clock level")
    return {p: {1: "paired_clock", 2: "pulse_clock", 3: "common_clock"}[labels[p]] for p in live}


def _ring(e):
    """Separate moving loop cells from the held RUN inhibitor and parked STEP."""
    root = tuple(e.oscillator["root"])
    source = set(e.pin(root))
    def back(q):
        walk = []
        while True:
            require(q not in walk, q, "ring fork was not reached")
            walk.append(q)
            if e.kind(q) == "lever":
                return walk, ()
            if q in e.external_links:
                parents = (e.external_links[q]["launch"],)
            else:
                parents = e.pin(q)
            if len(parents) != 1:
                return walk, parents
            q, = parents
    paths = [back(q) for q in source]
    output, arms = next((line, fan) for line, fan in paths if len(fan) == 2)
    feedback = next(line for line, fan in map(back, arms) if set(fan) == source)
    loop = output + feedback
    require(
        sum(e.delay[p] for p in loop) == e.oscillator["half_rt"]
        and len(set(loop)) == len(loop), root, "different oscillator period or shared delay",
    )
    return loop


def _pulse_tree(e, wave, openings, all_bits):
    """Propagate lower bounds through masks and exact levels through pure fanout."""
    exact = dict(openings)
    lower = Counter(openings)
    for q in e.order:
        if q in wave.pulses:
            exact[q] = all_bits
        elif q in wave.source and len(e.inputs_by_device[q]) == 1:
            p, = e.inputs_by_device[q]
            if p in exact:
                require(q not in exact or exact[q] == exact[p], q,
                        "real lock skipped an unmasked pulse")
                exact[q] = exact[p]
    for q in reversed(e.order):
        if q not in wave.source or q in wave.pulses:
            continue
        fan = e.inputs_by_device[q]
        p, = (p for p in fan if p in wave.source)
        lower[p] |= exact.get(q, lower[q])
        if len(fan) == 1 and q in exact:
            require(p not in exact or exact[p] == exact[q], q, "split pulse is not identical")
            exact[p] = exact[q]
    result = {}
    for q in wave.source:
        if q in exact:
            require(not (lower[q] & ~exact[q]), q, "observed aperture without a parent pulse")
            result[q] = (exact[q].bit_count(),) * 2
        else:
            result[q] = lower[q].bit_count(), all_bits.bit_count()
    return result


def _cost(e, p):
    k = e.kind(p)
    if k in lvs.TORCH:
        return "torch", _CALLS["torch"]
    if k == "comparator":
        return "comparator", _CALLS["subtract"]
    require(k == "repeater", p, "unclassified active clock device")
    return k, _CALLS[k]


def account(e, wave, windows, cycles):
    """Convert physical transition demands into the calibrated callback model."""
    groups = {}
    all_bits = (1 << cycles) - 1
    locks = Counter(e.locks.values())

    def add(group, kind, n, lo, hi, cost):
        rec = groups.setdefault(group, Counter())
        rec["devices"] += n
        rec[kind] += n
        rec["min_calls"] += cost * lo
        rec["max_calls"] += cost * hi
        rec["min_writes"] += lo
        rec["max_writes"] += hi

    def endpoint(p, group, lo, hi):
        kind, cost = _cost(e, p)
        add(group, kind, 1, 2*lo, 2*hi, cost)
        if p in locks:
            n = locks[p]
            add(group + "_lock_bit", "repeater", n, 2*n*lo, 2*n*hi, _CALLS["repeater"])
        if p in e.rec:
            bulb, sensor = e.rec[p]
            count = 0
            while e.kind(sensor) == "observer":
                count += 1
                sensor = lvs.shift(sensor, lvs.UP)
            require(count > 0 and e.kind(bulb) == lvs.BULB, p, "unverified clock descent")
            add(group + "_observer", "observer", count, 4*count*lo, 4*count*hi, _CALLS["observer"])
            add(group + "_receiver", "bulb", 1, 4*lo, 4*hi, _CALLS["bulb"])

    for p in _ring(e):
        endpoint(p, "oscillator", cycles, cycles)
    for p, group in _raw_tree(e, wave).items():
        endpoint(p, group, cycles, cycles)
    for p, (lo, hi) in _pulse_tree(e, wave, windows, all_bits).items():
        if p in wave.pulses:
            group = "one_shot"
        elif lo != hi:
            group = "partly_observable"
        elif lo == cycles:
            group = "all_edges"
        else:
            group = "qualified"
        endpoint(p, group, lo, hi)
    output = {}
    for group, rec in sorted(groups.items()):
        output[group] = {k: (v / cycles if k.startswith(("min_", "max_")) else v)
                         for k, v in sorted(rec.items())}
    return output


def cases(e, wave, telemetry, spec):
    from .clock_data import data

    period = e.oscillator["period_gt"]
    baseline, samples, path = measured(telemetry, period)
    require(spec["period_gt"] == period and spec["root"] == list(e.oscillator["root"]),
            None, "wrong oscillator telemetry")
    windows, changes = _windows(e, wave, samples, path)
    categories = account(e, wave, windows, len(samples))
    return dict(
        measured=baseline,
        openings=sum(v.bit_count() for v in windows.values()),
        changed=sum(v.bit_count() for v in changes.values()),
        control=categories,
        min_control_calls=sum(x["min_calls"] for x in categories.values()),
        max_control_calls=sum(x["max_calls"] for x in categories.values()),
        min_control_writes=sum(x["min_writes"] for x in categories.values()),
        max_control_writes=sum(x["max_writes"] for x in categories.values()),
        returns=returns(e, samples, spec),
        data=data(e, wave, samples, spec),
    )



def returns(e, samples, spec):
    """Count real Q movements and the independently recovered descent lengths.

    The first sample in each RUN segment has no measured predecessor in
    that segment, so it never contributes an assumed all-zero transition.
    This subtotal excludes combinational traffic, pulse circuits and lights.
    """
    regs = [row["name"] for row in spec["registers"]]
    require(
        len(regs) == len(set(regs)) and set(regs) == set(e.reg),
        None, "sampled register set and physical storage differ",
    )
    toggles = [0] * len(regs)
    pairs = 0
    for a, b in zip(samples, samples[1:]):
        if int(b["rise_gt"]) - int(a["rise_gt"]) != spec["period_gt"]:
            continue
        pairs += 1
        for i, (u, v) in enumerate(zip(a["observed_q"], b["observed_q"], strict=True)):
            toggles[i] += u != v
    require(pairs > 0 and all(len(row["observed_q"]) == len(regs) for row in samples),
            None, "no complete measured edges")
    counts = dict(zip(regs, toggles, strict=True))
    profile = {}
    sites = set()

    def add(label, sensor, edges):
        require(sensor not in sites, sensor, "a feedback observer is counted twice")
        sites.add(sensor)
        n = walls = 0
        while e.kind(sensor) == "observer":
            require(e.facing(sensor) == lvs.UP, sensor, "unexpected bent feedback array")
            n += 1
            sensor = lvs.shift(sensor, lvs.UP)
        while e.kind(sensor) == lvs.WALL:
            walls += 1
            sensor = lvs.shift(sensor, lvs.UP)
        require(n and (not walls or n == 1), sensor, "invalid column geometry")
        kind = label + ("_wall" if walls else "_stack")
        row = profile.setdefault(kind, Counter())
        row["columns"] += 1
        row["observers"] += n
        row["walls"] += walls
        row["toggles"] += edges
        row["observer_writes"] += 2 * n * edges
        row["observer_calls"] += 2 * n * edges * _CALLS["observer"]
        row["receiver_calls"] += edges * (2 * _CALLS["bulb"] + _CALLS["compare"])
        row["ideal_one_observer_saving"] += 2 * (n - 1) * edges * _CALLS["observer"]

    activity = Counter()
    groups = Counter()
    for name, reg in e.reg.items():
        if "master" in reg:
            label = "paired"
        elif "gate" in reg:
            label = "copper"
        elif "receiver" in reg:
            label = "gated_return"
        else:
            label = "array"
        groups[label] += 1
        activity[label] += counts[name]
        if "observer" in reg:
            add(label, reg["observer"], counts[name])
    for name, link in e.toggle_copies.items():
        require(name in counts, link["receiver"], "no measured state controls this Q copy")
        add("copy", lvs.shift(link["receiver"], lvs.UP), counts[name])
    result = {}
    for k, rec in sorted(profile.items()):
        result[k] = {f: (v if f in ("columns", "observers", "walls") else v / pairs)
                     for f, v in sorted(rec.items())}
    movement = {s: activity[s] / pairs for s in sorted(groups)}
    return dict(
        complete_pairs=pairs,
        bits=dict(sorted(groups.items())),
        q_changes_per_pair=movement,
        groups=result,
        observer_calls=sum(v["observer_calls"] for v in result.values()),
        observer_writes=sum(v["observer_writes"] for v in result.values()),
        ideal_one_observer_saving=sum(v["ideal_one_observer_saving"] for v in result.values()),
        actual_observers=sum(1 for k in e.kinds.values() if k == "observer"),
    )


def scenario(measured, saved):
    """Illustrate linear callback costs at two unmeasured background assumptions."""
    actual = measured["elapsed_ns"] / measured["ticks"]
    ratio = saved / measured["calls"]
    require(0 <= ratio < 1, None, "unrealistic callback projection")
    results = {}
    for tag, background in (("zero_background", 0), ("idle_floor", measured["idle_median_ns"])):
        if background is None or not 0 <= background < actual:
            continue
        ns = background + (actual - background) * (1 - ratio)
        results[tag] = dict(gt_per_s=1e9 / ns, hz=1e9 / ns / measured["period_gt"])
    return dict(
        source="linear sensitivity only, excludes any added block entity or lighting costs",
        projected_calls_per_cycle=measured["calls"] - saved,
        projected_fraction_saved=ratio,
        models=results,
    )
