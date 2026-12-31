"""Static switching audit of completed full-chip crossover witnesses.

Read every raw Java counter. Compare the measured totals with transitions
between signed settled operating points and with isolated nibble receiver
steps. There is no clocked CPU simulation here. Estimates cannot be scored
as Java measurements or used to admit a routing change.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from pathlib import Path
from hashlib import sha256

import numpy as np

from rededa.pnr import signal_strength as ss
from rededa.verify import evidence_audit
from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import digest, require
from . import lab_io as io

FORMAT = "minechip/hybrid-switching-study-1"
# A torch transition normally notifies seven neighborhoods. A repeater or
# observer normally notifies one. Calibrate to the actual aggregate separately.
COST = {"torch": 42, "repeater": 6, "observer": 6, "comparator": 12}
SPLIT = 80


def _csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def _device(state):
    kind = state.partition("[")[0].removeprefix("minecraft:")
    return "torch" if kind.endswith("torch") else kind


def _weighted(counts):
    return sum(COST.get(k, 0) * n for k, n in counts.items())


def _raw(path, row):
    """Read hashes, both independent segment tables and every GT of a take."""
    folder = path / "raw"
    require(digest(path / "raw.json") == row["files"]["raw.json"], "unbound raw counter listing")
    files = io.read(path / "raw.json")["files"]
    for k in ("wallclock.csv", "activity.csv", "clock-skew.csv", "run-trace.csv"):
        require(digest(folder / k) == files[k], f"raw counter changed at {k}")
    require(files["wallclock.csv"] == row["sha256"], "wrong sprint")
    table = _csv(folder / "activity.csv")
    gt = np.loadtxt(
        folder / "wallclock.csv",
        delimiter=",",
        skiprows=1,
        usecols=(0, 1, 4, 7, 8, 12),
        dtype=np.int64,
        encoding="utf8",
    )
    require(
        len(table) == 2
        # Each of the two RUN spans has one more recorded timestamp than intervals.
        and len(gt) == row["ticks"] + len(table)
        and int(gt[:, 4].sum()) == row["neighbor_calls"]
        and int(gt[:, 3].sum()) == row["changes"],
        "partial measurement",
    )
    counts = Counter()
    for number, block in enumerate(table):
        group = gt[gt[:, 1] == number]
        require(
            len(group) > 0
            and np.all(np.diff(group[:, 0]) == 1)
            and int(group[:, 4].sum()) == int(block["neighbor_calls"])
            and int(group[:, 3].sum()) == int(block["changes"])
            and int(group[:, 3].max()) == int(block["max_changes_per_gt"]),
            "changed segment, interrupted GT stream or inconsistent peak",
        )
        counts.update({k[:-8]: int(v) for k, v in block.items() if k.endswith("_changes")})
    samples = _csv(folder / "run-trace.csv")
    delays = {
        int(r["master_delay_gt"]) for r in _csv(folder / "clock-skew.csv") if r["phase"] == "rise"
    }
    require(
        len(samples) == row["edges"]
        and len(delays) == 1
        and all(
            s["status"] == "PASS"
            and s["observed_q"] == s["expected_q"]
            and s["observed"] == s["expected"]
            for s in samples
        ),
        "wrong Q samples or skew",
    )
    workload = [(s["inputs"], s["observed_q"], s["observed"]) for s in samples]
    starts = np.array([int(s["rise_gt"]) for s in samples], dtype=np.int64) + delays.pop()
    period = row["period_gt"]
    # The last edge in each segment has no following live edge. Do not
    # splice a hold into a cycle or change any 186-edge Java denominator.
    complete = np.flatnonzero(np.diff(starts) == period)
    offsets = np.searchsorted(gt[:, 0], starts[complete])
    indices = offsets[:, None] + np.arange(period)
    require(
        len(complete) == len(samples) - 2
        and np.all(indices < len(gt))
        and np.array_equal(gt[indices, 0], starts[complete, None] + np.arange(period)),
        "incomplete, repeated, or overlapping capture windows",
    )
    return (
        dict(
            counts=dict(counts),
            take=row["take"],
            wallclock_sha256=files["wallclock.csv"],
            changes=row["changes"],
            calls=row["neighbor_calls"],
            edges=row["edges"],
            clean=row["clean"],
            block_entity_changes=int(gt[:, 5].sum()),
            period_gt=period,
            elapsed_ns=row["elapsed_ns"],
        ),
        workload,
        complete,
        gt[indices, 4],
    )


def _correlation(a, b):
    return float(np.corrcoef(a, b)[0, 1]) if np.std(a) > 0 and np.std(b) > 0 else None


def _profile(samples, selected, waves, names, address, words):
    q = ["0" * len(names)] + [s[1] for s in samples]
    bits = [names.index(k) for k in address]
    pc = [sum(int(s[j]) << i for i, j in enumerate(bits)) for s in q]
    calls = waves.sum(axis=1)
    floor = waves.min(axis=0)
    means = waves.mean(axis=0)
    address_changes = []
    other = []
    word_changes = []
    per_address = defaultdict(list)
    for n, cost in zip(selected, calls, strict=True):
        d = (pc[n] ^ pc[n + 1]).bit_count()
        address_changes.append(d)
        other.append((int(q[n], 2) ^ int(q[n + 1], 2)).bit_count() - d)
        word_changes.append((words[pc[n]] ^ words[pc[n + 1]]).bit_count())
        per_address[pc[n]].append(int(cost))
    bins = []
    for i in range(0, len(means), SPLIT):
        window = slice(i, i + SPLIT)
        bins.append(
            dict(
                start_gt=i,
                stop_gt=min(i + SPLIT, len(means)),
                mean_calls=float(means[window].sum()),
                repeated_floor=int(floor[window].sum()),
            )
        )
    return dict(
        windows=len(samples) - 2,
        excluded_partial_windows=2,
        calls_mean=float(calls.mean()),
        calls_std=float(calls.std()),
        phase_floor=int(floor.sum()),
        peak_gt_index=int(np.argmax(means)),
        peak_mean_calls=float(means.max()),
        peak_any_calls=int(waves.max()),
        address_correlation=_correlation(address_changes, calls),
        nonaddress_q_correlation=_correlation(other, calls),
        instruction_correlation=_correlation(word_changes, calls),
        phases=bins,
        address_groups=[
            dict(
                address=k,
                windows=len(v),
                mean_calls=sum(v) / len(v),
                min_calls=min(v),
                max_calls=max(v),
            )
            for k, v in sorted(per_address.items())
        ],
    ), pc


def _baseline(counts, calls, edges):
    estimate = _weighted(counts)
    return dict(
        measured_calls_per_cycle=calls / edges,
        actual_writes_per_cycle={k: v / edges for k, v in counts.items()},
        modeled_by_kind={k: counts[k] * v / edges for k, v in COST.items()},
        unassigned_calls_per_cycle=(calls - estimate) / edges,
        residual_fraction=(calls - estimate) / calls,
    )


def _receiver(layout, model, pc, words):
    """Old, physically extracted ADC only. Drive one clean bus step per word.

    Omit row arrivals, address skew and the full-chip timing graph. This
    isolates the switching introduced by the receiver itself even under the
    favorable assumption of a direct old-to-new transfer.
    """
    domain = set().union(*model.adc_sites.values())
    buses = {c.bus: c.bits[0] for c in model.channels}
    sites = {p: i for c in model.channels for i, p in zip(c.bits, c.out, strict=True)}
    domain.update(buses)
    states = {tuple(r[:3]): r[3] for r in layout["blocks"] if tuple(r[:3]) in domain}
    levels = model.levels(
        {cell.select: int(row == pc[0]) for c in model.channels for row, cell in enumerate(c.rows)}
    )

    def front(p):
        kind, d, _ = ss._parse(states.get(p, "air"))
        if kind in ("compare", "subtract", "repeater"):
            return ss._add(p, ss._neg(d))

    devices = {}
    for p in model.order:
        if p not in domain:
            continue
        if p in buses:
            devices[p] = Device("source", initial=(words[pc[0]] >> buses[p]) & 15)
            continue
        kind, parents, arg, delay = model.eq[p]
        split = kind in ("compare", "subtract")
        target = front(p)
        if split:
            require(arg < 0, "unexpected receiver override")
        devices[p] = Device(
            {"max": "wire", "constant": "source"}.get(kind, kind),
            parents[:1] if split else parents,
            parents[1:] if split else (),
            max(delay, 1),
            levels[p],
            prioritize=target is not None and front(target) not in (None, p),
        )
    interval = 2 * max(model.arr[p] - model.arr[c.bus] for c in model.channels for p in c.out) + 32
    interval = max(128, interval)
    width = len(layout["program_rom"]["data_z"])
    actual = np.zeros((len(pc) - 1, width), dtype=np.int64)
    expected = np.zeros_like(actual)
    for n, (a, b) in enumerate(zip(pc, pc[1:])):
        for bit in sites.values():
            expected[n, bit] = ((words[a] ^ words[b]) >> bit) & 1

    class Recorder:
        pulse_nodes = frozenset()

        def __init__(self):
            self.after = [(words[pc[0]] >> i) & 1 for i in range(width)]
            self.completed = 0

        def check(self, n):
            while self.completed < n:
                want = words[pc[self.completed + 1]]
                require(
                    all(self.after[b] == (want >> b) & 1 for b in sites.values()),
                    "isolated receiver did not settle to the measured word",
                )
                self.completed += 1

        def changed_at(self, net, p, value):
            if p in sites:
                n = (net.now - 1) // interval
                self.check(n)
                bit = sites[p]
                self.after[bit] = int(value != 0)
                actual[n, bit] += 1

    monitor = Recorder()
    net = Network(devices, monitor=monitor)
    result = net.run(
        (
            (1 + i * interval, p, (words[address] >> bit) & 15)
            for i, address in enumerate(pc[1:])
            for p, bit in buses.items()
        ),
        interval * (len(pc) - 1),
    )
    monitor.check(len(pc) - 1)
    require(
        not result["pending"]
        and not result["warning_counts"]
        and np.all(actual >= expected)
        and np.all((actual - expected) % 2 == 0),
        "unsettled receiver or dropped output transition",
    )
    return actual - expected


def _static(layout, samples, pc, words, selected, waves):
    """Bit-parallel settled projections. No Java process, clock or CPU event run."""
    circuit = evidence_audit.Circuit(layout)
    n = len(samples)
    states = evidence_audit._columns(["0" * len(layout["registers"])] + [r[1] for r in samples])
    require(all(set(r[0]) == {"0"} for r in samples), "unexpected external data switches")
    mask = (1 << (n + 1)) - 1
    drives = [0] * len(circuit.inputs)
    values = circuit.levels(drives, states, mask)
    registered = sum(((s ^ (s >> 1)) & (mask >> 1)).bit_count() for s in states)
    minimum = Counter()
    roles = defaultdict(Counter)
    clock = Counter()
    leaves = {}
    for x, y, z, block, _, role in layout["blocks"]:
        point = (x, y, z)
        kind = _device(block)
        if kind not in COST:
            continue
        if role in ("clock", "oscillator"):
            clock[kind] += 1
        if point not in values:
            continue
        r = values[point]
        changes = ((r ^ (r >> 1)) & (mask >> 1)).bit_count()
        roles[role][kind] += changes
        minimum[kind] += changes
        leaves[point] = (kind, role)
    report = dict(
        state_bit_changes=registered,
        observable_sites=len(leaves),
        steady_transitions=dict(minimum),
        estimated_settled_calls_per_cycle=_weighted(minimum) / n,
        physical_clock_sites=dict(clock),
        estimated_two_clock_edges_per_site=2 * _weighted(clock),
        by_role={
            k: dict(changes=dict(v), settled_estimate_per_cycle=_weighted(v) / n)
            for k, v in sorted(roles.items())
        },
    )
    if not circuit.hybrid_rom:
        return report
    probes = list(map(tuple, layout["program_rom"]["data_probes"]))
    for i, p in enumerate(probes):
        require(
            all((values[p] >> j & 1) == (words[a] >> i & 1) for j, a in enumerate(pc)),
            "signed data taps differ from addressed words",
        )
    excess = _receiver(layout, circuit.hybrid_rom, pc, words)

    # Broadcast the same 187 captured states into one nominal lane plus one
    # independent single-bit perturbation per data rail. Q and external data
    # are fixed. A trial changes the real binary contact, never the CPU RTL.
    step = n + 1
    all_words = (1 << (step * (len(probes) + 1))) - 1
    repeat = all_words // mask
    contacts = {p: (values[p] * repeat) ^ (mask << (step * (i + 1))) for i, p in enumerate(probes)}
    variants = circuit.levels(drives, [s * repeat for s in states], all_words, captured=contacts)
    sensitivities = [Counter() for _ in probes]
    propagated = [Counter() for _ in probes]
    profiles = [Counter() for _ in probes]
    for p, (kind, role) in leaves.items():
        require((variants[p] & mask) == values[p], "nominal static assignment changed")
        diff = (variants[p] ^ (values[p] * repeat)) >> step
        while diff:
            i = ((diff & -diff).bit_length() - 1) // step
            word = (diff >> (step * i)) & mask
            flips = (word >> 1).bit_count()
            sensitivities[i][kind] += flips
            propagated[i][role] += flips * COST[kind]
            profiles[i][word] += COST[kind]
            diff ^= word << (step * i)
    rails = []
    pressure = np.zeros_like(excess)
    for i, p in enumerate(probes):
        transitions = ((values[p] ^ (values[p] >> 1)) & (mask >> 1)).bit_count()
        for j in np.flatnonzero(excess[:, i]):
            flag = 1 << (int(j) + 1)
            pressure[j, i] = excess[j, i] * sum(
                cost for word, cost in profiles[i].items() if word & flag
            )
        rails.append(
            dict(
                bit=i,
                probe=list(p),
                physical_flips=transitions,
                isolated_receiver_extra_edges=int(excess[:, i].sum()),
                affected_sites_per_flip=sum(sensitivities[i].values()) / n,
                modeled_calls_per_flip=_weighted(sensitivities[i]) / n,
                modeled_calls_by_role={k: v / n for k, v in sorted(propagated[i].items())},
                extra_edge_sensitivity_per_cycle=float(pressure[:, i].mean()),
            )
        )
    report["rail_sensitivity"] = sorted(rails, key=lambda r: -r["extra_edge_sensitivity_per_cycle"])
    report["isolated_receiver_extra_edges"] = int(excess.sum())
    costs = waves.sum(axis=1)
    report["receiver_extra_edge_correlation"] = _correlation(excess[selected].sum(axis=1), costs)
    report["receiver_weighted_correlation"] = _correlation(pressure[selected].sum(axis=1), costs)
    return report


def _profile_board(folder, label, groups, pins, words):
    layout = io.read(folder / label / "layout.json")
    names = [r["name"] for r in io.read(folder / label / "osc.json")["registers"]]
    require(names == list(layout["registers"]), "different Q projection order")
    rows = []
    signatures = set()
    workload = None
    valid = []
    index = None
    matrices = []
    for group in groups:
        for i, item in enumerate(group["runs"]):
            if item["board"] != label:
                continue
            trial = folder / group["id"] / f"{i}{label}"
            row, samples, indices, waves = _raw(trial, item)
            require(workload is None or samples == workload, "workload changed across takes")
            workload = samples
            row.update(
                group=group["id"],
                valid_group=group["valid"],
                phase_sha256=sha256(waves.astype("<i8", copy=False).tobytes()).hexdigest(),
            )
            rows.append(row)
            if group["valid"]:
                signatures.add(
                    io.sha(
                        {k: row[k] for k in ("phase_sha256", "calls", "changes", "counts", "edges")}
                    )
                )
                require(
                    index is None or np.array_equal(indices, index), "different observed edge set"
                )
                index = indices
                valid.append(row)
                matrices.append(waves)
    require(len(valid) == 4, "expected two crossed pairs in each order")
    matrix = np.mean(matrices, axis=0)
    phases, pc = _profile(workload, index, matrix, names, pins["address_q"], words)
    totals = sum((Counter(row["counts"]) for row in valid), Counter())
    edges = sum(row["edges"] for row in valid)
    stats = _baseline(totals, sum(row["calls"] for row in valid), edges)
    settled = _static(layout, workload, pc, words, index, matrix)
    stats["torch_beyond_settled_per_cycle"] = COST["torch"] * (
        totals["torch"] / edges - settled["steady_transitions"]["torch"] / len(workload)
    )
    return dict(
        raw=rows,
        scored_count=4,
        distinct_scored_signatures=len(signatures),
        workload_sha256=io.sha(workload),
        activity=stats,
        phase=phases,
        static=settled,
    )


def inspect(folder):
    """Analyze a replayed baseline or packaging crossover, preserving every take."""
    folder = Path(folder)
    report = io.read(folder / "result.json")
    head = io.read(folder / "header.json")
    require(
        digest(folder / "header.json") == report["header_sha256"]
        and head["game"] == "Java 26.4"
        and head["mode"] == report["mode"]
        and [g["order"] for g in report["groups"] if g["valid"]] == ["ABBA", "BAAB"],
        "wrong archived crossover",
    )
    pins = io.read(folder / "B" / "program-rom.json")
    words = [
        int(w, 16)
        for w in (folder / "B" / "firmware/program.hex").read_text(encoding="ascii").splitlines()
    ]
    for label in "AB":
        require(
            digest(folder / label / "layout.json") == head["boards"][label]["layout_sha256"],
            "unbound physical layout",
        )
    sides = {k: _profile_board(folder, k, report["groups"], pins, words) for k in "AB"}
    require(sides["A"]["workload_sha256"] == sides["B"]["workload_sha256"], "unmatched pair")
    return dict(
        format=FORMAT,
        input_sha256=digest(folder / "result.json"),
        classification=report["status"],
        mode=report["mode"],
        weights=COST,
        scored=False,
        scope=[
            "Measured counts are global Java counters. Per-kind and per-role calls are estimates.",
            "Aligned windows omit only the last edge of each uninterrupted RUN segment.",
            "The per-GT minimum is a descriptive envelope. It is not an idle power measurement.",
            "Receiver steps omit row skew. Single-bit settled sensitivities overlap and are not additive.",
        ],
        sides=sides,
    )


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args(argv)
    result = inspect(args.folder)
    io.freeze(args.out, result, args.out.exists())
    for label, side in result["sides"].items():
        print(label, side["activity"], flush=True)
        for row in side["static"].get("rail_sensitivity", [])[:4]:
            print(row, flush=True)


if __name__ == "__main__":
    main()
