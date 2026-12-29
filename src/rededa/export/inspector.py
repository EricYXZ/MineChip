"""Standalone, no-server MineChip inspector. All input is local build data.

Use the layout's own coordinate, owner and role fields. Never fill a missing
Minecraft trace from the RTL truth table, or turn an unknown proof into a pass.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import html
import json
import re
import sys
from array import array
from collections import Counter
from pathlib import Path

from minechip.paths import PROCESS as DEFAULT_PDK, ROOT, WEB

V1_ROOT = ROOT / "build"


def _json(path, default):
    return (
        json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else default
    )


def _b64(data):
    return base64.b64encode(data).decode("ascii")


def _pack(layout):
    """Packed little-endian integers cut HTML size and object count significantly."""
    raw = layout.pop("blocks", [])
    if not raw:
        raise ValueError("layout.json has no blocks")
    if len(raw) >= 1 << 24:
        raise ValueError("layout exceeds 24-bit GPU picking capacity")
    pack = array("i")
    if pack.itemsize != 4:
        raise RuntimeError("inspector requires 32-bit int encoding")
    states, tags, roles = {}, {}, {}
    counts = Counter()
    low = list(raw[0][:3])
    high = list(low)
    for row in raw:
        x, y, z, state, tag = row[:5]
        state = state.removeprefix("minecraft:")
        role = row[5] if len(row) > 5 else "other"
        si = states.setdefault(state, len(states))
        ti = tags.setdefault(tag, len(tags))
        ri = roles.setdefault(role, len(roles))
        pack.extend((x, y, z, si, ti, ri))
        counts[state.partition("[")[0]] += 1
        for i, v in enumerate((x, y, z)):
            low[i] = min(low[i], v)
            high[i] = max(high[i], v)
    if sys.byteorder != "little":
        pack.byteswap()
    size = [hi - lo + 1 for lo, hi in zip(low, high)]
    if "size" in layout and layout["size"] != size:
        raise ValueError("layout.json size disagrees with its physical blocks")
    layout.update(
        low=low,
        high=high,
        size=size,
        materials=counts,
        states=list(states),
        tags=list(tags),
        roles=list(roles),
        n=len(raw),
    )
    layout.setdefault("stages", [])
    layout.setdefault("inputs", {})
    layout.setdefault("outputs", {})
    layout.setdefault("cells", [])
    layout.setdefault("vias", [])
    layout.setdefault("registers", {})
    layout.setdefault("captures", {})
    layout.setdefault("pads", [])
    layout.setdefault("oscillator", {})
    layout.setdefault("events", [])
    if any(
        type(s.get("stage")) is not int or type(s.get("y")) is not int
        for s in layout["stages"]
    ):
        raise ValueError("each stage requires integer stage and y fields")
    return _b64(pack)


def _connections(out, layout):
    """Contract physical graph edges by owner; never invent a wire from a gap."""
    path = out / "physical.json"
    if not path.is_file():
        return None
    graph = _json(path, {})
    nodes = graph.get("nodes") or {}
    pos = graph.get("positions") or {}
    if not pos or not nodes:
        return None
    raw = layout["blocks"]
    owners = {}
    for x, y, z, _, name, *_ in raw:
        owners[x, y, z] = name
    ids = {name: j for j, name in enumerate(dict.fromkeys(b[4] for b in raw))}
    grouped = {}
    for k, p in pos.items():
        if not isinstance(p, list) or len(p) < 3:
            return None
        tag = owners.get(tuple(p[:3]))
        if tag is None:
            raise ValueError(f"physical.json references missing block at {p}")
        grouped[int(k)] = ids[tag]
    links = set()
    for k, (_, args) in nodes.items():
        dest = grouped[int(k)]
        for src in args:
            a = grouped[abs(int(src))]
            if a != dest:
                links.add((a, dest))
    # The combinational proof makes a Q/D cut. Show the state boundary as
    # one direction at a time and never extend a data cone across two clocks.
    for name, d in graph.get("next", {}).items():
        q = graph.get("state", {}).get(name)
        if q is not None:
            a, b = grouped[abs(int(d))], grouped[abs(int(q))]
            if a != b:
                links.add((a, b))
    canonical = [graph.get(k, {}) for k in ("inputs", "outputs", "state", "next")]
    canonical.extend((graph.get("clock"), {int(k): v for k, v in nodes.items()}))
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return {"arcs": sorted(links), "devices": len(nodes), "digest": digest}


def _activity_rows(out, trace, summary):
    if not trace["real"]:
        return None
    names = (
        "reloaded_activity.csv",
        "activity-reloaded.csv",
        "reloaded-activity.csv",
        "activity.csv",
    )
    if "reload_index" in trace:
        names = (f"load{trace['reload_index']}_activity.csv",)
    for name in names:
        path = out / name
        if not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8-sig", newline="") as f:
                rows = []
                for j, row in enumerate(csv.DictReader(f)):
                    if int(row["vector"]) != j:
                        raise ValueError("out of order")
                    rows.append(
                        [
                            int(row[k])
                            for k in (
                                "changes",
                                "neighbor_calls",
                                "dust_changes",
                                "max_changes_per_gt",
                            )
                        ]
                    )
            if len(rows) != len(trace["lines"]):
                continue
            if summary and any(
                summary.get(k) != sum(row[i] for row in rows)
                for i, k in enumerate(("changes", "neighbor_calls", "dust_changes"))
                if k in summary
            ):
                continue
            return rows
        except (KeyError, ValueError, TypeError, csv.Error):
            pass
    return None


def _trace(out, layout, report):
    vectors = _json(out / "vectors.json", [])
    inputs = list(layout["inputs"])
    outputs = list(layout["outputs"])
    path = out / "reloaded.csv"
    game = report.get("game") or {}
    samples = []
    issues = []
    # Device-lab projects keep a record per vector and use numbered reloads.
    # The index comes from the run count, never a path in the project.
    board = vectors if vectors and isinstance(vectors[0], dict) else None
    reload_index = None
    if board:
        vectors = [[row["drive"], row["observed"]] for row in board]
        runs = game.get("runs") or []
        if game.get("status") == "PASS":
            if not 1 <= len(runs) <= 20 or runs != [f"load{i}" for i in range(len(runs))]:
                issues.append("重载轮次与验收记录不符")
            else:
                reload_index = len(runs) - 1
                path = out / f"load{reload_index}.csv"
        plan = out / "test.txt"
        if plan.is_file():
            layout["probe_points"] = [
                list(map(int, line.split()[1:]))
                for line in plan.read_text(encoding="utf8").splitlines()
                if re.fullmatch(r"probe -?\d+ -?\d+ -?\d+", line)
            ]
    digest = hashlib.sha256(json.dumps(inputs, ensure_ascii=False).encode())
    if path.exists() and game.get("status") == "PASS":
        with path.open(encoding="utf-8-sig", newline="") as f:
            for j, row in enumerate(csv.DictReader(f)):
                a, b, y = (
                    row.get("inputs", ""),
                    row.get("expected", ""),
                    row.get("observed", ""),
                )
                if (
                    row.get("status") != "PASS"
                    or y != b
                    or len(a) != len(inputs)
                    or len(y) != len(outputs)
                    or set(a + y) - set("01")
                    or (vectors and [a, b] != vectors[j % len(vectors)])
                ):
                    issues.append(f"第 {j + 1} 组记录与输入或输出不符")
                    break
                ticks = row.get("tick", "")
                if not ticks.isdigit() or (samples and int(ticks) <= samples[-1][3]):
                    issues.append(f"第 {j + 1} 组记录缺少游戏刻")
                    break
                powers = row.get("cell_power_hex", "")
                if (
                    len(powers) != len(layout.get("probe_points", layout["cells"]))
                    or re.fullmatch(r"[0-9a-fA-F]*", powers) is None
                ):
                    powers = ""
                if board and (j >= len(board) or powers != board[j].get("probes", "")):
                    issues.append(f"第 {j + 1} 组探针读数与设计不符")
                    break
                samples.append([a, b, y, int(ticks), powers])
                digest.update((a + "\n").encode())
        if not samples or (
            vectors and len(samples) not in {len(vectors), len(vectors) + 1}
        ):
            issues.append("重载记录不完整")
        if game.get("vectors_per_run") not in (None, len(samples)):
            issues.append("实测行数与签核报告不符")
        q = _json(out / "states.json", [])
        state_file = out / "reloaded_states.csv"
        if board:
            q = [row.get("state", "") for row in board] if "state" in board[0] else []
            state_file = out / f"load{reload_index}_states.csv"
            if q and not state_file.is_file():
                issues.append("未找到寄存器回读记录")
        if q and (board or layout.get("registers")) and state_file.exists():
            with state_file.open(encoding="utf-8-sig", newline="") as f:
                states = list(csv.DictReader(f))
            if len(states) != len(samples) or any(
                s.get("status") != "PASS"
                or s.get("vector") != str(j)
                or s.get("expected_q") != q[j % len(q)]
                or s.get("observed_q") != s.get("expected_q")
                for j, s in enumerate(states)
            ):
                issues.append("重载时的寄存器读数与预期不符")
        if issues:
            samples = []
    elif game.get("status") == "PASS":
        issues.append("未找到重载记录")
    if samples:
        # Keep the final zero-return row. It matters for workload accounting and
        # can be distinguished from the user-provided vector set in the UI.
        return {
            "real": True,
            **({"reload_index": reload_index} if board else {}),
            "lines": samples,
            "restore": len(samples) > len(vectors) > 0,
            "workload": digest.hexdigest(),
            "issues": [],
        }
    return {
        "real": False,
        "lines": [[a, b, None, None, ""] for a, b in vectors],
        "restore": False,
        "workload": None,
        "issues": issues,
    }


def _hold_interval(path, rows, minimum):
    """A pause is observable only while RUN, CLK and the root all stay low."""
    end = next(j for j, row in enumerate(rows) if row["segment"] == "resume")
    if not end:
        raise ValueError("no preceding run")
    before = rows[end - 1]
    start = None
    elapsed = -1
    with path.open(encoding="utf-8-sig", newline="") as f:
        for j, sample in enumerate(csv.DictReader(f)):
            now = int(sample["tick"])
            if start is None:
                start = now
            elapsed = int(sample["elapsed_gt"])
            if (
                elapsed != j
                or now != start + elapsed
                or now < max(before["fall"], before["sample"])
                or now >= rows[end]["rise"]
                or sample["status"] != "PASS"
                or any(sample[k] != "0" for k in ("run", "clock", "root"))
                or sample["observed_q"] != before["q"]
                or sample["observed"] != before["observed"]
            ):
                raise ValueError("unstable hold")
    if elapsed < minimum:
        raise ValueError("incomplete hold")
    return {"start": start, "duration": elapsed, "samples": elapsed + 1}


def _aperture_pulses(out, rows):
    """Only display source timestamps when the offline signoff can replay them."""
    from .. import bankaudit

    return _pulse_samples(out, rows, bankaudit.verify(out))


def _phase_paths(layout):
    """Separate two physical distribution trees even when both have the same tag.

    A validated one-shot has clock-only fan-in. Its forward cone terminates
    at lock drivers. Never walk backward from a lock, since doing so would
    include word selects and write enables as if they were clock trunks.
    """
    if not layout.get("captures"):
        return None
    try:
        from .. import lvs

        result = lvs.extract(layout)
        tree = result.stats["cts"]
        early = tree["sample_source"]
        late = [s["position"] for s in tree["pulse_sources"] if s["position"] != early]
        pos = {tuple(row[:3]): i for i, row in enumerate(layout["blocks"])}
        fanout = {}
        for dest, fanin in result.deps.items():
            for src in fanin:
                fanout.setdefault(src, []).append(dest)

        def reach(roots, edges):
            seen = set()
            pending = list(roots)
            while pending:
                node = pending.pop()
                if node not in seen:
                    seen.add(node)
                    pending.extend(edges.get(node, ()))
            return seen

        def cone(roots):
            return reach(roots, result.deps) | reach(roots, fanout)

        def arcs(path):
            return sorted(
                [pos[u], pos[v]] for v in path for u in result.deps[v] if u in path
            )

        sample = cone([early])
        commit = cone(late)
        for name, region in (
            ("captures", sample - commit),
            ("registers", commit - sample),
        ):
            if any(tuple(reg["lock"]) not in region for reg in layout[name].values()):
                return None
        return {"sample": arcs(sample), "commit": arcs(commit)}
    except (ImportError, ValueError, TypeError, KeyError, IndexError):
        # Malformed or incomplete layouts remain inspectable, with no
        # distribution overlay. Pulse audit independently guards all claims.
        return None


def _pulse_samples(out, rows, audit):
    """Bind absolute GT stamps to the verified source and the displayed root.

    The signoff reader checks oscillator identity, extracted delays, all root,
    source and paused samples, and replay. Never manufacture a missing edge
    from an expected delay or a static source plan.
    """
    if audit["status"] != "PASS" or audit["edges"] != len(rows):
        raise ValueError("inconsistent pulse audit")
    sources = audit["pulses"]
    if not sources or audit["qualified_pulses"] != len(sources) * len(rows):
        raise ValueError("incomplete source coverage")
    samples = []
    with (out / "bank-pulses.csv").open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        for j, root in enumerate(rows):
            pairs = []
            for bank, src in enumerate(sources):
                record = next(reader, None)
                if record is None:
                    raise ValueError("missing pulse")
                rise = int(record["rise_gt"])
                fall = int(record["fall_gt"])
                if (
                    int(record["edge"]) != j
                    or int(record["bank"]) != bank
                    or record["name"] != src["name"]
                    or record["segment"] != root["segment"]
                    or int(record["root_gt"]) != root["rise"]
                    or rise - root["rise"] != src["delay_gt"]
                    or fall - rise != src["width_gt"]
                    or record["status"] != "PASS"
                ):
                    raise ValueError("pulse changed during export")
                pairs.append([rise, fall])
            samples.append(pairs)
        if next(reader, None) is not None:
            raise ValueError("unexpected pulse")
    phases = {}
    if {"sample_pulse", "phase_gap_gt", "commit_skew_gt"} & audit.keys():
        matches = [
            i for i, src in enumerate(sources) if src["name"] == audit["sample_pulse"]
        ]
        if len(matches) != 1 or len(sources) < 2:
            raise ValueError("missing or ambiguous capture phase")
        index = matches[0]
        fall_spread = 0
        for pairs in samples:
            sample_rise, sample_fall = pairs[index]
            commits = [s for i, s in enumerate(pairs) if i != index]
            rises, falls = zip(*commits, strict=True)
            if (
                sample_fall >= min(rises)
                or min(rises) - sample_rise != audit["phase_gap_gt"]
                or max(rises) - min(rises) != audit["commit_skew_gt"]
            ):
                raise ValueError("inconsistent sampling and writeback phases")
            fall_spread = max(fall_spread, max(falls) - min(falls))
        phases.update(
            sampleIndex=index,
            phaseGap=audit["phase_gap_gt"],
            commitSkew=audit["commit_skew_gt"],
            commitFallSkew=fall_spread,
            captureBits=audit["capture_bits"],
        )
    return {
        **phases,
        "sources": sources,
        "samples": samples,
        "riseSkew": audit["bank_skew_gt"],
        "fallSkew": audit["pulse_fall_skew_gt"],
        "count": audit["qualified_pulses"],
        "digest": audit["evidence_sha256"],
    }


def _clock_trace(out, layout, summary, tree=None):
    """Keep root-edge records separate from the manual input-vector trace.

    The external RUN lever is not an input bit. A pause ends one run and
    starts a fresh period series, so no period is inferred across the gap.
    """
    rows = []
    issues = []
    branches = {}
    path = out / "run-trace.csv"
    skew = out / "clock-skew.csv"
    hold = out / "clock-hold.csv"
    result = {"edges": rows, "issues": issues, "branches": branches}
    pulse_file = out / "bank-pulses.csv"
    aperture = (
        summary.get("mode") == "aperture"
        or bool((tree or {}).get("pulse_sources"))
        or pulse_file.is_file()
        or any("lock" in v for v in layout.get("registers", {}).values())
    )
    if aperture:
        result["mode"] = "aperture"
    if not path.is_file():
        if aperture and (summary.get("status") == "PASS" or pulse_file.is_file()):
            issues.append("缺少自运行根时钟记录，无法复核存储体脉冲")
        return result
    try:
        spec = _json(out / "osc.json", {})
        if not isinstance(spec, dict):
            raise TypeError("invalid oscillator plan")
    except (ValueError, TypeError, OSError):
        issues.append("自运行测试计划无法解析")
        return result
    if spec.get("mode") == "aperture":
        result["mode"] = "aperture"
        aperture = True
    expected = spec.get("expected") or []
    names = [
        item.get("name")
        for item in (spec.get("registers") or [])
        if isinstance(item, dict)
    ]
    if (
        not aperture
        and names
        and len(names) == len(layout["registers"])
        and all(isinstance(name, str) for name in names)
        and set(names) == set(layout["registers"])
    ):
        result["qOrder"] = names

    def binary(raw, n):
        return len(raw) == n and not set(raw) - set("01")

    def optional(row, key):
        return int(row[key]) if row.get(key, "") != "" else None

    try:
        with path.open(encoding="utf-8-sig", newline="") as f:
            for j, row in enumerate(csv.DictReader(f)):
                rise, fall, sample = (
                    int(row[k]) for k in ("rise_gt", "fall_gt", "sample_gt")
                )
                gate = row["segment"]
                prev = rows[-1] if rows else None
                period = optional(row, "period_gt")
                low = optional(row, "low_gt")
                same = prev and prev["segment"] == gate
                if (
                    int(row["edge"]) != j
                    or rise >= fall
                    or rise > sample
                    or (prev and prev["fall"] >= rise)
                    or int(row["high_gt"]) != fall - rise
                    or period != (rise - prev["rise"] if same else None)
                    or low != (rise - prev["fall"] if same else None)
                ):
                    raise ValueError("edge timestamps")
                if (
                    not binary(row["inputs"], len(layout["inputs"]))
                    or not binary(row["expected"], len(layout["outputs"]))
                    or not binary(row["expected_q"], len(layout["registers"]))
                ):
                    raise ValueError("invalid port width")
                passed = (
                    row["status"] == "PASS"
                    and row["expected_q"] == row["observed_q"]
                    and row["expected"] == row["observed"]
                    and row.get("clock", "0") == "0"
                    and row.get("root", str(int(sample < fall)))
                    == str(int(sample < fall))
                    and row["inputs"] == spec.get("inputs", row["inputs"])
                    and sample - rise == spec.get("sampleDelay", sample - rise)
                    and (
                        period is None
                        or spec.get("minPeriod", 0)
                        <= period
                        <= spec.get("maxPeriod", period)
                    )
                )
                if "pauseAfter" in spec:
                    passed &= gate == ("run" if j < spec["pauseAfter"] else "resume")
                if expected:
                    passed &= (
                        j < len(expected)
                        and expected[j]["q"] == row["expected_q"]
                        and expected[j]["out"] == row["expected"]
                    )
                rows.append(
                    {
                        "segment": gate,
                        "rise": rise,
                        "fall": fall,
                        "sample": sample,
                        "period": period,
                        "high": fall - rise,
                        "low": low,
                        "ok": passed,
                        "run": row.get("run"),
                        "clock": row.get("clock"),
                        "root": row.get("root"),
                        "inputs": row["inputs"],
                        "expected": row["expected"],
                        "observed": row["observed"],
                        "q": row["observed_q"],
                        "expected_q": row["expected_q"],
                    }
                )
        if (
            not rows
            or summary.get("edges") not in (None, len(rows))
            or (expected and len(rows) != len(expected))
        ):
            issues.append("自运行边沿数与签核报告不符")
        bad = next((j for j, row in enumerate(rows) if not row["ok"]), None)
        if bad is not None:
            issues.append(f"自运行边沿 {bad} 的时钟、输出或寄存器读数未通过")
    except (KeyError, ValueError, TypeError, csv.Error):
        issues.append(f"自运行边沿 {len(rows)} 的时刻或位宽记录不完整")
        rows.clear()
    if rows and hold.is_file():
        try:
            minimum = spec.get("pauseTicks", summary.get("pause_gt", 0))
            result["hold"] = _hold_interval(hold, rows, minimum)
        except (StopIteration, KeyError, TypeError, ValueError, csv.Error):
            issues.append("暂停记录缺失，或 RUN、时钟、Q、输出未保持稳定")
    if aperture:
        if not pulse_file.is_file():
            issues.append("缺少 bank-pulses.csv，无法核对各脉冲源的上升沿和下降沿")
        elif rows and not issues:
            try:
                measured = _aperture_pulses(out, rows)
                captures = layout.get("captures", {})
                if captures or "sampleIndex" in measured:
                    sample = measured["sources"][measured["sampleIndex"]]
                    if (
                        measured["captureBits"] != len(captures)
                        or sample["position"] != (tree or {}).get("sample_source")
                        or not captures.keys().isdisjoint(layout["registers"])
                    ):
                        raise ValueError("capture paths disagree with source probes")
                result["pulses"] = measured
                # The aperture replay binds each observed Q to the insertion
                # order in layout.json, unlike the dual-latch register plan.
                result["qOrder"] = list(layout["registers"])
            except (ValueError, OSError, KeyError, TypeError, csv.Error, ImportError):
                issues.append("脉冲实测记录与电路、根时钟或签核证据不符")
        return result
    if not rows or not skew.is_file():
        return result

    # Summarize the measured latency envelope instead of embedding O(N*E)
    # rows in the page. Each phase has one independent sample per register.
    try:
        # A 200-bit processor can have half a million lock transitions in one
        # run. Keep one byte per observation, not a tuple and repeated names.
        index = {name: i for i, name in enumerate(layout["registers"])}
        seen = bytearray(2 * len(rows) * len(index))
        arrivals = {}
        pair_max = 0
        with skew.open(encoding="utf-8-sig", newline="") as f:
            for s in csv.DictReader(f):
                j = int(s["edge"])
                name, phase = s["name"], s["phase"]
                if (
                    j < 0
                    or j >= len(rows)
                    or s["segment"] != rows[j]["segment"]
                    or phase not in ("rise", "fall")
                    or s["status"] != "PASS"
                    or name not in index
                ):
                    raise ValueError("inconsistent branch")
                slot = (2 * j + int(phase == "fall")) * len(index) + index[name]
                if seen[slot]:
                    raise ValueError("duplicate arrival")
                seen[slot] = 1
                if "qOrder" in result:
                    bit = int(s["bit"])
                    if not 0 <= bit < len(names) or names[bit] != name:
                        result.pop("qOrder")
                        raise ValueError(
                            "register trace order disagrees with clock plan"
                        )
                root = rows[j][phase]
                a, b = int(s["master_delay_gt"]), int(s["slave_delay_gt"])
                if (
                    int(s["root_gt"]) != root
                    or int(s["master_gt"]) != root + a
                    or int(s["slave_gt"]) != root + b
                    or int(s["skew_gt"]) != b - a
                    or min(a, b) < 0
                    or s.get("master_locked", str(int(phase == "rise")))
                    != str(int(phase == "rise"))
                    or s.get("slave_locked", str(int(phase == "fall")))
                    != str(int(phase == "fall"))
                ):
                    raise ValueError("inconsistent timestamps")
                lo, hi = arrivals.get((j, phase), (a, b))
                arrivals[j, phase] = min(lo, a, b), max(hi, a, b)
                pair_max = max(pair_max, abs(b - a))
                values = (a, b, b - a)
                stats = branches.setdefault(name, {})
                bounds = stats.setdefault(phase, [[v, v] for v in values])
                for pair, v in zip(bounds, values):
                    pair[0] = min(pair[0], v)
                    pair[1] = max(pair[1], v)
        if 0 in seen:
            raise ValueError("incomplete clock tree")
        if arrivals:
            spread = max(hi - lo for lo, hi in arrivals.values())
            if spread > spec.get("maxSkew", spread):
                issues.append("时钟各锁存端的最大到达时间差超过约束")
            result["spread_gt"] = spread
            result["pair_gt"] = pair_max
    except (KeyError, ValueError, TypeError, csv.Error):
        branches.clear()
        issues.append("时钟分支的延迟记录不完整或与根时钟不符")
    return result


def _formals(report, out, links):
    f = report.get("formal") or {}
    if isinstance(f, str):
        f = {"status": f}
    full = _json(out / "formal/equivalence.json", None) or _json(
        out / "equivalence.json", {}
    )
    if full and (not f or full.get("status") == f.get("status")):
        f = {**full, **f}
    elif full and full.get("status") != f.get("status"):
        return {
            "status": "UNKNOWN",
            "reason": "形式验证文件与报告的结论不同，请重新签核。",
        }
    if (
        links
        and f.get("physical_graph_sha256")
        and links["digest"] != f["physical_graph_sha256"]
    ):
        return {
            "status": "UNKNOWN",
            "reason": "当前提取网表与证明所用网表的摘要不同，请重新签核。",
        }
    return {
        k: f[k]
        for k in (
            "status",
            "reason",
            "solver",
            "method",
            "elapsed_ms",
            "reference_gates",
            "physical_nodes",
            "scope",
            "data_bits",
            "checked_bits",
            "symbolic_variables",
            "physical_graph_sha256",
            "miter_sha256",
            "output_bits",
            "state_bits",
            "counterexample",
            "latency",
            "initial_state",
        )
        if k in f
    }


def _metrics(r):
    extent = r.get("size") or []
    area, volume = r.get("area"), r.get("volume")
    if len(extent) == 3:
        area = extent[0] * extent[2]
        volume = area * extent[1]
    m = r.get("materials")
    return {
        "size": extent,
        "area": area,
        "volume": volume,
        "blocks": r.get("blocks"),
        "dust": m.get("redstone_wire", 0) if m else None,
        "stages": r.get("stages"),
        "delay_rt": r.get("delay_rt"),
        "timing_scope": r.get("timing_scope"),
        "activity": r.get("activity"),
    }


def _baseline(out, source, top, workload):
    # Only an exact match against one of the original bundled artifacts qualifies
    # for the automatic baseline. Other files are explicit local user imports.
    if not source or top not in {
        "full_adder",
        "alu",
        "add2",
        "add4",
        "counter",
        "demo",
    }:
        return None
    root = V1_ROOT / top
    rtl = root / "input.sv"
    if (
        out.resolve() == root.resolve()
        or not rtl.is_file()
        or rtl.read_bytes() != source
    ):
        return None
    r = _json(root / "report.json", {})
    if r.get("top") != top or r.get("formal") or r.get("format") == "weave/2":
        return None
    result = _metrics(r)
    if not all(result.get(k) is not None for k in ["area", "volume", "blocks"]):
        return None
    result["label"] = f"RedstoneEDA 1 · {top}"
    result["source_equal"] = True
    result["panel"] = bool(r.get("panel"))
    if result.get("activity") and workload:
        base = _trace(root, _json(root / "layout.json", {}), r)
        if base["workload"] != workload:
            result["activity"] = None
    else:
        result["activity"] = None
    return result


def _stack_baseline(out, source, top, layout, trace):
    """The published work load is not a shared RTL. Require both game runs."""
    if top != "serial_stack" or not trace["real"]:
        return None
    project = ROOT
    root = project / "benchmarks/reference"
    canonical = project / "examples/reference/serial_stack.sv"
    if not all(
        f.is_file()
        for f in (
            canonical,
            root / "measurements.json",
            root / "stack20.csv",
            out / "placed.csv",
        )
    ):
        return None
    if canonical.read_bytes() != source:
        return None
    # Keep the inspector usable if an optional comparison is unavailable.
    try:
        from benchmarks.reference.replay import game_rows, reference

        tests = reference()
        for run in ("placed", "reloaded"):
            with (out / (run + ".csv")).open(encoding="utf-8-sig", newline="") as f:
                game_rows(tests, layout, csv.DictReader(f))
        stats = _json(root / "measurements.json", {})["showcase"]["serial_3d"][
            "measured"
        ]
    except (ImportError, KeyError, ValueError, TypeError, IndexError, OSError):
        return None
    return {
        "label": "Pure Engineering · Part 1 三维堆栈机",
        "public_trace": True,
        "area": stats["footprint"],
        "volume": stats["volume"],
        "blocks": stats["non_terrain"],
        "without_floor": stats["excluding_floor"],
        "dust": stats["dust_count"],
    }


def _regions(out, layout):
    """Physical outlines are independent of visible-voxel bounding boxes."""
    plan = {}
    if not layout.get("instances") or not layout.get("die"):
        candidate = _json(out / "floorplan.json", {})
        if candidate.get("name") == layout.get("top"):
            plan = candidate
    regions = []

    def add(kind, box):
        if not box:
            return
        lo, hi = box["low"], box["high"]
        if (
            len(lo) != 3
            or len(hi) != 3
            or any(type(v) is not int for v in [*lo, *hi])
            or any(a > b for a, b in zip(lo, hi))
        ):
            raise ValueError(f"invalid {kind} outline")
        regions.append(
            {
                "type": kind,
                "name": str(box.get("name", kind.upper())),
                "low": lo,
                "high": hi,
                **{
                    k: box[k]
                    for k in ("master", "kind", "orient", "depth", "width")
                    if k in box
                },
            }
        )

    for k in ("die", "core"):
        add(k, layout.get(k) or plan.get(k))
    for item in layout.get("instances") or plan.get("instances") or []:
        add("macro", item)
    if layout.get("logic_link") or layout.get("chip_network"):
        for side, master in layout["masters"].items():
            add("macro", dict(
                **master["keepout"], name=side + " · " + master["module"],
                kind="logic", master=master["module"], orient="R" + str(master["rotation"]),
            ))
    return regions


def _link_path(layout):
    """Expand the extracted receiver arc into the real observer and rail coordinates."""
    from .. import lvs

    e = lvs.Extractor(layout)
    phy = e.extract()
    path = []
    for point in phy.stats["critical_path"]:
        route = e.rail_links.get("@link")
        if route and tuple(point[:3]) == route["reader"]:
            for segment in route["segments"]:
                path.extend((segment["socket"], *segment["rails"], segment["observer"]))
            path.append(route["bulb"])
        path.append(point)
    return path


def payload(out):
    out = Path(out)
    layout = _json(out / "layout.json", {})
    top = layout.get("top") or out.name
    links = _connections(out, layout)
    phase_paths = _phase_paths(layout)
    link_path = _link_path(layout) if layout.get("logic_link") else None
    packed = _pack(layout)
    report = _json(out / "report.json", {})
    if (
        report.get("top", top) != top
        or report.get("blocks", layout["n"]) != layout["n"]
    ):
        raise ValueError("report.json describes a different layout")
    game = report.get("game") or {}
    process = _json(out / "process.json", None) or _json(DEFAULT_PDK, {})
    from ..synth import wallclock

    r = _metrics(report)
    r["wallclock"] = wallclock.summary(out, report)
    r.update(
        formal=_formals(report, out, links),
        game={
            k: game[k]
            for k in ("status", "vectors_per_run", "game", "runs", "blocks_checked")
            if k in game
        },
        engine=report.get("engine"),
        period_gt=report.get("period_gt"),
        coverage=report.get("coverage"),
        critical_path=report.get("critical_path") or link_path or [],
        settle_gt=report.get("settle_gt"),
        delay_scope=report.get("timing_scope"),
        registers=report.get("registers"),
        errors=report.get("drc_errors"),
        transitions=report.get("transitions"),
        clock_skew_rt=report.get("clock_skew_rt"),
        clock_paths=report.get("clock_paths") or {},
        capture_paths=report.get("capture_paths") or {},
        cts=report.get("cts") or {},
        autonomous=report.get("autonomous") or {},
        devices=report.get("devices"),
        edge_receivers=report.get("edge_receivers"),
        rail_blocks=report.get("rail_blocks"),
    )
    src = out / "input.sv"
    if layout.get("format") == "minechip/event-layout-1":
        # Keep source-level names in the inspector. input.sv is the normalized
        # one-step oracle with a symbolic master edge, not a physical clock.
        original = out / "source" / "design.sv"
        if original.is_file() and not original.is_symlink() and original.resolve().is_relative_to(out.resolve()):
            src = original
        r.update(
            domains=report.get("domains", {}),
            resets=report.get("resets", {}),
            banks=_json(out / "recipe.json", {}).get("banks", {}),
            crossings=report.get("crossings", []),
            clock_gating=report.get("clock_gating"),
        )
    if layout.get("logic_link") or layout.get("chip_network") or "domains" in r:
        r["predicted"] = report.get("predicted", {})
    source = src.read_bytes() if src.exists() else b""
    trace = _trace(out, layout, report)
    clock_trace = _clock_trace(out, layout, r["autonomous"], r["cts"])
    if phase_paths:
        clock_trace["distribution"] = phase_paths
    if clock_trace["issues"] and r["autonomous"].get("status") == "PASS":
        r["autonomous"]["status"] = "UNCONFIRMED"
    if trace["issues"]:
        r["game"]["status"] = "UNCONFIRMED"
    baseline = _baseline(out, source, top, trace["workload"]) or _stack_baseline(
        out, source, top, layout, trace
    )
    data = {
        "top": top,
        "layout": layout,
        "regions": _regions(out, layout),
        "report": r,
        "trace": trace,
        "clockTrace": clock_trace,
        "activityRows": _activity_rows(out, trace, r.get("activity")),
        "connections": links,
        "pdk": {
            k: process.get(k)
            for k in ("process", "palette", "pitch", "layer_height", "stage_height")
        },
        "rtl": source.decode("utf-8-sig", errors="replace"),
        "baseline": baseline,
    }
    return data, packed


def render(out: Path):
    """Produce a portable index.html. No fonts, textures or scripts over HTTP."""
    out = Path(out)
    data, packed = payload(out)
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    # A SystemVerilog comment, port or net name must never become markup.
    raw = raw.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    from .skin import inline
    page = (WEB / "inspector.html").read_text(encoding="utf8")
    result = (
        inline(page)
        .replace("__TITLE__", html.escape(data["top"]))
        .replace("__MC_LAYER_LINK__", '<a class="buildSheet" href="exports/layers.html">施工图</a>'
                 if (out/"exports/layers.html").is_file() else "")
        .replace("__VOXELS__", packed)
        .replace("__DATA__", raw)
    )
    target = out / "index.html"
    target.write_text(result, encoding="utf8")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    print(render(parser.parse_args().out))
