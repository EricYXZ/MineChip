"""Event audit of the isolated 8x4 array, including raw DAC and both address ports.

The only stimuli are the twelve physical levers. The four-bit write strobe
lasts eight game ticks. Raw event records cover each source, logic and
storage site in the electrically extracted cone, even on rejected runs.
"""

from __future__ import annotations

import argparse
from collections import Counter
import gzip
from itertools import product
import json
from pathlib import Path
from random import Random

from rededa.verify.ticks import Network
from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from . import retained_lvs, retained_macro, retained_proof, retained_ring
from .chip_transitions import _walk
from .retained_sweep import ORDERS


def workload():
    """Exercise WA/RA in both modes, every alias level change and address pair."""
    rng = Random(0xF00D203)
    words = [(11 * r + 4) % 16 for r in range(8)]
    result = [(word, r, (r + 3) % 8, 1) for r, word in enumerate(words)]
    result.extend((rng.getrandbits(4), 7 - r, r, 0) for r in _walk(8))
    accesses = list(product(range(8), range(8), range(2)))
    rng.shuffle(accesses)
    result.extend((rng.getrandbits(4), w, r, we) for w, r, we in accesses)
    for a, b in product(range(16), repeat=2):
        row = (a + 3 * b) % 8
        result.extend(((a, row, row, 1), (b, row, row, 1)))
    result.append((0, 0, 0, 0))
    return result


def _bits(data, w, r, we):
    require(
        all(
            type(v) is int and 0 <= v < (1 << n)
            for v, n in zip((data, w, r, we), (4, 3, 3, 1), strict=True)
        ),
        "wrong aperture operation width",
    )
    return [
        (value >> i) & 1 for value, n in ((data, 4), (w, 3), (r, 3), (we, 1)) for i in range(n)
    ] + [0]


def _plan(e, ops, span, width_rt):
    drives = []
    previous = [0] * 12
    reference = []
    words = [0] * 8
    for k, op in enumerate(ops):
        data, w, r, we = op
        pins = _bits(*op)
        start = 1 + 2 * k * span
        drives.extend(
            (start, p, 15 * v)
            for p, v, old in zip(e.inputs, pins, previous, strict=True)
            if v != old
        )
        previous = pins
        reference.append((pins, tuple(words), words[r], None))
        drives.extend(((start + span, e.clock, 15), (start + span + 2 * width_rt, e.clock, 0)))
        if we:
            words[w] = data
        reference.append((pins, tuple(words), words[r], w if we else None))
    return drives, reference


