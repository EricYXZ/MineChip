"""Diagnostic activity attribution on a retained, physically extracted M2 memory.

The Java counter reports one *block state* write at a watched coordinate.
A comparator changing between two nonzero strengths can cause neighbor work
without such a write. Keep measured transitions separate from modeled signal
changes. This report has no effect on the qualification or timing protocol.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path

from rededa.verify.ticks import Device, Network
from tools.weave3_micro.meter import _csv, digest, require, save
from . import lab_io as io, mem_proof, mem_ticks, mem_workload as wl
from .mem_extract import Extracted


def domains(e):
    """Partition by connectivity, starting at proven cell and receiver contacts."""
    site = {}

    def trace(roots, label):
        todo = list(roots)
        while todo:
            p = todo.pop()
            if p in site:
                continue
            site[p] = label
            todo.extend(e.deps[p])

    buses = ["write", *(f"read{p}" for p in range(e.reads))]
    addr = {
        name: set(e.inputs[e.width + i * e.aw : e.width + (i + 1) * e.aw])
        for i, name in enumerate(buses)
    }
    controls = set(e.inputs[e.width :])
    for p, sources in e.support.items():
        if not sources or e.upstream[p] or not sources <= controls:
            continue
        if sources == {e.capture}:
            site[p] = "capture.tree"
        elif sources == {e.we}:
            site[p] = "enable.tree"
        elif sources == {e.clock}:
            site[p] = "clock.tree"
        elif sources <= {e.clock, e.we}:
            site[p] = "write.enable"
        else:
            (bus,) = (name for name, pins in addr.items() if sources & pins)
            site[p] = bus + (".select" if addr[bus] <= sources else ".decode")
    for control, spine in e.walls.items():
        for p in spine.raw:
            site[p] = "capture.tree" if control == e.capture else "enable.tree"
    for cell in e.cells.values():
        for p in cell.loop:
            site[p] = "cell.loop"
        site[cell.write] = "cell.write"
    for port in range(e.reads):
        for r, j in e.cells:
            p = e.probes["read", port, r, j]
            site[p] = f"read{port}.mask"
            trace([e.eq[p][1][0]], f"read{port}.branch")
    for j in range(e.lanes):
        trace([e.probes["data", j]], "input.dac")
        if ("inlet", j) in e.probes:
            trace([e.probes["inlet", j]], "input.inlet")
    for port in range(e.reads):
        trace([e.probes["bus", port, j] for j in range(e.lanes)], f"read{port}.trunk")
    trace([e.eq[cell.write][1][0] for cell in e.cells.values()], "write.branch")
    for i, lamp in enumerate(e.outputs):
        site[lamp] = "capture.lamp"
        (lock,) = e.eq[lamp][1]
        site[lock] = "capture.register"
        trace([e.eq[lock][1][0]], f"read{i // e.width}.adc")
    require(e.eq.keys() <= site.keys(), f"{len(e.eq.keys() - site.keys())} unassigned memory sites")
    return site


def _table(counters, cycles):
    rows = []
    for (we, phase, section), counts in sorted(counters.items()):
        rows.append(
            dict(we=we, phase=phase, section=section, cycles=cycles[we], counts=dict(counts))
        )
    return rows


def predict(e, sections, *, joint, blank=None):
    """Simulate the identical scored control stream, including nonzero strength changes."""
    phases = wl.JOINT_GROUP if joint else wl.GROUP
    vectors = wl.timed(e.width, e.reads, joint=joint)
    period = 2 * e.delay + 144
    devices = mem_ticks.devices(e)
    # Counterfactual only. A real route must account for the extra strobe
    # tree, handoff delay, clearance, feedback, and two-order measurements.
    if blank is not None:
        ports, assertion, release = blank
        require(
            ports and set(ports) <= set(range(e.reads)) and 0 <= assertion <= release < period // 2,
            "invalid hypothetical window",
        )
        blank_pin = ("hypothetical inhibit at receiver",)
        devices[blank_pin] = Device("source")
        for port in ports:
            for lane in range(e.lanes):
                p = e.probes["bus", port, lane]
                original = devices[p]
                require(original.kind == "compare" and not original.side, "not an open receiver")
                devices[p] = Device(
                    "subtract", original.rear, (blank_pin,), initial=original.initial
                )
    prior = {p: d.initial for p, d in devices.items()}
    fast = {p: kind for p, (kind, _, _, _) in e.eq.items() if kind not in ("max", "constant")}
    counts = defaultdict(Counter)
    start = wl.WARMUP * phases
    stop = start + wl.SCORED * phases
    enables = [int(v.drive[-3]) for v in vectors[::phases]]
    cycles = Counter(enables[wl.WARMUP : -1])

    class Activity(mem_ticks.Monitor):
        def changed_at(self, network, point, value):
            super().changed_at(network, point, value)
            kind = fast.get(point)
            if kind is None:
                return
            old = prior[point]
            prior[point] = value
            n = (network.now - 1) // period
            if start <= n < stop:
                op, phase = divmod(n, phases)
                row = counts[enables[op], phase, sections[point]]
                if kind in {"compare", "subtract"}:
                    row["cmp_level" if old and value else "cmp_edge"] += 1
                else:
                    row[kind] += 1

    tracker = Activity(e, period, vectors, phases)
    drives = []
    last = "0" * len(e.inputs)
    for i, frame in enumerate(vectors):
        if blank is not None and last[-3] != frame.drive[-3]:
            enabled = int(frame.drive[-3])
            offset = 2 * (assertion if enabled else release)
            drives.append((1 + i * period + offset, blank_pin, enabled * 15))
        drives.extend(
            (1 + i * period, p, int(bit) * 15)
            for p, bit, old in zip(e.inputs, frame.drive, last, strict=True)
            if bit != old
        )
        last = frame.drive
    drives.sort(key=lambda ev: ev[0])
    stats = Network(devices, monitor=tracker, event_limit=10_000_000).run(
        drives, period * len(vectors)
    )
    require(
        not stats["pending"] and not stats["warning_counts"] and max(tracker.last) + 14 < period,
        "invalid activity preflight",
    )
    tracker.finish(len(vectors))
    ticks = [max(16, v + 14) + 1 for v in tracker.last]
    delays = [
        sum(ticks[i - phases + 2 : i]) + tracker.out[i]
        for i in range(start, stop)
        if tracker.out[i]
    ]
    return dict(
        rows=_table(counts, cycles),
        mean_gt=sum(ticks[start:stop]) / wl.SCORED,
        end_to_end_rt=max(delays) / 2,
        hypothetical_inhibit=blank,
    )


def _sealed_csv(folder, record, name):
    path = folder / name
    require(digest(path) == record["hashes"][name], f"altered {name}")
    return _csv(path)


def cold_events(folder, board, sections, *, joint):
    """Recount all watched writes. Exclude installation and dedicated park groups."""
    result = io.read(folder / "result.json")
    require(result["status"] == "CLOSED" and result["loads"] == 3, "missing cold chain")
    stages = wl.cold(board.width, board.reads, joint=joint)
    phases = wl.JOINT_GROUP if joint else wl.GROUP
    counts = defaultdict(Counter)
    cycles = Counter()
    # Order matches the recorder: first the lamps, then every remaining block.
    pins = list(dict.fromkeys([*board.outputs, *sorted(board.blocks)]))
    names = [
        f"{x}, {y}, {z} Block{{minecraft:{board.blocks[x, y, z].partition('[')[0]}}}"
        for x, y, z in pins
    ]
    for s, (trial, frames) in enumerate(zip(result["rounds"], stages, strict=True)):
        require(trial["stage"] == s and trial["clean"], "wrong cold record")
        path = folder / f"stage{s}"
        seen = [0] * len(frames)
        previous = {}
        we = [int(f.drive[-3]) for f in frames[::phases]]
        cycles.update(we[1:-2])
        for ev in _sealed_csv(path, trial, "events.csv"):
            n = int(ev["vector"])
            if n < 0:
                continue
            require(n < len(frames), "out-of-bounds event")
            if ev["kind"] == "DRIVE":
                require(ev["detail"] == frames[n].drive, "different cold workload")
            if not ev["kind"].startswith("W"):
                continue
            idx = int(ev["kind"][1:])
            require(0 <= idx < len(pins) and ev["detail"].startswith(names[idx]), "detached watch")
            seen[n] += 1
            op, phase = divmod(n, phases)
            if 1 <= op < len(we) - 2:
                pos = pins[idx]
                sub = counts[we[op], phase, sections[pos]]
                sub["writes"] += 1
                if previous.get(idx) == n:
                    sub["repeat_in_phase"] += 1
                if board.blocks[pos].startswith("comparator"):
                    sub["comparator"] += 1
                previous[idx] = n
        for n, (actual, activity) in enumerate(
            zip(seen, _sealed_csv(path, trial, "activity.csv"), strict=True)
        ):
            require(
                int(activity["vector"]) == n and actual == int(activity["changes"]),
                "missing watched state",
            )
    return _table(counts, cycles)


def measured(folder, board, *, joint):
    """Use all valid timing takes. Each section here is an entire board."""
    result = io.read(folder / "result.json")
    phases = wl.JOINT_GROUP if joint else wl.GROUP
    frames = wl.timed(board.width, board.reads, joint=joint)
    enables = [int(f.drive[-3]) for f in frames[::phases]]
    records = {}
    valid = [g for g in result["groups"] if g["valid"]]
    require([g["order"] for g in valid] == ["ABBA", "BAAB"], "missing paired readout")
    for g in valid:
        for i, trial in enumerate(g["runs"]):
            side = trial["board"]
            path = folder / g["id"] / f"{i}{side}"
            counts = defaultdict(Counter)
            require(
                side == g["order"][i]
                and trial["clean"]
                and trial["cycles"] == wl.SCORED
                and trial["warmup"] == wl.WARMUP,
                "wrong timing take",
            )
            for n, (f, a, s) in enumerate(
                zip(
                    frames,
                    _sealed_csv(path, trial, "activity.csv"),
                    _sealed_csv(path, trial, "samples.csv"),
                    strict=True,
                )
            ):
                require(
                    int(a["vector"]) == n and f.drive == s["inputs"] and s["status"] == "PASS",
                    "unmatched drive",
                )
                op, phase = divmod(n, phases)
                if wl.WARMUP <= op < len(enables) - 1:
                    row = counts[enables[op], phase, side]
                    for key in (
                        "changes",
                        "neighbor_calls",
                        "comparator_changes",
                        "repeater_changes",
                        "torch_changes",
                    ):
                        row[key] += int(a[key])
            require(
                sum(v["neighbor_calls"] for v in counts.values()) == trial["neighbor_calls"],
                "call counter drift",
            )
            require(
                side not in records or records[side] == counts, "nonrepeatable physical activity"
            )
            records[side] = counts
    return _table(
        {k: v for r in records.values() for k, v in r.items()}, Counter(enables[wl.WARMUP : -1])
    )


def attribution(timing, simulated):
    """Separate the exact sample phases from an estimated per-device call budget.

    The weights approximate ordinary Java fanouts in groups of six neighbor
    notifications. Report every residual against the actual global counters.
    The wall sequence and repeater lock transitions have separate costs, so
    the two capture phases are taken directly from Java, never fit to a model.
    """
    weights = dict(lever=18, repeater=6, torch=42, cmp_edge=12, cmp_level=6)
    observed = {(r["we"], r["phase"]): r for r in timing if r["section"] == "B"}
    capture = max(h for _, h in observed) - 1
    cycles = sum(r["cycles"] for (_, h), r in observed.items() if not h)
    require(cycles > 0 and capture > 0, "empty or partial exposure")
    by_phase, by_section = Counter(), Counter()
    for r in simulated:
        key = r["we"], r["phase"]
        if r["phase"] < capture:
            require(r["cycles"] == observed[key]["cycles"], "different activity exposure")
            calls = sum(weights[name] * n for name, n in r["counts"].items())
            by_phase[key] += calls
            by_section[r["section"]] += calls
    capture_total = 0
    calibration = []
    for k, r in sorted(observed.items()):
        actual = r["counts"]["neighbor_calls"]
        if r["phase"] >= capture:
            capture_total += actual
        else:
            n = r["cycles"]
            calibration.append(
                dict(
                    we=k[0],
                    phase=k[1],
                    measured=actual / n,
                    estimated=by_phase[k] / n,
                    residual=(by_phase[k] - actual) / n,
                )
            )
    return dict(
        weights=weights,
        estimated_per_cycle={k: v / cycles for k, v in sorted(by_section.items())},
        measured_capture_per_cycle=capture_total / cycles,
        measured_total_per_cycle=sum(r["counts"]["neighbor_calls"] for r in observed.values())
        / cycles,
        estimated_compute_per_cycle=sum(by_section.values()) / cycles,
        phases=calibration,
    )


def _interface(e):
    return dict(
        depth=e.depth,
        width=e.width,
        reads=e.reads,
        wall_taps={str(e.inputs.index(q)): len(w.readers) for q, w in e.walls.items()},
    )


def _relative(timing, original, candidate):
    old = attribution(timing, original)
    new = attribution(timing, candidate)
    cycles = sum(r["cycles"] for r in timing if r["section"] == "B" and not r["phase"])

    def fanout(rows):
        return (
            sum(
                old["weights"][name] * count
                for row in rows
                if row["section"] == "capture.tree"
                for name, count in row["counts"].items()
            )
            / cycles
        )

    delta = fanout(candidate) - fanout(original)
    savings = old["estimated_compute_per_cycle"] - new["estimated_compute_per_cycle"] - delta
    return dict(
        capture_tree_delta=delta,
        estimated_compute_by_section=new["estimated_per_cycle"],
        estimated_calls_saved=savings,
        estimated_calls_per_cycle=old["measured_total_per_cycle"] - savings,
    )


def forecast(reference, board, *, blank=None):
    """Compare a new physical layout with a measured reference on identical pins.

    Example for the two aligned receivers::

        from tools.hybrid4 import rf_compact
        baseline = report(measured_folder)
        layout = rf_compact.build(16, 32, 2, align=True)
        native = forecast(baseline, layout)
        ideal = forecast(baseline, layout, blank=((0, 1), 24, 24))

    The model carries over the reference's unmodeled wall/lock overhead and
    residual. Inhibit simulations omit new distribution hardware and its cost.
    """
    e = Extracted(board)
    require(
        reference["interface"] == _interface(e)
        and reference["predicted"]["hypothetical_inhibit"] is None,
        "need an equivalent unmodified reference",
    )
    candidate = predict(e, domains(e), joint=reference["joint"], blank=blank)
    return dict(
        diagnostic_only=True,
        reference_sha256=reference["contacts_sha256"],
        contacts_sha256=e.digest,
        predicted=candidate,
        **_relative(
            reference["measured_timing"], reference["predicted"]["rows"], candidate["rows"]
        ),
    )


def report(base, *, blank=None):
    base = Path(base)
    spec = io.read(base / "selection.json")
    joint = spec["dimensions"].get("joint", False)
    path = base / "proofs" / "B"
    cert = io.read(path / "summary.json")
    require(
        all(digest(path / n) == cert["hashes"][n] for n in ("geometry.json", "pins.json")),
        "unsealed memory contacts",
    )
    board = mem_proof.load_board(path)
    e = Extracted(board)
    require(e.digest == cert["contacts_sha256"], "physical network changed")
    parts = domains(e)
    release = io.read(base / "result.json")["releases"]["B"]
    cold = base / release["name"]
    require(
        cold.parent == base and io.read(cold / "result.json") == release["result"],
        "unbound cold release",
    )
    timing = measured(base / "timing", board, joint=joint)
    prediction = predict(e, parts, joint=joint, blank=blank)
    return dict(
        format="minechip/memory-activity-1",
        diagnostic_only=True,
        joint=joint,
        interface=_interface(e),
        contacts_sha256=e.digest,
        cold_sha256=digest(cold / "result.json"),
        timing_sha256=digest(base / "timing" / "result.json"),
        sites=dict(Counter(parts.values())),
        measured_timing=timing,
        measured_cold=cold_events(cold, board, parts, joint=joint),
        predicted=prediction,
        call_model=attribution(timing, prediction["rows"]),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--inhibit",
        nargs=3,
        metavar=("PORTS", "RISE_RT", "FALL_RT"),
        help="Idealized WE to the receiving comparator sides, e.g. 0,1 24 24. Routing cost omitted.",
    )
    args = parser.parse_args()
    require(not args.output.exists(), "preserve earlier diagnostics")
    blank = None
    if args.inhibit:
        ports, rise, fall = args.inhibit
        blank = (tuple(map(int, ports.split(","))), int(rise), int(fall))
    save(args.output, report(args.trial, blank=blank))
