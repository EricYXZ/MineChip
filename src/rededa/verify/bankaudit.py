"""Offline verification of a pulse-gated memory assembly's autonomous clock.

Each rising root edge must produce one measured pulse at every physical
one-shot. The delay spread between those sources has a different meaning
from static lock arrival spread or master/slave-pair skew.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .. import clockaudit as clock
from .. import lvs
from .clockaudit import _bits, _integer, _match, _pin, _require, _tick

_HEADER = (
    "edge,segment,root_gt,bank,name,rise_gt,fall_gt,delay_gt,width_gt,"
    "expected_delay_gt,expected_width_gt,status"
)


def _read(path):
    return json.loads(
        path.read_text(encoding="utf-8-sig"), object_pairs_hook=clock._unique
    )


def _plan(out, layout, report, spec):
    """Recover pulse sources and the physical state cuts from the actual voxels."""
    raw = lvs.extract(layout)
    normalized = json.loads(json.dumps(raw.graph))
    _require(
        normalized == _read(out / "physical.json"),
        "clock trial has a different physical graph",
    )
    tree = report["cts"]
    actual = json.loads(json.dumps(raw.stats))
    _match(
        report,
        "physical timing",
        cts=actual["cts"],
        clock_paths=actual["clock_paths"],
        delay_rt=actual["delay_rt"],
        clocked_bits=actual["clocked_bits"],
    )
    pulses = spec["pulses"]
    count = len(pulses)
    regs = layout["registers"]
    ctrl = layout["memories"].get("peripheral_bits", 0)
    samples=layout.get("captures",{})
    _require(
        count > 0
        and count == len(tree["pulse_sources"]) == tree["banks"]
        and count == layout["memories"]["banks"] + int(bool(ctrl))+int(bool(samples)),
        "incomplete or duplicate aperture sources",
    )
    _match(
        tree["source"],
        "physical oscillator",
        period_gt=spec["period_gt"],
        half_rt=spec["half_rt"],
        root=spec["root"],
    )
    _match(tree, "memory sinks", sinks=len(regs)+len(samples))
    if samples:
        _match(report, "temporary paths", capture_paths=actual["capture_paths"])
        _match(tree, "temporary sinks", capture_bits=len(samples))
    _require(
        report["clock_paths"].keys() == regs.keys() == raw.graph["state"].keys(),
        "clock paths do not cover every Q",
    )
    for name, reg in regs.items():
        _match(
            report["clock_paths"][name],
            name,
            q=reg["q"],
            slave=reg["q"],
            lock=reg["lock"],
        )
        _require(
            raw.graph["positions"][raw.graph["state"][name]] == _pin(reg["q"]),
            f"incorrect Q observation at {name}",
        )
    # CSV bit positions follow the actual Java plan's ordered probes. In
    # particular, memory controllers sample the high locked Q, not a bulb.
    plan = out / "test.txt"
    if plan.is_file():
        lines = plan.read_text(encoding="utf-8-sig").splitlines()
        for role, ordered in (
            ("state", [reg["q"] for reg in regs.values()]),
            ("clock", [spec["clock"]]),
            ("in", list(layout["inputs"].values())),
            ("out", list(layout["outputs"].values())),
        ):
            observed = [s for s in lines if s.startswith(role + " ")]
            _require(
                observed == [role + " " + " ".join(map(str, p)) for p in ordered],
                f"Java {role} probe order or position mismatch",
            )
    blocks = lvs.layout_blocks(layout)
    taken = {_pin(spec[k]) for k in ("run", "root", "clock")}
    _require(len(taken) == 3, "overlapping manual and automatic clock pins")
    names = set()
    for i, (pin, extracted) in enumerate(
        zip(pulses, tree["pulse_sources"], strict=True)
    ):
        name = pin["name"]
        pos = _pin(pin["pos"])
        _require(
            isinstance(name, str)
            and name.strip()
            and name not in names
            and pos not in taken,
            f"duplicate pulse identity {i}",
        )
        names.add(name)
        taken.add(pos)
        _require(
            lvs.parse(blocks.get(pos, "air"))[0] == "redstone_torch",
            f"missing standing pulse torch at {pos}",
        )
        _match(
            pin,
            f"pulse source {i}",
            pos=extracted["position"],
            delay_gt=2 * extracted["open_rt"],
            width_gt=2 * extracted["width_rt"],
        )
        _integer(pin["delay_gt"], f"pulse {i} delay", 1)
        _integer(pin["width_gt"], f"pulse {i} width", 1)
    # clock_paths is measured from manual CLK. pulse_sources has already been
    # rebased by the extractor and must not have the root latency subtracted twice.
    manual = _integer(tree["manual_to_root_rt"], "manual clock latency")
    closed = 2 * (tree["last_close_rt"] - manual)
    _require(
        0 < closed <= spec["sampleDelay"], "state sampled before all word lines closed"
    )
    _require(
        spec["sampleDelay"] >= 2 * (actual["delay_rt"] - manual),
        "sample before static read and feedback propagation completes",
    )
    return closed


def _waves(ev, spec, cycles, split, tree):
    """Verify absolute timestamps first, then all recorded and predicted deltas."""
    probes = spec["pulses"]
    n = len(probes)
    count = len(cycles) * n
    prior = [-1] * n
    first, last = None, None
    lengths = []
    spread = fall_spread = 0
    measured = []
    for i, row in enumerate(ev.rows("bank-pulses.csv", _HEADER, count)):
        edge, bank = divmod(i, n)
        pin = probes[bank]
        root, _, sample = cycles[edge]
        tag = f"root edge {edge} pulse {pin['name']}"
        rise, fall = _tick(row, "rise_gt"), _tick(row, "fall_gt")
        delay = rise - root
        width = fall - rise
        _require(
            prior[bank] < root < rise < fall <= sample,
            f"{tag} outside its active observation window",
        )
        prior[bank] = fall
        _require(
            delay == pin["delay_gt"] and width == pin["width_gt"],
            f"{tag} measured delay or pulse width mismatch",
        )
        _match(
            row,
            tag,
            edge=str(edge),
            segment="run" if edge < split else "resume",
            root_gt=str(root),
            bank=str(bank),
            name=pin["name"],
            delay_gt=str(delay),
            width_gt=str(width),
            expected_delay_gt=str(pin["delay_gt"]),
            expected_width_gt=str(pin["width_gt"]),
        )
        if bank == 0:
            rise_low = rise_high = rise
            fall_low = fall_high = fall
        rise_low, rise_high = min(rise_low, rise), max(rise_high, rise)
        fall_low, fall_high = min(fall_low, fall), max(fall_high, fall)
        if bank == n - 1:
            spread = max(spread, rise_high - rise_low)
            fall_spread = max(fall_spread, fall_high - fall_low)
        # Every later edge is checked against this very same per-source contract.
        if edge == 0:
            measured.append(
                {
                    "name": pin["name"],
                    "position": pin["pos"],
                    "delay_gt": delay,
                    "width_gt": width,
                }
            )
            first = delay if first is None else min(first, delay)
            last = delay if last is None else max(last, delay)
            lengths.append(width)
    _require(
        spread == 2 * tree["bank_skew_rt"]
        and min(lengths) == 2 * tree["pulse_width_rt"],
        "pulse-source spread or width differs from extraction",
    )
    phases={}
    if tree.get("sample_source"):
        sample=[p for p in measured if p["position"]==tree["sample_source"]]
        commits=[p["delay_gt"] for p in measured if p["position"]!=tree["sample_source"]]
        _require(len(sample)==1 and commits and
                 sample[0]["delay_gt"]+sample[0]["width_gt"]<min(commits) and
                 max(commits)-min(commits)==2*tree["commit_skew_rt"],
                 "writeback phase timing differs from the extracted network")
        phases=dict(commit_skew_gt=max(commits)-min(commits),
                    phase_gap_gt=min(commits)-sample[0]["delay_gt"],
                    sample_pulse=sample[0]["name"],capture_bits=tree["capture_bits"])
    return {
        **phases,
        "pulse_sources": n,
        "pulse_waves": len(cycles),
        "qualified_pulses": count,
        "skew_gt": spread,
        "skew_basis": "measured pulse-source rising edges",
        "bank_skew_gt": spread,
        "pulse_fall_skew_gt": fall_spread,
        "insertion_gt": last,
        "min_insertion_gt": first,
        "min_pulse_width_gt": min(lengths),
        "max_pulse_width_gt": max(lengths),
        "static_word_line_skew_gt": 2 * tree["skew_rt"],
        "pulses": measured,
    }


def _verify(out):
    ev = clock._Evidence(out)
    spec = ev.json("osc.json")
    status = ev.json("osc-status.json")
    report = _read(out / "report.json")
    layout = _read(out / "layout.json")
    _match(spec, "oscillator", mode="aperture")
    _require(
        not spec.get("reset") and not spec.get("registers"),
        "aperture acquisition requires cold Q and pulse probes",
    )
    _require(
        all(v == 0 for v in layout.get("idle_state", {}).values()),
        "aperture acquisition starts at zero",
    )
    names = list(layout["registers"])
    n = len(names)
    edges = _integer(len(spec["expected"]), "root edges", 4, 65536)
    split = _integer(spec["pauseAfter"], "pauseAfter", 2, edges - 2)
    period = _integer(spec["period_gt"], "period_gt", 4, 10_000_000)
    _require(
        period == 4 * _integer(spec["half_rt"], "half_rt", 1),
        "nominal ring period mismatch",
    )
    _match(report, "report", clock=layout["clock"], registers=n, clocked_bits=n)
    _require(
        n and layout["clock"] and layout["memories"]["bits"] == n,
        "missing clocked memory cuts",
    )
    if "period_gt" in report.get("core", {}):
        _match(report["core"], "routed oscillator", period_gt=period)
    proof = report["formal"]
    _match(
        proof,
        "formal interface",
        status="PROVED",
        top=report["top"],
        state_bits=n,
        clock=report["clock"],
    )
    width = _integer(proof["output_bits"], "output bits", 1)
    _bits(
        spec["inputs"], _integer(proof["data_bits"], "input bits") + 1, "switch vector"
    )
    sources = len(spec["pulses"])
    _match(
        status,
        "Java status",
        mode="aperture",
        status="PASS",
        phase="FINISHED",
        detail="complete",
        osc=True,
        osc_stage="DRAIN",
        reload=True,
        build_only=False,
        errors=0,
        vector=edges - 1,
        total_vectors=edges,
        root_rises=edges,
        qualified_edges=edges,
        q_bits=n,
        commands_placed=0,
        pulse_sources=sources,
        pulse_waves=edges,
        qualified_pulses=edges * sources,
        lock_waves=0,
        max_lock_spread_gt=0,
        max_pair_skew_gt=0,
    )
    clock._lab(out, status)
    cycles, root = clock._cycles(
        ev, spec, status, width, period, split, register_bits=n
    )
    closed = _plan(out, layout, report, spec)
    measured = _waves(ev, spec, cycles, split, report["cts"])
    wait_after_fall = max(0, closed - root["high_gt"])
    pause = clock._hold(ev, spec, status, cycles, split, period, wait_after_fall)
    _require(
        clock._reference(out, spec, report, names, width, aperture=True),
        "missing physical DAG for replay",
    )
    result = {
        "mode": "aperture",
        "status": "PASS",
        "edges": edges,
        "run_edges": split,
        "resumed_edges": edges - split,
        "register_bits": n,
        "output_bits": width,
        "static_last_close_gt": closed,
        **root,
        **measured,
        **pause,
        "physical_replay": True,
        "evidence_sha256": ev.sha.hexdigest(),
    }
    clock._summary(report, result)
    if report["game"]["status"] == "PASS":
        for row in (report["autonomous"], report["game"]["autonomous"]):
            _match(row, "committed aperture summary", **result)
    return result


def verify(out: Path) -> dict:
    """Read an automatic memory experiment or raise ValueError on incomplete evidence."""
    try:
        return _verify(Path(out))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        AttributeError,
        OverflowError,
        csv.Error,
    ) as exc:
        raise ValueError(f"aperture clock evidence: {exc}") from exc
