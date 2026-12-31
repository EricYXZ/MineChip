"""Hybrid stage gate. Initial install, three independent cold reloads, then fresh ABBA and BAAB.

Use cold() with an expected-image callback. Use run() with two identically
stimulated fixtures; A is the Weave 3 control. All live results are computed by
the same functions as offline replay. A clean negative group is never retried.
"""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from pathlib import Path
import re

from tools.weave3_micro.meter import digest, require, save
from tools.weave3_micro.model import check_pair

from . import lab_io as io, meter
from .cold import cold

__all__ = ["cold", "run"]
ORDERS = ("ABBA", "BAAB")
REPEATABLE = (
    "ticks",
    "neighbor_calls",
    "output_edges",
    "extra_edge_pairs",
    "peak_per_gt",
    "outside_capture_edges",
    "capture_delay_rt",
    "end_to_end_delay_rt",
)


def _pairs(values):
    a, b = (values[k] for k in "AB") if isinstance(values, dict) else values
    return a, b


def _trial(board, probes, expected, config, capture):
    require(not board.watches, "extra timed watches change instrumentation cost")
    pins = [tuple(p) for p in probes]
    words = [expected(*v) for v in board.vectors] if callable(expected) else list(expected)
    require(
        pins
        and len(words) == len(board.vectors)
        and all(
            isinstance(w, str) and len(w) == len(pins) and re.fullmatch("[a-f0-9]+", w)
            for w in words
        ),
        "missing or malformed expected probe values",
    )
    previous = "0" * len(board.outputs)
    for i, (_, lamps) in enumerate(board.vectors):
        require(i % board.group == capture or previous == lamps, "unclocked expected output")
        previous = lamps
    sources = io.source(board, pins)
    spec = dict(
        **io.identity(board),
        probes=pins,
        probes_sha256=io.sha(words),
        program_sha256=io.sha(sources),
        config=config,
    )
    return spec, (board, sources, config, pins, words)


def _prepare(pair, warmup, capture, probes, expected, limit):
    a, b = pair
    require(
        type(warmup) is int and warmup > 0 and type(capture) is int and 0 <= capture < a.group,
        "missing warmup or invalid capture",
    )
    total = len(a.vectors) // a.group
    check_pair(pair, total)
    require(total > warmup + 1, "need measured cycles plus one sentinel")
    require(probes is not None and expected is not None, "both boards require probe witnesses")
    specs, trials = {}, {}
    for label, board, pins, words in zip("AB", pair, _pairs(probes), _pairs(expected), strict=True):
        specs[label], trials[label] = _trial(
            board, pins, words, io.settings(board, False, limit), capture
        )
    require(len(specs["A"]["probes"]) == len(specs["B"]["probes"]), "unequal probes")
    header = dict(
        format="minechip/hybrid-abba-1",
        base=io.BASE,
        game="Java 26.4",
        boards=specs,
        capture=capture,
        warmup=warmup,
        cycles=total - warmup - 1,
        vectors_sha256=io.sha(a.vectors),
        orders=list(ORDERS),
        max_jitter="1/10",
    )
    return header, trials


def group(order, rows):
    require(
        order in ORDERS
        and len(rows) == 4
        and "".join(r["board"] for r in rows) == order
        and len({r["take"] for r in rows}) == 4,
        "wrong pairing or reused JVM",
    )
    require(
        len({(r["cycles"], r["warmup"], r["probes"]) for r in rows}) == 1, "unequal timed workload"
    )
    jitter, stable, repeatable = {}, True, True
    for label in "AB":
        a, b = (r for r in rows if r["board"] == label)
        low, high = sorted((a["elapsed_ns"], b["elapsed_ns"]))
        require(low > 0, "invalid measured duration")
        diff = Fraction(high - low, low)
        jitter[label] = float(diff)
        stable &= diff <= Fraction(1, 10)
        repeatable &= all(a[key] == b[key] for key in REPEATABLE)
    valid = stable and all(r["clean"] for r in rows)
    adjacent, capture_ok, full_ok = [], True, True
    for pair in (rows[:2], rows[2:]):
        a, b = sorted(pair, key=lambda row: row["board"])
        adjacent.append(a["elapsed_ns"] / b["elapsed_ns"] - 1)
        capture_ok &= b["capture_delay_rt"] <= a["capture_delay_rt"]
        full_ok &= b["end_to_end_delay_rt"] < a["end_to_end_delay_rt"]
    calls = {k: sum(r["neighbor_calls"] for r in rows if r["board"] == k) for k in "AB"}
    gates = dict(
        clean_stable=valid,
        repeatable=repeatable,
        hz_wins=min(adjacent) > 0,
        no_extra_edges=all(
            not r["all_extra_edge_pairs"] and not r["all_outside_capture_edges"] for r in rows
        ),
        capture_no_slower=capture_ok,
        transaction_faster=full_ok,
        calls=calls["B"] < calls["A"],
    )
    return dict(
        order=order,
        valid=valid,
        passed=all(gates.values()),
        gates=gates,
        jitter=jitter,
        adjacent_hz_gains=adjacent,
        runs=rows,
    )


