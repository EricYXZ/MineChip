"""Archive the v10 single-ring pulse-width, delay and closure experiments.

Every input, attempted variant, event, instability and counterexample is
retained. A locally viable simulation is only a candidate for a routed
macro, never a certificate for a machine or a timing comparison.
"""

from __future__ import annotations

import argparse
import gzip
from itertools import product
import json
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import lab_io as io
from . import retained_ring as ring_model

WIDTHS = (4, 1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 16)
HOLDS = (-12, -8, -6, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 12)
PAIRS = tuple(product(range(16), repeat=2))
PROBE = ((0, 15), (15, 0), (15, 15), (0, 0), (15, 1), (1, 15), (7, 8), (8, 7), (8, 8))
ORDERS = tuple(product((False, True), (True, False)))


def _group(ring, width, emit, *, stage, pairs=PAIRS, mode="write", hold=None):
    """A complete group must finish even if a corner fails immediately."""
    row = dict(
        stage=stage,
        width_rt=width,
        delays=ring.delays(),
        mode=mode,
        hold_gt=hold,
        cases=0,
        wrong_windows=0,
        unstable=0,
        wrong_final=0,
        pending=0,
        warnings=0,
        transient_q=0,
        transient_loop=0,
        extra_q_edges=0,
        extra_loop_edges=0,
        order_dependence=0,
        examples={},
    )
    first = row["examples"]
    for old, data in pairs:
        outcomes = set()
        for reverse, priority in ORDERS:
            result = ring_model.trial(
                ring, old, data, width, reverse=reverse, priority=priority, mode=mode, hold_gt=hold
            )
            target = (
                old if mode in ("miss", "disabled") else 15 - data if mode == "repeat" else data
            )
            flags = {
                "wrong_windows": not result["gate_ok"],
                "unstable": not result["settled"],
                "wrong_final": any(v != target for v in result["final"]),
                "pending": bool(result["pending"]),
                "warnings": bool(result["warnings"]),
                "transient_q": bool(result["extra_q_edges"]),
                "transient_loop": bool(result["extra_loop_edges"]),
            }
            result.update(stage=stage)
            serial = emit(result)
            row["cases"] += 1
            for key, failed in flags.items():
                if failed:
                    row[key] += 1
                    first.setdefault(key, serial)
            row["extra_q_edges"] += result["extra_q_edges"]
            row["extra_loop_edges"] += result["extra_loop_edges"]
            outcomes.add(
                (
                    result["settled"],
                    result["gate_ok"],
                    tuple(result["final"]),
                    result["extra_q_edges"],
                    result["extra_loop_edges"],
                )
            )
        if len(outcomes) > 1:
            row["order_dependence"] += 1
            first.setdefault("order_dependence", serial - len(ORDERS) + 1)
    require(row["cases"] == len(pairs) * len(ORDERS), "incomplete event order coverage")
    row["local_stability"] = not row["unstable"] and not row["wrong_windows"]
    row["clean_q"] = row["local_stability"] and not row["transient_q"]
    return row


def sweep(ring, emit):
    """Establish a 4-RT control, test legal retunes, then sweep local hold."""
    groups = []

    def add(*args, **kwargs):
        row = _group(*args, emit=emit, **kwargs)
        groups.append(row)
        return row

    widths = [add(ring, w, stage="original") for w in WIDTHS]
    winners = [(r, ring) for r in widths if r["local_stability"]]
    retunes = () if ring.write_lead_rt else product(range(1, 5), repeat=2)
    for w, f in retunes:
        if (w, f) == ring.delays():
            continue
        altered = ring_model.retune(ring, w, f)
        for width in (4, 5, 6, 8):
            probe = add(altered, width, stage="retune_probe", pairs=PROBE)
            if not probe["local_stability"]:
                continue
            if not probe["clean_q"] and width > 4:
                continue
            complete = add(altered, width, stage="retune_complete")
            if complete["local_stability"]:
                winners.append((complete, altered))
    # Force the physical reference through disabled, alias and closure trials,
    # even if a legal retune dominates it or every nominal write failed.
    controls = [(ring, 4)]
    if winners:
        ordered = sorted(
            winners,
            key=lambda item: (
                not item[0]["clean_q"],
                item[0]["width_rt"],
                item[0]["extra_loop_edges"],
                item[0]["delays"],
            ),
        )
        for entry in (
            ordered[0],
            min(winners, key=lambda i: (i[0]["width_rt"], i[0]["extra_q_edges"])),
        ):
            row, candidate = entry
            if not any(
                c.delays() == candidate.delays() and w == row["width_rt"] for c, w in controls
            ):
                controls.append((candidate, row["width_rt"]))
    clearance = []
    for candidate, width in controls:
        other = [
            add(candidate, width, stage="control", mode=m) for m in ("disabled", "miss", "repeat")
        ]
        trials = [add(candidate, width, stage="closure", hold=dt) for dt in HOLDS]
        stable = [
            dt
            for dt in HOLDS
            if all(sample["local_stability"] for sample in trials if sample["hold_gt"] >= dt)
        ]
        nominal = next(
            r
            for r in groups
            if r["stage"] in ("original", "retune_complete")
            and r["delays"] == candidate.delays()
            and r["width_rt"] == width
        )
        required = [nominal, *other, *(r for r in trials if r["hold_gt"] >= 6)]
        controls_clean = all(r["local_stability"] for r in required)
        quiet_q = all(r["clean_q"] for r in required)
        clearance.append(
            dict(
                delays=candidate.delays(),
                width_rt=width,
                earliest_tested_stable_offset_gt=min(stable, default=None),
                stable_with_3rt_hold=controls_clean,
                clean_q_with_3rt_hold=quiet_q,
                status="MODEL_CANDIDATE" if quiet_q else "REJECT",
            )
        )
    return dict(
        format="minechip/retained-sweep-1",
        scope="isolated-ring-offline-only",
        reference_delays=ring.delays(),
        widths_rt=WIDTHS,
        local_hold_offsets_gt=HOLDS,
        earliest_reference_stable_rt=min(
            (r["width_rt"] for r in widths if r["local_stability"]), default=None
        ),
        cases=sum(g["cases"] for g in groups),
        groups=groups,
        clearance=clearance,
    )


