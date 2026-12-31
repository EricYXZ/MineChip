"""Reconcile the original ABBA/BAAB phase ledger with two-phase operations."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

from rededa.export import anvil
from tools.weave3_micro.meter import _csv, require

from . import byte_lab_vectors as v, lab, meter


def transaction(path, run, phases):
    first, stop = v.PREFIX, len(phases) - 1
    require(
        (stop - first) % 2 == 0 and run["cycles"] == stop - first and run["warmup"] == first,
        "unpaired measured phases",
    )
    calls = [0, 0]
    ticks = [0, 0]
    spans = []
    starts = []
    for i, (p, t, a) in enumerate(
        zip(phases, _csv(path / "timing.csv"), _csv(path / "activity.csv"), strict=True)
    ):
        start = int(t["start_tick"])
        end = int(t["sample_tick"])
        starts.append(start)
        if first <= i < stop:
            k = (i - first) % 2
            require(
                p.rising == bool(k) and i == int(t["vector"]) == int(a["vector"]),
                "changed operation order",
            )
            calls[k] += int(a["neighbor_calls"])
            ticks[k] += end - start + 1
            if k == 1:
                spans.append(end - starts[i - 1] + 1)
    require(
        sum(calls) == run["neighbor_calls"]
        and sum(ticks) == sum(spans) == run["ticks"]
        and len(spans) == (stop - first) // 2,
        "telemetry was not charged to whole operations",
    )
    delay = [-1, -1]
    total = -1
    counts = Counter()
    edges = 0
    current = ["0"] * v.WIDTH
    for entry in _csv(path / "events.csv"):
        name = entry["kind"]
        i = int(entry["vector"])
        if i < 0 or not name.startswith("W") or not name[1:].isdigit():
            continue
        j = int(name[1:])
        require(j < v.WIDTH, "unexpected instrumentation on timed board")
        _, raw = meter.parse(entry["detail"])
        kind, fields = anvil._parse(raw)
        require(kind == "redstone_lamp", "foreign practice output")
        bit = str(int(fields["lit"] == "true"))
        if current[j] == bit:
            continue
        current[j] = bit
        if not first <= i < stop:
            continue
        edges += 1
        k = (i - first) % 2
        if bit != phases[i].lamps[j]:
            counts[k] += 1
        corrected = int(entry["tick"]) - (4 if bit == "0" else 0)
        delay[k] = max(delay[k], corrected - starts[i])
        total = max(total, corrected - starts[i - k])
    require(
        edges == run["output_edges"]
        and sum(counts.values()) == run["extra_edge_pairs"]
        and max(delay) == 2 * run["capture_delay_rt"]
        and min(delay) >= 0,
        "missing read or read-after-write aperture, or unreconciled lamp timing",
    )
    n = len(spans)
    return dict(
        take=run["take"],
        board=run["board"],
        transactions=n,
        elapsed_ns=run["elapsed_ns"],
        hz=n * 1e9 / run["elapsed_ns"],
        calls=run["neighbor_calls"],
        calls_per_transaction=sum(calls) / n,
        peak_per_gt=run["peak_per_gt"],
        gt_per_s=run["gt_per_s"],
        gt_per_transaction=sum(ticks) / n,
        max_transaction_gt=max(spans),
        phase_calls=[x / n for x in calls],
        phase_gt=[x / n for x in ticks],
        extra_pairs=[counts[0], counts[1]],
        setup_to_lamp_rt=delay[0] / 2,
        rise_to_lamp_rt=delay[1] / 2,
        first_drive_to_lamp_rt=total / 2,
    )


def measure(path, boards, phases, *, replay, attempts):
    fixtures = [replace(b.fixture, vectors=[phase.pins for phase in phases]) for b in boards]
    require(
        len(phases) * (1 + 2 * v.HALF_GT) <= 3_000_000, "timing trace lacks worst-case capacity"
    )
    trial = lab.run(
        path,
        fixtures,
        v.PREFIX,
        capture=0,
        probes=[b.probes for b in boards],
        expected=[b.timed_probes(phases) for b in boards],
        attempts=attempts,
        replay=replay,
        limit=3_000_000,
    )
    groups = []
    for group in trial["groups"]:
        runs = [
            transaction(path / group["id"] / f"{i}{run['board']}", run, phases)
            for i, run in enumerate(group["runs"])
        ]
        pairs = []
        for i in (0, 2):
            a, b = sorted(runs[i : i + 2], key=lambda r: r["board"])
            pairs.append(
                dict(
                    hz_gain=b["hz"] / a["hz"] - 1,
                    read_no_slower=b["setup_to_lamp_rt"] <= a["setup_to_lamp_rt"],
                    write_no_slower=b["rise_to_lamp_rt"] <= a["rise_to_lamp_rt"],
                    faster_end_to_end=b["first_drive_to_lamp_rt"] < a["first_drive_to_lamp_rt"],
                )
            )
        groups.append(
            dict(
                id=group["id"],
                valid=group["valid"],
                jitter=group["jitter"],
                order=group["order"],
                runs=runs,
                pairs=pairs,
            )
        )
    valid = [g for g in groups if g["valid"]]
    require(
        [g["order"] for g in valid] == ["ABBA", "BAAB"]
        and all(max(g["jitter"].values()) <= 0.10 for g in valid),
        "partial or noisy crossover",
    )
    pairs = [p for g in valid for p in g["pairs"]]
    metrics = {}
    for side in ("A", "B"):
        rows = [r for g in valid for r in g["runs"] if r["board"] == side]
        n = sum(r["transactions"] for r in rows)
        elapsed = sum(r["elapsed_ns"] for r in rows)
        require(len(rows) == 4 and n == 4 * len(v.operations()), "incomplete transaction count")
        metrics[side] = dict(
            transactions=n,
            elapsed_ns=elapsed,
            hz=n * 1e9 / elapsed,
            calls_per_transaction=sum(r["calls"] for r in rows) / n,
            max_transaction_gt=max(r["max_transaction_gt"] for r in rows),
            worst_jitter=max(g["jitter"][side] for g in valid),
            first_drive_to_lamp_rt=max(r["first_drive_to_lamp_rt"] for r in rows),
            rise_to_lamp_rt=max(r["rise_to_lamp_rt"] for r in rows),
            setup_to_lamp_rt=max(r["setup_to_lamp_rt"] for r in rows),
        )
    gain = metrics["B"]["hz"] / metrics["A"]["hz"] - 1
    margin = max(row["worst_jitter"] for row in metrics.values())
    gates = dict(
        **trial["gates"],
        positive_pairs=all(p["hz_gain"] > 0 for p in pairs),
        gain_above_jitter=gain > margin,
        read_no_slower=all(p["read_no_slower"] for p in pairs),
        write_no_slower=all(p["write_no_slower"] for p in pairs),
        faster_end_to_end=all(p["faster_end_to_end"] for p in pairs),
    )
    return dict(
        status="PASS" if all(gates.values()) else "REDESIGN",
        metrics=metrics,
        hz_gain=gain,
        gates=gates,
        groups=groups,
        first_utc=trial["first_utc"],
        last_utc=trial["last_utc"],
    )
