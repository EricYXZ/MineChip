"""Full transactions from contiguous raw GTs, preserving all groups in both orders."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from pathlib import Path

from tools.weave3_micro.meter import digest, require

from . import array_qualification_file as native, byte_lab_meter as original
from . import byte_lab_vectors as v, lab, lab_io as io

MAX_GROUPS_PER_ORDER = 12


def prepare(pair, phases):
    if pair[0].depth == 31:
        return native.timing(pair, phases)
    require(len(phases) == len(v.timed()) and phases == v.timed(), "different byte timing")
    fixtures = [replace(b.fixture, vectors=[p.pins for p in phases]) for b in pair]
    return lab._prepare(
        fixtures,
        v.PREFIX,
        0,
        [b.probes for b in pair],
        [b.timed_probes(phases) for b in pair],
        native.RAW_LIMIT,
    )


def _pairs(rows):
    pairs = []
    for i in (0, 2):
        a, b = sorted(rows[i : i + 2], key=lambda r: r["board"])
        pairs.append(
            dict(
                hz_gain=b["hz"] / a["hz"] - 1,
                read_no_slower=b["setup_to_lamp_rt"] <= a["setup_to_lamp_rt"],
                write_no_slower=b["rise_to_lamp_rt"] <= a["rise_to_lamp_rt"],
                faster_end_to_end=b["first_drive_to_lamp_rt"] < a["first_drive_to_lamp_rt"],
            )
        )
    return pairs


def summarize(ledger, groups, transactions):
    good = [g for g in groups if g["valid"]]
    require(
        [g["order"] for g in good] == ["ABBA", "BAAB"]
        and all(max(g["jitter"].values()) <= 0.10 for g in good),
        "absent, reordered or unstable crossover",
    )
    totals = {}
    for side in "AB":
        rows = [r for g in good for r in g["runs"] if r["board"] == side]
        n, ns = sum(r["transactions"] for r in rows), sum(r["elapsed_ns"] for r in rows)
        require(
            len(rows) == 4 and n == 4 * transactions and ns > 0, "incomplete operation exposure"
        )
        totals[side] = dict(
            transactions=n,
            elapsed_ns=ns,
            hz=n * 1e9 / ns,
            calls_per_transaction=sum(r["calls"] for r in rows) / n,
            max_transaction_gt=max(r["max_transaction_gt"] for r in rows),
            worst_jitter=max(g["jitter"][side] for g in good),
            first_drive_to_lamp_rt=max(r["first_drive_to_lamp_rt"] for r in rows),
            setup_to_lamp_rt=max(r["setup_to_lamp_rt"] for r in rows),
            rise_to_lamp_rt=max(r["rise_to_lamp_rt"] for r in rows),
            maximum_peak_calls_per_gt=ledger["metrics"][side]["peak_neighbors_per_gt"],
            gt_per_s=ledger["metrics"][side]["gt_per_s"],
        )
    pairs = [p for group in good for p in group["pairs"]]
    gain = totals["B"]["hz"] / totals["A"]["hz"] - 1
    gates = dict(
        **ledger["gates"],
        positive_pairs=all(p["hz_gain"] > 0 for p in pairs),
        gain_above_jitter=gain > max(t["worst_jitter"] for t in totals.values()),
        read_no_slower=all(p["read_no_slower"] for p in pairs),
        write_no_slower=all(p["write_no_slower"] for p in pairs),
        faster_end_to_end=all(p["faster_end_to_end"] for p in pairs),
    )
    return dict(
        status="PASS" if all(gates.values()) else "REDESIGN",
        scored=True,
        metrics=totals,
        hz_gain=gain,
        gates=gates,
        first_utc=ledger["first_utc"],
        last_utc=ledger["last_utc"],
    )


def _records(path):
    return {
        p.relative_to(path).as_posix(): digest(p)
        for p in sorted(path.rglob("*"))
        if p.is_file() and p != path / "failed.json"
    }


def run(path, pair, phases, selection, closures, latest, *, replay=False):
    path = Path(path)
    if not replay:
        path.mkdir(exist_ok=False)
    prepared, trials = prepare(pair, phases)
    prepared.update(
        selection_sha256=selection, cold_receipts=closures, attempts_per_order=MAX_GROUPS_PER_ORDER
    )
    header = io.freeze(path / "header.json", prepared, replay)
    groups, original_groups, seen, end = [], [], set(), latest
    receipt = dict(
        format="minechip/qualified-array-timing-1",
        header_sha256=digest(path / "header.json"),
        scored=False,
        status="DEFER",
        admission="DEFER",
        groups=groups,
    )
    trials_seen = set()
    stop = False
    for order in lab.ORDERS:
        for n in range(1, MAX_GROUPS_PER_ORDER + 1):
            folder = path / f"{order}-{n:03d}"
            if not replay:
                folder.mkdir()
            trials_seen.add(folder.name)
            failed = folder / "failed.json"
            if replay and failed.exists():
                previous = io.read(failed)
                require(previous["files"] == _records(folder), "failed timing evidence changed")
                receipt.update(failure=previous, status="FAILED")
                stop = True
                break
            try:
                item = lab._attempt(folder, trials, order, v.PREFIX, 0, replay)
                durations = []
                for i, row in enumerate(item["runs"]):
                    require(
                        row["take"] not in seen and end < datetime.fromisoformat(row["start_utc"]),
                        "timing overlaps a cold or previous timed take",
                    )
                    seen.add(row["take"])
                    end = datetime.fromisoformat(row["end_utc"])
                    r = original.transaction(folder / f"{i}{row['board']}", row, phases)
                    if pair[0].depth == 31:
                        require(
                            row["ticks"] == native.PHASES * native.SPAN
                            and row["probes"] == 992
                            and r["max_transaction_gt"] == 2 * native.SPAN,
                            "shortened fixed timing or changed exposure",
                        )
                    durations.append(r)
                groups.append(
                    dict(
                        id=item["id"],
                        valid=item["valid"],
                        order=order,
                        jitter=item["jitter"],
                        runs=durations,
                        pairs=_pairs(durations),
                        raw_receipt_sha256=digest(folder / "result.json"),
                    )
                )
                original_groups.append(item)
            except Exception as exc:
                if replay:
                    raise
                failure = io.freeze(
                    failed,
                    dict(
                        kind=type(exc).__name__,
                        reason=io.public(exc),
                        files=_records(folder),
                        group=folder.name,
                    ),
                    False,
                )
                receipt.update(failure=failure, status="FAILED")
                stop = True
                break
            # Host noise alone can be retried. Electrical failures from even
            # a noisy take are terminal and remain visible to the replayer.
            if not item["gates"]["no_extra_edges"]:
                receipt.update(
                    status="REJECT", reason="extra or non-aperture electrical transition"
                )
                stop = True
                break
            if item["valid"]:
                break
        else:
            receipt.update(reason="exhausted noisy order", missing=order)
            stop = True
        if stop:
            break
    require(
        {d.name for d in path.iterdir() if d.is_dir()} == trials_seen,
        "missing, unreported or repeated crossover attempt",
    )
    if not stop:
        ledger = lab.aggregate(header, original_groups)
        io.freeze(path / "phase-ledger.json", ledger, replay)
        receipt.update(
            summarize(ledger, groups, header["cycles"] // 2),
            phase_ledger_sha256=digest(path / "phase-ledger.json"),
        )
    return io.freeze(path / "result.json", receipt, replay)
