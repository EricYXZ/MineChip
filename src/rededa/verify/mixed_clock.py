"""Certify paired locks and conditional write apertures on one root clock.

Opening is measured at each storage repeater or primary bulb. A source
torch can fire considerably earlier than its associated storage cells.
Neither a pulse at that torch nor a changed data bit proves which words
were selected. The enable of every bit is replayed from the physical DAG.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import clockaudit as clock
from .clockaudit import _integer, _match, _pin, _require, _unique

_GATES = (
    "edge,segment,root_gt,bit,name,open_gt,close_gt,delay_gt,width_gt,before,after,change_gt,status"
)
_COPPER = "copper_bulb"
_WORD = "locked_repeater"


def _register(name, r):
    storage = r.get("storage")
    if storage in (_WORD, _COPPER):
        pin = dict(name=name, storage=storage, q=list(r["q"]))
        if storage == _COPPER:
            pin["gate"] = list(r["gate"])
        return pin
    return dict(name=name, master=list(r["master"]), slave=list(r["slave"]))


def probes(data):
    """Build the Java contacts before report.json is available."""
    bank = data["bank_clock"]
    regs = [_register(name, r) for name, r in data["registers"].items()]
    pulses = [
        dict(
            name=f"@bank[{i}]",
            pos=list(p["position"]),
            delay_gt=2 * p["open_rt"],
            width_gt=2 * p["width_rt"],
        )
        for i, p in enumerate(bank["bank_pulses"])
    ]
    _require(
        pulses and {p["width_gt"] for p in pulses} == {8},
        "mixed clock needs four-RT positive-edge apertures",
    )
    return dict(
        mode="mixed", registers=regs, capture_gt=2 * bank["insertion_rt"], width_gt=8, pulses=pulses
    )


def controls(spec, report):
    """Bind the ordered probe list to independently extracted clock sinks."""
    tree = report["cts"]
    paths = report["clock_paths"]
    names = [p["name"] for p in spec["registers"]]
    _require(len(names) == len(paths) and set(names) == paths.keys(), "mixed register set differs")
    canonical = probes(
        dict(
            bank_clock=tree,
            registers={name: paths[name] for name in names},
        )
    )
    _match(spec, "mixed clock probe plan", **canonical, maxSkew=0)
    capture = _integer(spec["capture_gt"], "capture_gt", 1)
    width = _integer(spec["width_gt"], "width_gt", 8, 8)
    _require(
        capture + width < min(spec["period_gt"], spec["minPeriod"]) // 2
        and capture + width <= spec["sampleDelay"]
        and capture <= spec.get("lockLimit", spec["maxPeriod"]),
        "mixed capture outside the clock window",
    )
    positions = []
    sources = set()
    times = set()
    for p in spec["registers"]:
        r = paths[p["name"]]
        if "master" in p:
            times.update(_integer(r[k], k) for k in ("master_rt", "slave_rt"))
            positions.extend((_pin(p["master"]), _pin(p["slave"])))
        else:
            sources.add(_pin(r["source"]))
            times.add(_integer(r["open_rt"], "open_rt"))
            _require(
                _integer(r["close_rt"], "close_rt") == r["open_rt"] + 4,
                "unexpected local gate width",
            )
            positions.append(_pin(p["q"]))
            if p["storage"] == _COPPER:
                positions.append(_pin(p["gate"]))
                _match(r, "copper gate", gate_rt=r["open_rt"])
            else:
                _match(r, "physical word cell", slave=p["q"])
    pair_count = sum("master" in p for p in spec["registers"])
    _require(pair_count < len(names), "gated clock requires a physical write aperture")
    _require(len(times) == 1 and 2 * next(iter(times)) >= capture, "unequal mixed capture times")
    _match(tree, "mixed CTS", skew_rt=0, sinks=len(names) + pair_count)
    _require(len(sources) == len(spec["pulses"]), "wrong one-shot source count")
    for p in spec["pulses"]:
        site = _pin(p["pos"])
        _require(site in sources and p["name"] not in paths, "unknown mixed pulse source")
        _integer(p["delay_gt"], "source delay", 1, capture - 1)
        _integer(p["width_gt"], "source width", width, width)
        positions.append(site)
    return positions


def bind(out, layout, report, spec):
    """Check the physical clock manifest and the exact order of all Java Q probes."""
    _require(
        layout.get("bank_clock") and not layout.get("captures"),
        "gated oscillator requires physical write apertures",
    )
    _match(spec, "mixed layout", **probes(layout))
    _match(
        layout["bank_clock"],
        "bank clock",
        **{k: report["cts"][k] for k in ("insertion_rt", "bank_pulses")},
    )
    pins = controls(spec, report)
    pins.extend(_pin(p) for p in layout["inputs"].values())
    pins.extend(_pin(spec[k]) for k in ("root", "run"))
    pins.extend(_pin(p) for p in layout["outputs"].values())
    _require(len(set(pins)) == len(pins), "mixed clock controls overlap")
    returns = {
        _pin(ev["destination"]): ev["receiver"]
        for ev in layout["events"]
        if ev["kind"] in ("wall", "column")
    }
    states = []
    for r in layout["registers"].values():
        states.append(returns[_pin(r["q"])] if "master" in r else r["q"])
    _require(len({_pin(p) for p in states}) == len(states), "aliased mixed Q probe")
    lines = (Path(out) / "test.txt").read_text(encoding="utf-8-sig").splitlines()
    for role, expected in (
        ("state", states),
        ("in", layout["inputs"].values()),
        ("out", layout["outputs"].values()),
        ("clock", [spec["clock"]]),
    ):
        actual = [line for line in lines if line.startswith(role + " ")]
        _require(
            actual == [role + " " + " ".join(map(str, p)) for p in expected],
            f"Java {role} probe order or position mismatch",
        )


def enables(raw, graph, paths, *, fresh=None):
    """Recover the gate on the hold arm of each *proved* next-state equation.

    The auxiliary write_enable map has no authority to select its own signal.
    Its positive IDs must also be the inhibits of the old-Q terms in the
    formal miter. Preflight checks a fresh voxel extraction as a third source.
    """
    ids = raw["write_enable"]
    expected = {name for name, r in paths.items() if r.get("storage") in (_WORD, _COPPER)}
    _require(ids.keys() == expected, "missing or unexpected write enable")
    if fresh is not None:
        _require(ids == fresh, "enable map differs from fresh voxel extraction")

    def fan(n, op, size):
        kind, args = graph.nodes[n]
        _require(kind == op and len(args) == size, "unexpected physical write equation")
        return args

    for name, enable in ids.items():
        en = _integer(enable, "enable node", 1)
        q = graph.state[name]
        path = paths[name]
        keep, update = fan(graph.next_state[name], "OR", 2)
        old_n, inhibit = fan(fan(keep, "NOT", 1)[0], "OR", 2)
        first, block = fan(fan(update, "NOT", 1)[0], "OR", 2)
        _require(
            fan(old_n, "NOT", 1) == (q,) and inhibit == en,
            f"unbound physical write enable for {name}",
        )
        if path["storage"] == _COPPER:
            _require(
                first == q and fan(block, "NOT", 1) == (en,), f"unbound toggle gate for {name}"
            )
            pin, site = en, path["gate"]
        else:
            _require(fan(en, "NOT", 1) == (block,), f"unbound word mask for {name}")
            pin, site = block, path["lock"]
        _require(
            raw["positions"][str(pin)] == site and raw["positions"][str(q)] == path["q"],
            f"wrong enable site for {name}",
        )
    return ids


def locks(ev, spec, report, cycles, split, period, *, status, activation):
    """Audit the two phases, all raw source pulses and every real write window."""
    from . import bankaudit

    controls(spec, report)
    pairs = [r for r in spec["registers"] if "master" in r]
    paths = {r["name"]: report["clock_paths"][r["name"]] for r in pairs}
    if pairs:
        result = clock._locks(
            ev,
            dict(spec, registers=pairs, mode="locks"),
            dict(report, clock_paths=paths),
            cycles,
            split,
            period,
        )
    else:
        # No paired phase samples exist in a pure DFFE bank. Check the
        # empty log and the exact local write windows below, including
        # every disabled edge, instead of inventing paired observations.
        list(ev.rows("clock-skew.csv", clock._LOCKS, 0))
        _match(status, "no paired clocks", lock_waves=0)
        result = dict(lock_pairs=0, lock_waves=0, max_pair_skew_gt=0, max_lock_spread_gt=0,
                      skew_gt=0, insertion_gt=spec["capture_gt"], min_insertion_gt=spec["capture_gt"])
    delays = [p["open_rt"] for p in report["cts"]["bank_pulses"]]
    sources = bankaudit._waves(
        ev,
        spec,
        cycles,
        split,
        dict(
            bank_skew_rt=max(delays) - min(delays),
            pulse_width_rt=4,
            skew_rt=report["cts"]["skew_rt"],
        ),
    )
    gates = [(i, p) for i, p in enumerate(spec["registers"]) if "storage" in p]
    count = len(cycles) * len(gates)
    openings = changes = 0
    capture, width = spec["capture_gt"], spec["width_gt"]
    _require(
        result["insertion_gt"] == capture and not result["skew_gt"],
        "pair insertion differs from write aperture",
    )
    for i, row in enumerate(ev.rows("gated-windows.csv", _GATES, count)):
        edge, slot = divmod(i, len(gates))
        bit, probe = gates[slot]
        name = probe["name"]
        start = cycles[edge][0]
        before = spec["expected"][edge - 1]["q"][bit] if edge else activation["initial"][bit]
        after = spec["expected"][edge]["q"][bit]
        active = bool((activation["writes"][name] >> edge) & 1)
        toggle = probe["storage"] == _COPPER
        where = f"edge {edge} gate {name}"
        _require(
            (before == after or active) and (not toggle or active == (before != after)),
            f"illegal physical transition at {where}",
        )
        onset = start + capture
        _match(
            row,
            where,
            edge=str(edge),
            segment="run" if edge < split else "resume",
            root_gt=str(start),
            bit=str(bit),
            name=name,
            open_gt=str(onset) if active else "",
            close_gt=str(onset + width) if active else "",
            delay_gt=str(capture) if active else "",
            width_gt=str(width) if active else "",
            before=before,
            after=after,
            change_gt=str(onset + (0 if toggle else 2)) if before != after else "",
        )
        openings += active
        changes += before != after
    summary = dict(
        mode="mixed",
        gated_bits=len(gates),
        gated_waves=len(cycles),
        gated_openings=openings,
        gated_changes=changes,
        max_gate_skew_gt=0,
        **{k: sources[k] for k in ("pulse_sources", "pulse_waves", "qualified_pulses")},
    )
    _match(status, "mixed Java timing", **summary)
    return dict(
        **result,
        **summary,
        gated_observations=count,
        gate_width_gt=width,
        source_spread_gt=sources["bank_skew_gt"],
        pulses=sources["pulses"],
    )


def sustained(board, take, *, expected=None):
    """Verify a separate long Java take against the qualified board it reloaded."""
    board, take = Path(board), Path(take)
    ev = clock._Evidence(take)
    spec = ev.json("osc.json")
    if expected is not None:
        _require(spec == expected, "sustained Java plan differs from the requested plan")
    status = ev.json("status.json")
    report = json.loads((board / "report.json").read_bytes(), object_pairs_hook=_unique)
    names = [r["name"] for r in spec["registers"]]
    width = report["formal"]["output_bits"]
    period, split = spec["period_gt"], spec["pauseAfter"]
    count = len(spec["expected"])
    _match(
        status,
        "sustained Java status",
        status="PASS",
        phase="FINISHED",
        osc=True,
        osc_stage="DRAIN",
        reload=True,
        build_only=False,
        errors=0,
        vector=count - 1,
        total_vectors=count,
        root_rises=count,
        qualified_edges=count,
        lock_waves=2 * count if any("master" in r for r in spec["registers"]) else 0,
        q_bits=len(names),
        commands_placed=0,
    )
    _match(
        report["cts"]["source"],
        "sustained clock root",
        root=spec["root"],
        period_gt=period,
        half_rt=spec["half_rt"],
    )
    _require(period == 4 * spec["half_rt"] and 2 <= split <= count - 2, "invalid sustained timing")
    clock._lab(board, status)
    cycles, pulse = clock._cycles(ev, spec, status, width, period, split)
    activation = {}
    _require(
        clock._reference(board, spec, report, names, width, activation=activation),
        "sustained take lacks physical replay",
    )
    if spec.get("mode") == "mixed":
        wave = locks(ev, spec, report, cycles, split, period, status=status, activation=activation)
    else:
        wave = clock._locks(ev, spec, report, cycles, split, period)
    _match(
        status,
        "sustained lock spread",
        max_lock_spread_gt=wave["max_lock_spread_gt"],
        max_pair_skew_gt=wave["max_pair_skew_gt"],
    )
    pause = clock._hold(ev, spec, status, cycles, split, period, wave["insertion_gt"])
    reads = {}
    if (board / "program-rom.json").is_file() or (take / "rom-reads.csv").is_file():
        # Java reads the exact pin list copied to the take. The signed image
        # and proof are properties of the original qualified project.
        _require(
            (take / "program-rom.json").read_bytes() == (board / "program-rom.json").read_bytes(),
            "sustained ROM probe list differs from qualified board",
        )

        class Program(clock._Evidence):
            def read(self, name):
                if name in ("rom-reads.csv", "program-rom.json"):
                    return ev.read(name)
                return super().read(name)

        package = Program(board)
        package.sha = ev.sha
        reads["program_rom"] = clock._program_reads(package, names, spec, cycles)
    return dict(
        status="PASS",
        edges=count,
        register_bits=len(names),
        output_bits=width,
        physical_replay=True,
        evidence_sha256=ev.sha.hexdigest(),
        **pulse,
        **wave,
        **pause,
        **reads,
    )