def exercise(e, ops, *, reverse=False, priority=True, width_rt=4):
    span = 2 * e.settle_rt + 2 * width_rt + 32
    drives, reference = _plan(e, ops, span, width_rt)
    devices = e.devices((0,) * 8, reverse=reverse, priority=priority)
    order = tuple(sorted(devices))
    index = {p: i for i, p in enumerate(order)}
    events = [[] for _ in reference]
    changes = Counter()

    class Watch:
        pulse_nodes = frozenset()

        def changed_at(self, net, p, v):
            phase, tick = divmod(net.now - 1, span)
            events[phase].append([tick, index[p], v])
            changes[devices[p].kind] += 1

    if reverse:
        drives.reverse()
    result = Network(devices, monitor=Watch(), event_limit=10_000_000).run(
        drives, span * len(reference)
    )
    live = {p: d.initial for p, d in devices.items()}
    counted = {
        "q": [c.junction for c in e.cells],
        "retained": [c.retained for c in e.cells],
        "output": list(e.outputs),
        "bus": [e.taps["bus"]],
        "read_gate": [e.taps["sense_gate", r] for r in range(8)],
    }
    wrong = Counter()
    extras = Counter()
    first = {}
    hist = []
    observed = []
    times = []

    def flag(kind, k, detail):
        wrong[kind] += 1
        first.setdefault(kind, [k, detail])

    for k, (pins, words, read, active) in enumerate(reference):
        initial = live.copy()
        seen = Counter()
        windows = {}
        for t, i, v in events[k]:
            p = order[i]
            if live[p] == v:
                flag("duplicated_change", k, p)
            live[p] = v
            seen[p] += 1
            windows.setdefault(p, []).append((t, v))
        want = e.levels(pins, words)
        mismatches = [p for p in order if live[p] != want[p]]
        if mismatches:
            p = mismatches[0]
            flag("incomplete_settling", k, [len(mismatches), p, live[p], want[p]])
        got = sum(int(bool(live[p])) << i for i, p in enumerate(e.outputs))
        analogous = live[e.taps["bus"]]
        actual = tuple(live[c.junction] for c in e.cells)
        observed.append([actual, analogous, got])
        if (read, read, words) != (got, analogous, actual):
            flag("bad_read_or_state", k, observed[-1])
        for r in range(8):
            for tag, rt, lead, levels in (
                ("write_gate", e.close_rt, e.close_rt - e.open_rt, (0, 15)),
                ("feedback_gate", e.inhibit_rt, 0, (15, 0)),
            ):
                p = e.taps[tag, r]
                expected = (
                    []
                    if r != active
                    else [(2 * (rt - lead), levels[0]), (2 * (rt + width_rt), levels[1])]
                )
                if windows.get(p, []) != expected:
                    flag("bad_local_window", k, [r, tag, windows.get(p, []), expected])
        for name, sites in counted.items():
            for p in sites:
                excess = seen[p] - int(initial[p] != want[p])
                if excess > 0:
                    extras[name] += excess
                    first.setdefault("extra_" + name, [k, p, windows[p]])
        times.append(events[k][-1][0] if events[k] else 0)
        hist.append(sum(seen.values()))
    status = (
        "PASS"
        if not wrong and not extras and not result["warning_counts"] and not result["pending"]
        else "REJECT"
    )
    report = dict(
        status=status,
        commits=len(ops),
        phases=len(reference),
        width_rt=width_rt,
        priority=priority,
        reverse=reverse,
        changes=dict(changes),
        events=sum(hist),
        last_gt=max(times),
        span_gt=span,
        pending=result["pending"],
        warnings=result["warning_counts"],
        extra=dict(extras),
        wrong=dict(wrong),
        first=first,
        checkpoints_sha256=io.sha(observed),
        observed_rows=observed,
    )
    raw = dict(
        order=order,
        initial=[devices[p].initial for p in order],
        drives=[[gt, index[p], v] for gt, p, v in drives],
        phase_events=events,
        warnings=result["warnings"],
    )
    return report, raw


def _trace(path, raw, replay):
    with (
        path.open("rb" if replay else "xb") as file,
        gzip.GzipFile(
            filename="",
            fileobj=file,
            mode="rb" if replay else "wb",
            mtime=0,
            compresslevel=4,
        ) as f,
    ):
        encoded = json.dumps(raw, separators=(",", ":"), allow_nan=False).encode("ascii")
        if replay:
            require(f.read() == encoded, "changed raw array-level GT trace")
        else:
            f.write(encoded)


def campaign(folder, *, replay=False):
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    try:
        b = (
            retained_ring.restore(io.read(folder / "voxels.json"))
            if replay
            else retained_macro.build()
        )
        io.freeze(folder / "voxels.json", retained_ring.snapshot(b), replay)
        e = retained_lvs.Array(b)
        io.freeze(folder / "extraction.json", e.describe(), replay)
        proof = retained_proof.certify(e, folder / "proof", replay=replay)
        ops = workload()
        io.freeze(folder / "operations.json", ops, replay)
        groups = []
        for i, (reverse, priority) in enumerate(ORDERS):
            run, raw = exercise(e, ops, reverse=reverse, priority=priority)
            _trace(folder / f"order-{i}.json.gz", raw, replay)
            del raw
            io.freeze(folder / f"order-{i}.json", run, replay)
            del run["observed_rows"]
            groups.append(run)
            print(i, run["status"], run["events"], run["extra"], run["wrong"], flush=True)
        clean = (
            all(g["status"] == "PASS" for g in groups)
            and len({g["checkpoints_sha256"] for g in groups}) == 1
        )
        files = {
            p.relative_to(folder).as_posix(): digest(p)
            for p in sorted(folder.rglob("*"))
            if p.is_file() and p != folder / "summary.json"
        }
        result = dict(
            format="minechip/retained-array-diagnostic-1",
            scope="standalone-offline-only",
            status="MODEL_CANDIDATE" if clean else "REJECT",
            proof=proof,
            groups=groups,
            operations=len(ops),
            sha256=files,
        )
        return io.freeze(folder / "summary.json", result, replay)
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failure.json",
                dict(error=type(exc).__name__, message=io.public(exc)),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    report = campaign(args.folder, replay=args.replay)
    print(report["status"], report["operations"], report["proof"])


if __name__ == "__main__":
    main()
