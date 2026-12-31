"""Offline rehearsal of the native-file monitor on signed Network device events.

This consumes compressed device changes, not VM samples. The synthesized
probe frames never enter the Java evidence directory. They have no timings
or neighbor counts and cannot produce a hardware receipt.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
from pathlib import Path
from struct import Struct

from rededa.verify import levels, preview
from tools.weave3_micro.meter import digest, require

from . import byte_lab_trace as delta, byte_rf_observe as obs, byte_rf_observe_trace as trace
from . import lab_io as io
from .byte_rf_observe_board import HALF_GT

EVENT = Struct("<IIB")


def _devices(board):
    if board.side == "A":
        e = board.extractor
        seed = levels.settled(e, {}, {})
        levels.passive_levels(e, seed)
        return preview.devices_for(e, seed)
    core = board.bank.devices((0,) * board.depth)
    require(core.pop(board.clocked.pulse).kind == "source", "unbound physical clock")
    return core | board.control


def _events(path, devices, profile):
    order = sorted(devices)
    require(
        io.sha(order) == profile["index_sha256"] and digest(path) == profile["trace_sha256"],
        "wrong physical device stream",
    )
    last = 0
    counts = Counter()
    with gzip.open(path, "rb") as src:
        while raw := src.read(EVENT.size * 65536):
            require(len(raw) % EVENT.size == 0, "truncated physical transition")
            for gt, i, value in EVENT.iter_unpack(raw):
                require(
                    last <= gt
                    and 0 < gt <= (2 * profile["operations"] + 1) * HALF_GT
                    and i < len(order)
                    and value < 16,
                    "invalid transition",
                )
                last = gt
                p = order[i]
                counts[devices[p].kind] += 1
                yield gt + HALF_GT + 1, p, value
    require(counts == Counter(profile["transitions"]), "missing physical changes")


def _frames(reader, devices, events):
    """Emit one delta per physical GT, including all empty and parked intervals."""
    board = reader.board
    table = dict(board.devices)
    cmps = set(board.comparators)
    live = {p: d.initial for p, d in devices.items()}
    by_lock = defaultdict(list)
    for q, gate in board.lock_drivers.items():
        by_lock[gate].append(q)

    def value(p):
        bit = int(bool(live[p]))
        if p in board.lock_drivers:
            bit += 2 * int(bool(live[board.lock_drivers[p]]))
        return table[p][bit]

    def probe(p):
        return live[p] if p in cmps else delta._flags(value(p))

    initial = " ".join(f"{j}={probe(p):x}" for j, p in enumerate(reader.probes))
    yield dict(gt="1", vector="-1", delta=initial, calls="0 0")
    event = next(events, None)
    for tick in range(2, 2 + len(reader.phases) * HALF_GT):
        changed = {}
        while event and event[0] == tick:
            _, site, level = event
            require(level != live[site], "redundant transition in raw source")
            affected = [
                p for p in (site, *by_lock.get(site, ())) if p in reader.ids or p in reader.guarded
            ]
            old = {}
            for p in affected:
                if p in reader.ids:
                    changed.setdefault(p, probe(p))
                old[p] = value(p)
            live[site] = level
            for p, before in old.items():
                after = value(p)
                if before != after:
                    reader.note(p, tick, before, after)
            event = next(events, None)
        edits = " ".join(
            f"{reader.ids[p]}={probe(p):x}"
            for p in sorted(changed, key=reader.ids.get)
            if probe(p) != changed[p]
        )
        yield dict(gt=str(tick), vector=str((tick - 2) // HALF_GT), delta=edits, calls="0 0")
    require(event is None, "device stream extends outside observation")


def exercise(root, board, phases, reverse):
    pair = root / "inputs" / "pair"
    signed = io.read(pair / "result.json")["profiles"][int(reverse)]
    binary = board.side == "A"
    profile = signed["binary" if binary else "extended_voltage"]
    raw = pair / f"{'control' if binary else 'voltage'}-{int(reverse)}.bin.gz"
    require(profile["reverse"] is reverse, "wrong tie-breaking order")
    devices = _devices(board)
    reader = trace.Tracker(root, board, phases)
    reader.deltas = _frames(reader, devices, _events(raw, devices, profile))
    reader.clock = (
        dict(gt=t, segment=(t - 2) // HALF_GT, neighbor_calls=0)
        for t in range(2, 2 + len(phases) * HALF_GT)
    )
    for i, phase in enumerate(phases):
        image, expected = board.image(phase)
        for p in board.locks:
            expected[p] = delta._flags(image[p]) & 15
        if not i:
            reader.start(image, 1, expected)
        timing = dict(start_tick=i * HALF_GT + 2, sample_tick=(i + 1) * HALF_GT + 1)
        reader.sample(i, timing, *phase.pins, image, expected)
    result = reader.result(0)
    require(
        result["status"] == ("REJECT" if binary else "OBSERVED")
        and result["extra"].get("output", 0) == profile.get("extra_driver_edges", 0),
        "monitor lost a raw driver counterexample or discovered another hazard",
    )
    return dict(
        order="reverse" if reverse else "forward",
        hardware=False,
        scored=False,
        source=digest(raw),
        monitor=result,
    )


def run(folder, root, *, replay=False):
    folder, root = Path(folder), Path(root)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    io.freeze(root / "plan.json", obs._manifest(root), True)
    rows = []
    try:
        for side in ("B", "A"):
            board, phases, *_ = obs._setup(root, side, replay=True)
            for reverse in (False, True):
                record = exercise(root, board, phases, reverse)
                path = folder / f"{side}-{int(reverse)}.json"
                io.freeze(path, record, replay)
                rows.append(dict(side=side, reverse=reverse, digest=digest(path)))
                m = record["monitor"]
                print(side, reverse, m["status"], m["extra"], m["frames"], flush=True)
        return io.freeze(
            folder / "result.json",
            dict(
                format="minechip/offline-file-monitor-1",
                hardware=False,
                scored=False,
                admission="DEFER",
                plan_sha256=digest(root / "plan.json"),
                profiles=rows,
            ),
            replay,
        )
    except Exception as exc:
        if not replay:
            io.freeze(
                folder / "failed.json",
                dict(
                    hardware=False,
                    scored=False,
                    kind=type(exc).__name__,
                    reason=io.public(exc),
                    completed=rows,
                ),
                False,
            )
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["run", "replay"])
    parser.add_argument("folder", type=Path)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    run(args.folder, args.root, replay=args.action == "replay")


if __name__ == "__main__":
    main()
