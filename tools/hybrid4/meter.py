"""Use complete drive-to-drive server timestamps and watch coordinates, never nominal clocks."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import re

from rededa.export import anvil
from tools.weave3_micro import meter as raw
from tools.weave3_micro.meter import require

from .lab_io import read
from .cold_wall import WallAudit


@lru_cache(maxsize=16384)
def normal(state):
    kind, attrs = anvil._parse(state)
    return anvil._state(kind, attrs)


def check_image(actual, expected, label):
    if actual != expected:
        for q in sorted(actual.keys() | expected.keys()):
            got, want = actual.get(q, "air"), expected.get(q, "air")
            if got != want:
                raise ValueError(f"{label} at {q}: {got} instead of {want}")
        raise ValueError(f"unexpected explicit air in {label}")


def parse(line):
    hit = raw._READBACK.fullmatch(line)
    require(hit, "malformed Java state")
    return tuple(map(int, hit.groups()[:3])), normal(hit[4] + (hit[5] or ""))


def image_readback(path, board, expected):
    now = {}
    for line in (path / "readback.txt").read_text(encoding="ascii").splitlines():
        p, state = parse(line)
        require(p in board.blocks and p not in now, "repeated or foreign readback")
        now[p] = state
    check_image(now, expected, "final Java readback")


def _timing(path, board, config, first, stop, initial):
    require(
        initial["status"] == "PASS"
        and initial["inputs"] == "0" * len(board.inputs)
        and int(initial["pending_ticks"]) == 0
        and int(initial["settled_gt"]) >= config["minTicks"]
        and int(initial["quiet_gt"]) >= config["quietTicks"],
        "unsettled startup",
    )
    timing = list(raw._csv(path / "timing.csv"))
    activity = list(raw._csv(path / "activity.csv"))
    last = int(initial["tick"])
    phase_ticks = [0] * board.group
    phase_calls = [0] * board.group
    for i, ((drive, _), t, a, s) in enumerate(
        zip(board.vectors, timing, activity, raw._csv(path / "states.csv"), strict=True)
    ):
        elapsed = int(t["elapsed_gt"])
        require(
            t["status"] == s["status"] == "PASS"
            and s["inputs"] == drive
            and int(t["vector"]) == int(a["vector"]) == int(s["vector"]) == i
            and int(t["start_tick"]) == last + 1
            and int(s["tick"]) == int(t["sample_tick"]) == last + 1 + elapsed
            and config["minTicks"] <= elapsed <= config["maxTicks"]
            and config["quietTicks"] <= int(t["quiet_gt"]) <= elapsed
            and int(t["pending_ticks"]) == 0
            and int(t["changes"]) == int(a["changes"]),
            f"bad phase timing at {i}",
        )
        last = int(t["sample_tick"])
        if first <= i < stop:
            phase_ticks[i % board.group] += elapsed + 1
            phase_calls[i % board.group] += int(a["neighbor_calls"])
    require(
        last == read(path / "status.json")["tick"]
        and last - int(initial["tick"]) <= config["vectorSprintLimit"],
        "incomplete run or vector trace over budget",
    )
    return timing, activity, phase_ticks, phase_calls


def counters(path, timing, activity, chunks, first, stop, changes=None):
    """Verify every GT against the matching vector and activity counters, including unscored GTs."""
    rows = raw._csv(path / "wallclock.csv")
    last_ns = -1
    start_ns = end_ns = None
    total = peak_changes = peak_calls = 0
    for i, (t, a) in enumerate(zip(timing, activity, strict=True)):
        writes = calls = peak = 0
        for gt in range(int(t["start_tick"]), int(t["sample_tick"]) + 1):
            row = next(rows, None)
            require(
                row
                and row["mode"] == "vectors"
                and int(row["segment"]) == i
                and int(row["gt"]) == gt
                and int(row["start_ns"]) > last_ns
                and int(row["tick_ns"]) >= 0
                and int(row["chunks"]) == chunks,
                f"missing or reordered GT {gt}",
            )
            last_ns = int(row["start_ns"])
            count, neighbors = int(row["changes"]), int(row["neighbor_calls"])
            require(
                count >= 0 and neighbors >= 0 and (changes is None or count == changes[gt]),
                f"invalid per-GT activity at {gt}",
            )
            writes += count
            peak = max(peak, count)
            calls += neighbors
            if first <= i < stop:
                if start_ns is None:
                    start_ns = last_ns
                total += neighbors
                peak_changes = max(peak_changes, count)
                peak_calls = max(peak_calls, neighbors)
            elif i == stop and end_ns is None:
                end_ns = last_ns
        require(
            (writes, peak, calls)
            == tuple(int(a[k]) for k in ("changes", "max_changes_per_gt", "neighbor_calls")),
            f"activity mismatch at {i}",
        )
    require(next(rows, None) is None, "extra telemetry after final hold")
    result = dict(neighbor_calls=total, peak_per_gt=peak_changes, peak_neighbors_per_gt=peak_calls)
    if stop < len(timing):
        require(start_ns is not None and end_ns and end_ns > start_ns, "incomplete wall clock")
        result["elapsed_ns"] = end_ns - start_ns
    return result


def _events(
    path,
    board,
    timing,
    initial,
    capture,
    first,
    stop,
    chunks,
    probes,
    expected,
    *,
    reload=False,
    air=(),
    snapshot=None,
    blind=False,
    tracker=None,
):
    cold = snapshot is not None
    full = list(dict.fromkeys([*board.outputs, *board.watches, *air]))
    samples = raw._csv(path / "samples.csv")
    counts = [0] * len(board.outputs)
    current = list(initial["observed"])
    require(len(current) == len(counts) and set(current) <= set("01"), "invalid initial lamps")
    if cold or (blind and reload):
        require(initial["observed"] == board.vectors[0][1], "lost output state on cold startup")
    else:
        require(not any(v == "1" for v in current), "charged measurement launch")
    changes = Counter() if cold else None
    wall = WallAudit(board) if cold else None
    now = snapshot(0)[0].copy() if reload and cold else {}
    begin = ready = installed = complete = seen = done = 0
    active = last = -1
    outside = extra = all_extra = all_outside = edges = 0
    phase_delay = full_delay = -1
    waits, settled = [], []
    coverage = [set() for _ in probes]
    for row in raw._csv(path / "events.csv"):
        kind, detail = row["kind"], row["detail"]
        i, tick = int(row["vector"]), int(row["tick"])
        require(last <= tick and not complete, "reordered events or writes after completion")
        last = tick
        if kind == "READY":
            require(
                i == -1 and detail == f"{chunks} chunks at BLOCK_TICKING" and not ready,
                "incomplete ticking area",
            )
            ready = 1
        elif kind == "INSTALL":
            span = re.fullmatch(r"from (\d+) to (\d+)", detail)
            require(
                i == -1
                and ready
                and not reload
                and span
                and int(span[1]) == installed
                and int(span[2]) > installed,
                "unexpected or repeated placement",
            )
            installed = int(span[2])
        elif kind == "WAIT":
            require(i == -1 and active == -1, "startup barrier crossed the workload")
            waits.append(detail)
        elif kind == "SETTLED":
            require(
                i == -1 and active == -1 and len(settled) < len(waits), "unpaired startup settle"
            )
            settled.append(detail)
        elif kind == "DRIVE":
            require(
                i == active + 1 == done < len(timing)
                and ready
                and tick == int(timing[i]["start_tick"])
                and detail == board.vectors[i][0],
                "missing, reordered or substituted drive",
            )
            if i == 0 and cold:
                if tracker is None or not tracker.standalone:
                    check_image(now, snapshot(0)[0], "startup physical image")
                if tracker is not None:
                    tracker.start(
                        now, int(initial["tick"]), None if tracker.standalone else snapshot(0)[1]
                    )
            if not i % board.group:
                begin = tick
            active, seen = i, 0
        elif kind.startswith("W") and kind[1:].isdigit():
            j = int(kind[1:])
            p, state = parse(detail)
            require(
                0 <= j < len(full) and p == full[j] and i == active and max(i, 0) == done,
                "watch detached from physical coordinate",
            )
            require(not reload or i >= 0, "spontaneous material change during cold start")
            if cold:
                if i >= 0 and p in wall.fields:
                    wall.note(p, tick, now[p], state)
                if i >= 0 and tracker is not None:
                    tracker.note(p, tick, now.get(p, "air"), state)
                if state == "air":
                    now.pop(p, None)
                else:
                    now[p] = state
            if i < 0:
                continue
            require(
                int(timing[i]["start_tick"]) <= tick <= int(timing[i]["sample_tick"]),
                "edge outside vector",
            )
            if cold:
                changes[tick] += 1
                seen += 1
            if j >= len(counts):
                continue
            block, props = anvil._parse(state)
            require(block == "redstone_lamp", "output watch is not a lamp")
            bit = str(int(props["lit"] == "true"))
            if current[j] == bit:
                continue
            current[j] = bit
            bad = int(i % board.group != capture)
            glitch = int(board.vectors[i][1][j] != bit)
            all_outside += bad
            all_extra += glitch
            if first <= i < stop:
                edges += 1
                extra += glitch
                outside += bad
                counts[j] += 1
                corrected = tick - (4 if bit == "0" else 0)
                phase_delay = max(phase_delay, corrected - int(timing[i]["start_tick"]))
                full_delay = max(full_delay, corrected - begin)
        elif kind == "SAMPLE":
            require(
                i == active == done >= 0
                and tick == int(timing[i]["sample_tick"])
                and detail
                == f"PASS elapsed={timing[i]['elapsed_gt']} quiet={timing[i]['quiet_gt']}",
                "missing or reordered sample event",
            )
            drive, lights = board.vectors[i]
            sample = next(samples, None)
            require(
                sample
                and sample["status"] == "PASS"
                and sample["inputs"] == drive
                and int(sample["tick"]) == tick
                and sample["expected"] == ("" if blind else lights)
                and sample["observed"] == lights == "".join(current),
                f"missing or changed sample or lamp edge at phase {i}",
            )
            if cold:
                require(seen == int(timing[i]["changes"]), f"missing material event at phase {i}")
                wall.sample(i, int(timing[i]["start_tick"]), drive)
                image, levels = snapshot(i)
                check_image(now, image, f"physical image at phase {i}")
                wanted = "".join(format(levels[p], "x") for p in probes)
                if tracker is not None:
                    tracker.sample(i, timing[i], drive, lights, image, levels)
            else:
                wanted = expected[i]
            require(
                sample["cell_power_hex"] == wanted and len(wanted) == len(probes),
                f"internal probe mismatch at phase {i}",
            )
            for bucket, value in zip(coverage, wanted, strict=True):
                bucket.add(int(value, 16))
            done += 1
        elif kind == "COMPLETE":
            require(
                detail == "all vectors"
                and done == len(timing)
                and i == done - 1
                and int(timing[-1]["sample_tick"]) == tick,
                "premature completion",
            )
            complete = 1
        else:
            raise ValueError(f"unexpected Java event {kind}")
    require(
        ready and complete and next(samples, None) is None and len(settled) == len(waits),
        "truncated trace or surplus sample",
    )
    if reload:
        require(
            not installed and waits == ["RELOAD"] and settled[0].endswith("writes=0"),
            "modified saved world",
        )
    else:
        require(
            installed == len(board.blocks)
            and waits in (["BEFORE_SETTLE"], ["BEFORE_SETTLE", "AFTER_SETTLE"]),
            "unexpected startup",
        )
    targets = sum(
        a != b
        for i in range(first, stop)
        for a, b in zip(
            board.vectors[i - 1][1] if i else initial["observed"], board.vectors[i][1], strict=True
        )
    )
    require(edges == targets + 2 * extra, "incomplete lamp watch history")
    # A caller may flash arbitrary words, including a constant bit plane.
    # Such ROMs can be checked for retention but not admitted for timing.
    if not (cold and blind):
        require(min(counts) > 0 and min(phase_delay, full_delay) >= 0, "untoggled output bit")
    return dict(
        output_edges=edges,
        extra_edge_pairs=extra,
        outside_capture_edges=outside,
        all_extra_edge_pairs=all_extra,
        all_outside_capture_edges=all_outside,
        capture_delay_rt=phase_delay / 2 if phase_delay >= 0 else None,
        end_to_end_delay_rt=full_delay / 2 if full_delay >= 0 else None,
        probe_levels=[len(bucket) for bucket in coverage],
        wall=wall.result(parked=tracker is None or not tracker.standalone) if cold else None,
    ), changes


def audit(
    path,
    board,
    config,
    chunks,
    capture,
    warmup,
    probes,
    expected=None,
    *,
    reload=False,
    air=(),
    snapshot=None,
    blind=False,
    tracker=None,
):
    """Audit one complete raw directory. A cold chain never supplies throughput samples."""
    cold = snapshot is not None
    require(
        (tracker is not None) == ("levelTrace" in config)
        and (tracker is None or (cold and "romProbe" not in config))
        and blind == ("romProbe" in config or tracker is not None)
        and (not blind or cold or reload),
        "unbound observation-only mode",
    )
    first = board.group * warmup
    stop = len(board.vectors) - (0 if cold else board.group)
    require(
        type(capture) is int and 0 <= capture < board.group and 0 <= first < stop,
        "invalid capture phase or measurement window",
    )
    (initial,) = raw._csv(path / "initial.csv")
    timing, activity, phase_ticks, phase_calls = _timing(path, board, config, first, stop, initial)
    edges, changes = _events(
        path,
        board,
        timing,
        initial,
        capture,
        first,
        stop,
        chunks,
        probes,
        expected,
        reload=reload,
        air=air,
        snapshot=snapshot,
        blind=blind,
        tracker=tracker,
    )
    traffic = counters(path, timing, activity, chunks, first, stop, changes)
    require(sum(phase_calls) == traffic["neighbor_calls"], "call accounting mismatch")
    result = dict(
        **edges,
        **traffic,
        phase_ticks=phase_ticks,
        phase_calls=phase_calls,
        ticks=sum(phase_ticks),
        min_quiet_gt=min(int(t["quiet_gt"]) for t in timing),
        startup_quiet_gt=int(initial["quiet_gt"]),
        probes=len(probes),
        phases=len(timing),
    )
    if cold:
        require(
            not edges["all_extra_edge_pairs"] and not edges["all_outside_capture_edges"],
            "spurious or unclocked output in cold run",
        )
        if tracker is None or not tracker.standalone:
            require(
                all(int(timing[i]["changes"]) == 0 for i in range(board.group))
                and all(int(timing[-i]["changes"]) == 0 for i in range(1, board.group)),
                "non-quiescent parking",
            )
        if tracker is not None:
            result["bridge"] = tracker.result(traffic["neighbor_calls"])
        image_readback(path, board, snapshot(len(timing) - 1)[0])
    else:
        raw._readback(path / "readback.txt", board)
        cycles = (stop - first) // board.group
        elapsed = result["elapsed_ns"]
        result.update(
            cycles=cycles,
            warmup=warmup,
            hz=cycles * 1e9 / elapsed,
            calls_per_cycle=result["neighbor_calls"] / cycles,
            gt_per_s=result["ticks"] * 1e9 / elapsed,
            gt_per_cycle=result["ticks"] / cycles,
        )
    return result