def _line(observation):
    return json.dumps(observation, separators=(",", ":"), allow_nan=False).encode("utf8") + b"\n"


def _run(ring, path, replay):
    # mtime=0 and a blank gzip filename make a new local run independently
    # reproducible. Replay compares uncompressed events one line at a time.
    with (
        path.open("rb" if replay else "xb") as file,
        gzip.GzipFile(
            filename="",
            mode="rb" if replay else "wb",
            fileobj=file,
            mtime=0,
            compresslevel=4,
        ) as stream,
    ):
        count = 0

        def emit(row):
            nonlocal count
            count += 1
            raw = _line(row)
            if replay:
                require(stream.readline() == raw, f"changed retained trace record {count}")
            else:
                stream.write(raw)
            return count

        result = sweep(ring, emit)
        require(count == result["cases"], "missing retained trial")
        if replay:
            require(not stream.read(1), "unexpected trailing retained trial")
        return result


def campaign(folder, *, row=0, lane=0, aperture=False, replay=False):
    """Seal the exact input voxels, extracted cut, traces and decisions."""
    folder = Path(folder)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    sources = folder / "voxels.json"
    path = folder / "raw.jsonl.gz"
    try:
        if replay:
            board = ring_model.restore(io.read(sources))
            config = io.read(folder / "request.json")
            row, lane = config["cell"]
            aperture = config["variant"] == "aperture"
        elif aperture:
            from . import retained_edge

            board = retained_edge.build()
            row, lane = 1, 0
        else:
            from . import memory

            board = memory.build(16, 32, 1, variant=10)
        shape = (4, 1, 0) if aperture else (32, 16, 1)
        request = dict(
            format="minechip/retained-request-1",
            cell=[row, lane],
            width=shape[0],
            depth=shape[1],
            reads=shape[2],
            variant="aperture" if aperture else 10,
        )
        io.freeze(folder / "request.json", request, replay)
        require(
            (board.width, board.depth, board.reads) == shape, "unexpected retained reference shape"
        )
        io.freeze(sources, ring_model.snapshot(board), replay)
        if aperture:
            from . import retained_edge

            ring = retained_edge.extract(board)
        else:
            ring = ring_model.extract(board, row, lane)
        require(ring.key == (row, lane), "wrong archived retention cell")
        io.freeze(folder / "cut.json", ring.describe(), replay)
        summary = _run(ring, path, replay)
        summary["sha256"] = {
            f: digest(folder / f)
            for f in ("request.json", "voxels.json", "cut.json", "raw.jsonl.gz")
        }
        return io.freeze(folder / "summary.json", summary, replay)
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
    parser.add_argument("--row", type=int, default=0)
    parser.add_argument("--lane", type=int, default=0)
    parser.add_argument("--aperture", action="store_true")
    parser.add_argument("--replay", action="store_true")
    args = parser.parse_args()
    summary = campaign(
        args.folder, row=args.row, lane=args.lane, aperture=args.aperture, replay=args.replay
    )
    print(summary["cases"], summary["clearance"])


if __name__ == "__main__":
    main()