def aggregate(header, groups):
    valid = [g for g in groups if g["valid"]]
    require([g["order"] for g in valid] == list(ORDERS), "both valid orders required")
    all_rows = [r for g in groups for r in g["runs"]]
    require(len({r["take"] for r in all_rows}) == len(all_rows), "reused JVM across groups")
    require(
        all(
            datetime.fromisoformat(a["end_utc"]) < datetime.fromisoformat(b["start_utc"])
            for a, b in zip(all_rows, all_rows[1:])
        ),
        "reordered or overlapping launches",
    )
    metrics = {}
    for label, meta in header["boards"].items():
        rows = [r for g in valid for r in g["runs"] if r["board"] == label]
        require(
            len(rows) == 4
            and all(
                r["cycles"] == header["cycles"] and r["warmup"] == header["warmup"] for r in rows
            ),
            "partial exposure",
        )

        def total(key):
            return sum(r[key] for r in rows)

        def worst(key):
            return max(r[key] for r in rows)

        def phases(key):
            return [sum(r[key][i] for r in rows) / n for i in range(meta["group"])]

        n, ns = total("cycles"), total("elapsed_ns")
        metrics[label] = dict(
            blocks=meta["blocks"],
            chunks=meta["chunks"],
            cycles=n,
            elapsed_ns=ns,
            hz=n * 1e9 / ns,
            gt_per_s=total("ticks") * 1e9 / ns,
            gt_per_cycle=total("ticks") / n,
            capture_rt=worst("capture_delay_rt"),
            end_to_end_rt=worst("end_to_end_delay_rt"),
            calls_per_cycle=total("neighbor_calls") / n,
            peak_per_gt=worst("peak_per_gt"),
            peak_neighbors_per_gt=worst("peak_neighbors_per_gt"),
            extra_edge_pairs=total("extra_edge_pairs"),
            outside_capture_edges=total("outside_capture_edges"),
            phase_gt_per_transaction=phases("phase_ticks"),
            phase_calls_per_transaction=phases("phase_calls"),
            worst_jitter=max(g["jitter"][label] for g in valid),
        )
    a, b = metrics["A"], metrics["B"]
    gains = [x for g in valid for x in g["adjacent_hz_gains"]]
    gates = dict(
        fewer_blocks=b["blocks"] < a["blocks"],
        **{name: all(g["gates"][name] for g in valid) for name in valid[0]["gates"]},
    )
    return dict(
        base=io.BASE,
        game="Java 26.4",
        groups=groups,
        metrics=metrics,
        gates=gates,
        adjacent_hz_gains=gains,
        hz_gain=b["hz"] / a["hz"] - 1,
        calls_gain=b["calls_per_cycle"] / a["calls_per_cycle"] - 1,
        micro_pass=all(gates.values()),
        first_utc=all_rows[0]["start_utc"],
        last_utc=all_rows[-1]["end_utc"],
    )


def _attempt(path, trials, order, warmup, capture, replay):
    rows = []
    for i, label in enumerate(order):
        dest = path / f"{i}{label}"
        tag = f"{path.name}_{i}{label}"
        board, sources, config, pins, words = trials[label]
        if not replay:
            io.capture(dest, board, tag, sources[1], config)
        run = io.validate(dest, board, tag, sources, config, board.geometry["chunks"])
        result = meter.audit(dest, board, config, run["chunks"], capture, warmup, pins, words)
        row = dict(board=label, **run, **result)
        rows.append(row)
        print(
            f"{run['take']} | {row['hz']:.6f} Hz {row['gt_per_s']:.2f} GT/s "
            f"{row['calls_per_cycle']:.2f} calls/op {row['end_to_end_delay_rt']} RT "
            f"| clean={run['clean']}",
            flush=True,
        )
    require(
        {p.name for p in path.iterdir() if p.is_dir()} == {f"{i}{k}" for i, k in enumerate(order)},
        "unrecorded trial",
    )
    result = group(order, rows)
    result["id"] = path.name
    print(
        f"{path.name} valid={result['valid']} jitter={result['jitter']} gates={result['gates']}",
        flush=True,
    )
    return io.freeze(path / "result.json", result, replay)


def run(
    folder,
    pair,
    warmup,
    *,
    capture=1,
    probes=None,
    expected=None,
    replay=False,
    attempts=12,
    limit=io.DEFAULT_LIMIT,
):
    """Generate one immutable campaign, or fully verify one offline.

    Pair inputs are Fixture instances with warmup + scored + one sentinel
    transactions. Provide probes=(a_points,b_points). The corresponding
    expected=(a,b) each supply either a sequence of lowercase hex strings, or
    a function of (drive, expected_lamps) returning such a string per phase.
    An interrupted campaign is never completed by appending selected takes.
    """
    require(type(attempts) is int and 1 <= attempts <= 999, "attempt budget")
    folder = Path(folder)
    header, trials = _prepare(pair, warmup, capture, probes, expected, limit)
    if not replay:
        folder.mkdir(parents=True, exist_ok=False)
    header = io.freeze(folder / "header.json", header, replay)
    groups = []
    for order in ORDERS:
        for attempt in range(1, attempts + 1):
            path = folder / f"{order}-{attempt:03d}"
            if not replay:
                path.mkdir()
            try:
                item = _attempt(path, trials, order, warmup, capture, replay)
            except Exception as exc:
                if not replay:
                    files = {
                        p.relative_to(path).as_posix(): digest(p)
                        for p in sorted(path.rglob("*"))
                        if p.is_file()
                    }
                    save(
                        path / "failed.json",
                        dict(kind=type(exc).__name__, reason=io.public(exc), files=files),
                    )
                raise
            groups.append(item)
            if item["valid"]:
                break
        else:
            raise ValueError(f"no complete clean {order} within the declared retry budget")
    require(
        {p.name for p in folder.iterdir() if p.is_dir()} == {g["id"] for g in groups},
        "unreported or missing group",
    )
    result = aggregate(header, groups)
    result["header_sha256"] = digest(folder / "header.json")
    result = io.freeze(folder / "result.json", result, replay)
    print("Scored", result["metrics"], "micro_pass", result["micro_pass"], flush=True)
    return result
